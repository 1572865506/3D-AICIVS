"""订单级多柜规划编排器（Order Planner）。

用途：
    输入一票货 + 候选柜型，输出“最少柜/最低成本 + 每柜方案 + 未装清单”。
    核心思路：把 UnifiedSolver 当作单柜 oracle，在外层做顺序填充、刚性救援、
    最后一柜合并与柜型降级；不复制任何物理/稳定性规则。

输入 / 输出：
    - 输入：OrderPlanRequest（CargoSKU 列表 + ContainerOption 列表 + 预算）；
    - 输出：OrderPlan（容器列表、未装、建议、指标、耗时）。

被谁调用：
    backend/api/orders.py（M2）、tests/test_order_planner.py。

约束：
    - 一柜多站：剩余货单原样交给求解器，由 loading/multistop.py 分区；
    - 未装刚性件必须出现在 unplaced，禁止静默丢弃；
    - 每柜独立 seed，结果可复现；超时返回 partial，不抛 500。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU

from .allocation import has_remaining, quantity_map, subtract_quantities
from .models import (
    OBJECTIVE_MIN_CONTAINERS,
    SUPPORTED_OBJECTIVES,
    ContainerOption,
    ContainerPlan,
    OrderPlan,
    OrderPlanRequest,
)
from .planner_fill import FillMixin
from .planner_repair import RepairMixin
from .planner_report import ReportMixin


class OrderPlanner(FillMixin, RepairMixin, ReportMixin):
    """订单级多柜编排器。

    参数：
        solver_factory：可注入的求解器工厂（测试用 FakeSolver）；缺省延迟导入
            UnifiedSolver，避免 planning 包在 import 时拉起重型依赖。
        evaluator：可注入的单柜评估器 callable(solution, cargo_list, container)；
            缺省为 None（M1 不做交付门禁，M2 再接真实评估）。
        clock：可注入时钟（测试截止时间/预算）。
    """

    def __init__(
        self,
        solver_factory: Optional[Callable[[Any], Any]] = None,
        evaluator: Optional[Callable[[Any, List[CargoSKU], Any], Dict[str, Any]]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._solver_factory = solver_factory
        self._evaluator = evaluator
        self._clock = clock or time.monotonic

    # ------------------------------------------------------------------ 入口

    def plan(self, request: OrderPlanRequest) -> OrderPlan:
        started = self._clock()
        self._validate_request(request)
        cargo = list(request.cargo_list)
        options = list(request.container_options)
        by_id = {c.sku_id: c for c in cargo}

        if not cargo or not any(q > 0 for q in quantity_map(cargo).values()):
            return self._empty_plan(request, started)

        deadline = started + max(1.0, float(request.total_time_budget_s))
        best: Optional[OrderPlan] = None
        for label, pool in self._candidate_pools(request, options):
            if best is not None and self._clock() >= deadline:
                break
            candidate = self._run_candidate(request, cargo, by_id, pool, deadline, label)
            if best is None or self._is_better(candidate, best, request.objective):
                best = candidate

        if best is None:
            best = self._empty_plan(request, started)
        best.runtime_ms = round((self._clock() - started) * 1000.0, 2)
        best.deadline_exceeded = self._clock() >= deadline
        return best

    def _validate_request(self, request: OrderPlanRequest) -> None:
        if request.objective not in SUPPORTED_OBJECTIVES:
            raise ValueError(f"未知目标函数: {request.objective!r}；可选 {SUPPORTED_OBJECTIVES}")
        if int(request.max_containers) < 1:
            raise ValueError("max_containers 必须 >= 1")
        if float(request.total_time_budget_s) <= 0:
            raise ValueError("total_time_budget_s 必须 > 0")
        if float(request.per_container_time_budget_s) <= 0:
            raise ValueError("per_container_time_budget_s 必须 > 0")
        if not request.container_options:
            raise ValueError("container_options 不能为空")
        ids = [c.sku_id for c in request.cargo_list]
        if len(ids) != len(set(ids)):
            raise ValueError("manifest 存在重复 sku_id")
        for option in request.container_options:
            if float(option.volume) <= 0:
                raise ValueError(f"柜型 {option.code} 容积必须 > 0")

    def _empty_plan(self, request: OrderPlanRequest, started: float) -> OrderPlan:
        return OrderPlan(
            feasible=True,
            objective=request.objective,
            containers=[],
            unplaced=[],
            suggestions=[],
            metrics={
                "containerCount": 0,
                "byType": {},
                "totalCost": 0.0,
                "currency": (request.container_options[0].currency
                             if request.container_options else "USD"),
                "avgUtilizationPct": 0.0,
                "rigidCompletionPct": 100.0,
                "unplacedCartons": 0,
                "worstGateVerdict": "PASS",
            },
            warnings=[],
            runtime_ms=round((self._clock() - started) * 1000.0, 2),
            candidate="empty",
        )

    # -------------------------------------------------------------- 候选策略

    def _candidate_pools(
        self,
        request: OrderPlanRequest,
        options: Sequence[ContainerOption],
    ) -> List[Tuple[str, List[ContainerOption]]]:
        largest = max(options, key=lambda o: o.volume)
        if request.objective == OBJECTIVE_MIN_CONTAINERS:
            return [("largest", [largest])]
        by_cost = sorted(options, key=lambda o: (o.cost_per_m3, -o.volume))
        pools: List[Tuple[str, List[ContainerOption]]] = [("cost", by_cost)]
        if largest.code != by_cost[0].code:
            pools.append(("largest", [largest]))
        return pools

    def _run_candidate(
        self,
        request: OrderPlanRequest,
        cargo: List[CargoSKU],
        by_id: Dict[str, CargoSKU],
        pool: List[ContainerOption],
        deadline: float,
        label: str,
    ) -> OrderPlan:
        remaining = quantity_map(cargo)
        containers: List[ContainerPlan] = []

        while has_remaining(remaining, by_id, include_elastic=request.include_elastic):
            if len(containers) >= request.max_containers:
                break
            if self._clock() >= deadline:
                break
            plan = self._fill_one(request, cargo, by_id, pool, remaining, containers, deadline)
            if plan is None:
                break
            containers.append(plan)
            subtract_quantities(remaining, plan.placed)

        containers = self._rigid_rescue(request, cargo, by_id, containers, deadline)
        containers = self._consolidate(request, cargo, containers, deadline)
        containers = self._finalize(request, cargo, containers, deadline)
        return self._build_result(request, cargo, by_id, containers, label, deadline)
