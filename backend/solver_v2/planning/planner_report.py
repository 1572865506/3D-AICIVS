"""订单规划的结果汇总与评分（OrderPlanner 的 ReportMixin）。

职责：
    - 汇总柜数、柜型、成本、利用率、刚性完成率；
    - 生成未装清单与建议；
    - 在多个候选策略之间按目标函数择优。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Sequence

from backend.solver_v2.domain.models import CargoSKU

from .allocation import (
    placement_volume,
    placed_totals,
    rigid_unplaced_quantities,
    stop_count,
    unplaced_quantities,
)
from .models import (
    OBJECTIVE_MIN_CONTAINERS,
    ContainerPlan,
    OrderPlan,
    OrderPlanRequest,
)


class ReportMixin:
    """订单结果汇总。"""

    def _build_result(
        self,
        request: OrderPlanRequest,
        cargo: List[CargoSKU],
        by_id: Dict[str, CargoSKU],
        containers: List[ContainerPlan],
        label: str,
        deadline: float,
    ) -> OrderPlan:
        placed = placed_totals(containers)
        unplaced_all = unplaced_quantities(cargo, placed)
        unplaced_rigid = rigid_unplaced_quantities(cargo, placed)
        feasible = not unplaced_rigid

        metrics = self._metrics(cargo, containers, placed, unplaced_all)
        warnings: List[str] = []
        if request.multi_stop and stop_count(cargo) > 1:
            warnings.append("多站模式：每柜按站序分区，装载顺序为站序降序（终点站先装）")
        if self._clock() >= deadline:
            warnings.append("时间预算耗尽，结果为已完成部分")
        for plan in containers:
            warnings.extend(plan.warnings)

        unplaced = [
            {
                "sku": sku_id,
                "qty": int(qty),
                "type": "elastic" if bool(by_id[sku_id].quantity.is_elastic) else "rigid",
            }
            for sku_id, qty in sorted(unplaced_all.items())
        ]

        return OrderPlan(
            feasible=feasible,
            objective=request.objective,
            containers=containers,
            unplaced=unplaced,
            suggestions=self._suggestions(request, cargo, containers, feasible),
            metrics=metrics,
            warnings=warnings,
            candidate=label,
        )

    def _metrics(
        self,
        cargo: Sequence[CargoSKU],
        containers: Sequence[ContainerPlan],
        placed: Dict[str, int],
        unplaced_all: Dict[str, int],
    ) -> Dict[str, Any]:
        by_type: Dict[str, int] = {}
        total_cost = 0.0
        total_volume = 0.0
        total_weight = 0.0
        weighted_util = 0.0
        capacity = 0.0
        for plan in containers:
            by_type[plan.option.code] = by_type.get(plan.option.code, 0) + 1
            total_cost += float(plan.option.cost)
            total_volume += placement_volume(plan.solution)
            total_weight += float(plan.weight_kg)
            weighted_util += float(plan.utilization_pct) * float(plan.option.volume)
            capacity += float(plan.option.volume)

        rigid_required = sum(int(c.quantity.required) for c in cargo if not c.quantity.is_elastic)
        rigid_placed = sum(int(placed.get(c.sku_id, 0)) for c in cargo if not c.quantity.is_elastic)
        rigid_pct = (100.0 * rigid_placed / rigid_required) if rigid_required > 0 else 100.0

        return {
            "containerCount": len(containers),
            "byType": by_type,
            "totalCost": round(total_cost, 2),
            "currency": containers[0].option.currency if containers else "USD",
            "totalVolumeM3": round(total_volume, 4),
            "totalWeightKg": round(total_weight, 3),
            "avgUtilizationPct": round(weighted_util / capacity, 2) if capacity > 0 else 0.0,
            "rigidCompletionPct": round(min(100.0, rigid_pct), 2),
            "unplacedCartons": int(sum(unplaced_all.values())),
            "worstGateVerdict": _worst_verdict(containers),
        }

    @staticmethod
    def _suggestions(
        request: OrderPlanRequest,
        cargo: Sequence[CargoSKU],
        containers: Sequence[ContainerPlan],
        feasible: bool,
    ) -> List[str]:
        if feasible:
            return []
        suggestions: List[str] = []
        if len(containers) >= request.max_containers:
            suggestions.append(f"提高 maxContainers（当前 {request.max_containers}）")
        if stop_count(cargo) > 1:
            suggestions.append("多站区段容量不足时可增加柜型或减少单柜站数")
        suggestions.append("检查未装 SKU 的承重/层数/朝向/落地约束")
        suggestions.append("尝试更大柜型或拆分订单")
        return _dedupe(suggestions)

    @staticmethod
    def _is_better(a: OrderPlan, b: OrderPlan, objective: str) -> bool:
        if a.feasible != b.feasible:
            return a.feasible
        a_cost = float(a.metrics.get("totalCost", 0.0))
        b_cost = float(b.metrics.get("totalCost", 0.0))
        a_count = int(a.metrics.get("containerCount", 0))
        b_count = int(b.metrics.get("containerCount", 0))
        if objective == OBJECTIVE_MIN_CONTAINERS:
            if a_count != b_count:
                return a_count < b_count
            return a_cost < b_cost
        if abs(a_cost - b_cost) > 1e-9:
            return a_cost < b_cost
        if a_count != b_count:
            return a_count < b_count
        return float(a.metrics.get("avgUtilizationPct", 0.0)) > float(b.metrics.get("avgUtilizationPct", 0.0))


def _covers(placed: Dict[str, int], required: Dict[str, int]) -> bool:
    """placed 是否覆盖 required 中每个 SKU 的实际件数。"""
    return all(int(placed.get(sku_id, 0)) >= int(qty) for sku_id, qty in required.items())


def _worst_verdict(containers: Sequence[ContainerPlan]) -> str:
    rank = {"PASS": 0, "WARN": 1, "REJECT": 2}
    worst = "UNKNOWN"
    worst_rank = -1
    for plan in containers:
        gate = plan.gate or {}
        verdict = str(gate.get("verdict", "")).upper() if isinstance(gate, dict) else ""
        if not verdict:
            continue
        value = rank.get(verdict, 0)
        if value > worst_rank:
            worst, worst_rank = verdict, value
    return worst


def _dedupe(items: Iterable[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out
