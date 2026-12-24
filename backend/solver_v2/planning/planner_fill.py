"""订单规划的顺序填充与单柜求解策略（OrderPlanner 的 FillMixin）。

职责：
    - 选择柜型（成本/容积/收尾降级）；
    - 调用求解器（UnifiedSolver 或测试 FakeSolver）；
    - 生成 ContainerPlan、统计单柜多站摘要。

不复制求解器的支撑/承重/倾覆规则；多站语义由 loading/multistop.py 处理。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU

from .allocation import (
    box_fits,
    count_placements,
    largest_remaining_box,
    manifest_for_quantities,
    placement_volume,
    stop_count,
    stop_volume_breakdown,
    volume_for_quantities,
)
from .constants import LAST_CONTAINER_PROBE_FILL, MAX_OPTIONS_PER_STEP, MIN_SOLVE_BUDGET_S
from .models import OBJECTIVE_MIN_CONTAINERS, ContainerOption, ContainerPlan, OrderPlanRequest


def default_solver_factory(spec: Any, algorithm_mode: Optional[str] = None) -> Any:
    """复用统一引擎分发逻辑创建生产求解器（默认按 AICIVS_SOLVER_MODE='rsi'）。"""
    from backend.api.solver_dispatch import create_solver_for_mode

    solver, _ = create_solver_for_mode(spec, algorithm_mode=algorithm_mode, allow_proto=False)
    return solver


class FillMixin:
    """顺序填充：每次把“剩余全量货单”交给单柜求解器。"""

    def _fill_one(
        self,
        request: OrderPlanRequest,
        cargo: List[CargoSKU],
        by_id: Dict[str, CargoSKU],
        pool: Sequence[ContainerOption],
        remaining: Dict[str, int],
        containers: Sequence[ContainerPlan],
        deadline: float,
    ) -> Optional[ContainerPlan]:
        multi_stop = bool(request.multi_stop) and stop_count(cargo) > 1
        target_fills = (0.85, 0.76, 0.55) if multi_stop else (1.0,)
        for option in self._ordered_options(request, pool, remaining, by_id, containers):
            if self._clock() >= deadline:
                return None
            for target_fill in target_fills:
                offered = self._offer_quantities(
                    request, option, remaining, cargo, by_id, target_fill)
                if not offered:
                    continue
                solution = self._solve_quantities(
                    offered, option, request, len(containers), deadline)
                if solution is None:
                    continue
                placed = count_placements(solution)
                if not placed:
                    continue
                return self._make_container_plan(
                    len(containers) + 1, option, solution, request, cargo)
        return None

    def _offer_quantities(
        self,
        request: OrderPlanRequest,
        option: ContainerOption,
        remaining: Dict[str, int],
        cargo: Sequence[CargoSKU],
        by_id: Dict[str, CargoSKU],
        target_fill: float = 0.78,
    ) -> Dict[str, int]:
        """给单柜的“报价量”。

        非多站：原样返回剩余全量，由求解器自行决定装多少。
        多站：plan_stop_regions 要求单柜内每站区段装得下，若把全量剩余交给它，
        大货量会直接 MULTISTOP_UNSATISFIABLE。这里按站体积占比把单柜目标容积
        （option.volume × target_fill）分摊到各站，再按比例收缩每个 SKU 的数量；
        未装入的部分留给下一柜，从而实现“一柜多站 + 多柜分批”。
        """
        if not request.multi_stop or stop_count(cargo) <= 1:
            return dict(remaining)
        stop_volumes = stop_volume_breakdown(cargo, remaining)
        if not stop_volumes:
            return dict(remaining)
        total_volume = sum(stop_volumes.values())
        target_volume = max(0.0, float(option.volume) * float(target_fill))
        if total_volume <= target_volume:
            return {k: int(v) for k, v in remaining.items() if int(v) > 0}

        offers: Dict[str, int] = {}
        for stop, stop_volume in stop_volumes.items():
            stop_target = target_volume * (stop_volume / max(total_volume, 1e-9))
            stop_skus = [
                sku for sku in cargo
                if getattr(sku, "unload_stop", None) is not None
                and int(getattr(sku, "unload_stop")) == int(stop)
                and int(remaining.get(sku.sku_id, 0)) > 0
            ]
            stop_total = sum(sku.box.volume * int(remaining.get(sku.sku_id, 0))
                             for sku in stop_skus)
            if stop_total <= stop_target:
                for sku in stop_skus:
                    offers[sku.sku_id] = int(remaining.get(sku.sku_id, 0))
                continue
            ratio = max(0.0, min(1.0, stop_target / max(stop_total, 1e-9)))
            for sku in stop_skus:
                qty = int(remaining.get(sku.sku_id, 0))
                take = int(math.floor(qty * ratio))
                if take == 0 and qty > 0:
                    take = 1  # 防止小件被比例抹零，至少给 1 件
                offers[sku.sku_id] = min(qty, take)

        # 未设置站序的货物不受区段约束，原样带上，由求解器按普通货处理。
        for sku in cargo:
            if getattr(sku, "unload_stop", None) is None:
                qty = int(remaining.get(sku.sku_id, 0))
                if qty > 0:
                    offers[sku.sku_id] = qty
        return {k: v for k, v in offers.items() if int(v) > 0}

    def _ordered_options(
        self,
        request: OrderPlanRequest,
        pool: Sequence[ContainerOption],
        remaining: Dict[str, int],
        by_id: Dict[str, CargoSKU],
        containers: Sequence[ContainerPlan],
    ) -> List[ContainerOption]:
        available = [o for o in pool if self._option_available(o, containers)]
        if not available:
            # available 是硬上限：用尽后不再虚构可用性，让结果显式不可行。
            return []

        largest = largest_remaining_box(by_id.values(), remaining)
        fitting = [o for o in available if largest is None or box_fits(largest, o.spec)]
        if fitting:
            available = fitting

        if request.objective == OBJECTIVE_MIN_CONTAINERS:
            available.sort(key=lambda o: (-o.volume, o.cost))
        else:
            max_volume = max(o.volume for o in available)
            remaining_volume = volume_for_quantities(by_id.values(), remaining)
            if remaining_volume <= LAST_CONTAINER_PROBE_FILL * max_volume:
                # 收尾阶段优先试小柜，避免半空大柜。
                available.sort(key=lambda o: (o.volume, o.cost_per_m3))
            else:
                available.sort(key=lambda o: (o.cost_per_m3, -o.volume))
        return available[:MAX_OPTIONS_PER_STEP]

    @staticmethod
    def _option_available(option: ContainerOption, containers: Sequence[ContainerPlan]) -> bool:
        if option.available is None:
            return True
        used = sum(1 for p in containers if p.option.code == option.code)
        return used < max(0, int(option.available))

    def _solve_quantities(
        self,
        quantities: Dict[str, int],
        option: ContainerOption,
        request: OrderPlanRequest,
        index: int,
        deadline: float,
        budget_override: Optional[float] = None,
    ) -> Optional[Any]:
        manifest = manifest_for_quantities(request.cargo_list, quantities)
        if not manifest:
            return None
        remaining_time = deadline - self._clock()
        if remaining_time < MIN_SOLVE_BUDGET_S:
            return None
        budget = float(budget_override if budget_override is not None
                       else request.per_container_time_budget_s)
        budget = max(MIN_SOLVE_BUDGET_S, min(budget, remaining_time))

        factory = self._solver_factory or default_solver_factory
        algo_mode = (request.solver_options or {}).get("algorithm_mode")
        try:
            solver = factory(option.spec, algorithm_mode=algo_mode) if algo_mode else factory(option.spec)
        except TypeError:
            solver = factory(option.spec)
        seed = int(request.random_seed) + int(index) * 1009
        try:
            return solver.solve(
                manifest,
                mode=request.mode,
                seed=seed,
                time_budget=budget,
                options=dict(request.solver_options),
            )
        except ValueError as exc:
            # 多站区段容量不足是可恢复的：换柜型/减少该柜站数后重试。
            if "MULTISTOP_UNSATISFIABLE" in str(exc):
                return None
            raise

    def _make_container_plan(
        self,
        index: int,
        option: ContainerOption,
        solution: Any,
        request: OrderPlanRequest,
        cargo: Sequence[CargoSKU],
    ) -> ContainerPlan:
        placed = count_placements(solution)
        return ContainerPlan(
            index=index,
            option=option,
            assigned=dict(placed),
            solution=solution,
            placed=placed,
            utilization_pct=self._utilization(solution, option),
            weight_kg=self._weight(solution),
            seed=int(request.random_seed) + (index - 1) * 1009,
            stops=self._stop_summary(cargo, placed, option),
        )

    def _refresh_plan(
        self,
        plan: ContainerPlan,
        solution: Any,
        request: OrderPlanRequest,
        cargo: Sequence[CargoSKU],
    ) -> None:
        plan.solution = solution
        plan.placed = count_placements(solution)
        plan.assigned = dict(plan.placed)
        plan.utilization_pct = self._utilization(solution, plan.option)
        plan.weight_kg = self._weight(solution)
        plan.stops = self._stop_summary(cargo, plan.assigned, plan.option)

    def _utilization(self, solution: Any, option: ContainerOption) -> float:
        raw = getattr(solution, "volume_utilization_pct", None)
        try:
            value = float(raw) if raw is not None else 0.0
        except (TypeError, ValueError):
            value = 0.0
        if value <= 0 and option.volume > 0:
            value = placement_volume(solution) / option.volume * 100.0
        return round(min(100.0, max(0.0, value)), 2)

    @staticmethod
    def _weight(solution: Any) -> float:
        try:
            return round(float(getattr(solution, "total_weight_kg", 0.0) or 0.0), 2)
        except (TypeError, ValueError):
            return 0.0

    def _stop_summary(
        self,
        cargo: Sequence[CargoSKU],
        assigned: Dict[str, int],
        option: ContainerOption,
    ) -> List[Dict[str, Any]]:
        """一柜多站：列出本柜实际服务的站序、数量与区段范围。"""
        if not any(getattr(c, "unload_stop", None) is not None for c in cargo):
            return []
        by_stop: Dict[int, Dict[str, Any]] = {}
        for sku in cargo:
            qty = int(assigned.get(sku.sku_id, 0) or 0)
            stop = getattr(sku, "unload_stop", None)
            if qty <= 0 or stop is None:
                continue
            key = int(stop)
            item = by_stop.setdefault(key, {
                "stop": key, "quantity": 0, "volume_m3": 0.0, "skus": [],
            })
            item["quantity"] += qty
            item["volume_m3"] = round(item["volume_m3"] + sku.box.volume * qty, 4)
            item["skus"].append(sku.sku_id)

        if not by_stop:
            return []
        try:
            from backend.solver_v2.loading.multistop import plan_stop_regions

            regions, _errors = plan_stop_regions(
                manifest_for_quantities(cargo, assigned), option.spec)
            for stop, item in by_stop.items():
                region = regions.get(stop)
                if region is not None:
                    item["region"] = {"x_start": region.x_start, "x_end": region.x_end}
        except Exception:
            # 区段仅用于展示；失败不影响主流程。
            pass
        return sorted(by_stop.values(), key=lambda x: -x["stop"])
