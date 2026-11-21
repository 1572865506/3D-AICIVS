"""订单规划的刚性救援与合并（OrderPlanner 的 RepairMixin）。

职责：
    - 未装刚性件：先尝试并入已有柜，再按需新开柜；
    - 最后一柜利用率偏低：并入前面柜或换更大柜型；
    - 终检：逐柜用剩余预算复算，并调用可注入评估器。

约束：任何救援/合并都不得减少已放入件数、不得增加未装刚性件。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU

from .allocation import (
    count_placements,
    manifest_for_quantities,
    placed_totals,
    rigid_unplaced_quantities,
)
from .constants import CONSOLIDATE_BELOW_FILL, MIN_SOLVE_BUDGET_S
from .models import ContainerPlan, OrderPlanRequest
from .planner_report import _covers


class RepairMixin:
    """刚性救援 + 合并 + 终检。"""

    def _rigid_rescue(
        self,
        request: OrderPlanRequest,
        cargo: List[CargoSKU],
        by_id: Dict[str, CargoSKU],
        containers: List[ContainerPlan],
        deadline: float,
    ) -> List[ContainerPlan]:
        for _ in range(max(1, len(cargo) + 1)):
            unplaced = self._unplaced_rigid(cargo, containers)
            if not unplaced:
                break
            if self._clock() >= deadline:
                break

            progress = False
            for plan in list(containers):
                if not unplaced:
                    break
                if self._clock() >= deadline:
                    break
                merged = dict(plan.assigned)
                for sku_id, qty in unplaced.items():
                    merged[sku_id] = merged.get(sku_id, 0) + int(qty)
                solution = self._solve_quantities(
                    merged, plan.option, request, plan.index - 1, deadline)
                if solution is None:
                    continue
                placed = count_placements(solution)
                if sum(placed.values()) > plan.placed_count:
                    self._refresh_plan(plan, solution, request, cargo)
                    progress = True
                    unplaced = self._unplaced_rigid(cargo, containers)

            if not unplaced:
                break
            if not progress and len(containers) < request.max_containers:
                options = self._ordered_options(
                    request, request.container_options, unplaced, by_id, containers)
                for option in options:
                    if self._clock() >= deadline:
                        break
                    offered = self._offer_quantities(
                        request, option, unplaced, cargo, by_id)
                    if not offered:
                        continue
                    solution = self._solve_quantities(
                        offered, option, request, len(containers), deadline)
                    if solution is None:
                        continue
                    placed = count_placements(solution)
                    if not placed:
                        continue
                    containers.append(self._make_container_plan(
                        len(containers) + 1, option, solution, request, cargo))
                    progress = True
                    break
            if not progress:
                break
        return containers

    @staticmethod
    def _unplaced_rigid(
        cargo: Sequence[CargoSKU],
        containers: Sequence[ContainerPlan],
    ) -> Dict[str, int]:
        return rigid_unplaced_quantities(cargo, placed_totals(containers))

    def _consolidate(
        self,
        request: OrderPlanRequest,
        cargo: List[CargoSKU],
        containers: List[ContainerPlan],
        deadline: float,
    ) -> List[ContainerPlan]:
        if len(containers) <= 1:
            return containers
        before = self._unplaced_rigid(cargo, containers)
        last = containers[-1]
        if last.utilization_pct >= CONSOLIDATE_BELOW_FILL * 100.0:
            return containers

        for i, plan in enumerate(containers[:-1]):
            if self._clock() >= deadline:
                break
            merged = dict(plan.assigned)
            for sku_id, qty in last.assigned.items():
                merged[sku_id] = merged.get(sku_id, 0) + int(qty)

            larger = [o for o in request.container_options if o.volume > plan.option.volume]
            larger.sort(key=lambda o: (o.cost, o.volume))
            candidates = [plan.option] + larger[:2]
            for option in candidates:
                if self._clock() >= deadline:
                    break
                # 换柜型时同样遵守可用量上限（同柜型替换不增加占用）。
                if option.code != plan.option.code and option.available is not None:
                    used = sum(1 for p in containers if p.option.code == option.code)
                    if used >= max(0, int(option.available)):
                        continue
                solution = self._solve_quantities(
                    merged, option, request, plan.index - 1, deadline)
                if solution is None:
                    continue
                placed = count_placements(solution)
                if not _covers(placed, plan.placed) or not _covers(placed, last.placed):
                    continue
                if sum(placed.values()) < plan.placed_count + last.placed_count:
                    continue
                if float(option.cost) > float(plan.option.cost) + float(last.option.cost) + 1e-9:
                    continue
                new_plan = self._make_container_plan(
                    plan.index, option, solution, request, cargo)
                new_containers = list(containers[:i]) + [new_plan] + list(containers[i + 1:-1])
                after = self._unplaced_rigid(cargo, new_containers)
                if sum(after.values()) <= sum(before.values()):
                    return self._reindex(new_containers)
        return containers

    @staticmethod
    def _reindex(containers: List[ContainerPlan]) -> List[ContainerPlan]:
        for idx, plan in enumerate(containers, 1):
            plan.index = idx
        return containers

    def _finalize(
        self,
        request: OrderPlanRequest,
        cargo: List[CargoSKU],
        containers: List[ContainerPlan],
        deadline: float,
    ) -> List[ContainerPlan]:
        for plan in containers:
            remaining_time = deadline - self._clock()
            if remaining_time < MIN_SOLVE_BUDGET_S:
                break
            budget = min(float(request.final_time_budget_s), remaining_time)
            if budget < MIN_SOLVE_BUDGET_S:
                break
            solution = self._solve_quantities(
                plan.assigned, plan.option, request, plan.index - 1, deadline,
                budget_override=budget)
            if solution is None:
                continue
            placed = count_placements(solution)
            if sum(placed.values()) < plan.placed_count:
                continue
            self._refresh_plan(plan, solution, request, cargo)

        for plan in containers:
            plan.gate = self._evaluate(plan, request, cargo)
        return containers

    def _evaluate(
        self,
        plan: ContainerPlan,
        request: OrderPlanRequest,
        cargo: Sequence[CargoSKU],
    ) -> Optional[Dict[str, Any]]:
        if self._evaluator is None:
            return None
        try:
            manifest = manifest_for_quantities(cargo, plan.assigned)
            return self._evaluator(plan.solution, manifest, plan.option.spec)
        except Exception as exc:  # 评估失败不应吞掉主结果
            plan.warnings.append(f"单柜评估失败: {exc}")
            return None
