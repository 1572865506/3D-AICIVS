"""订单级多柜编排器单元测试（FakeSolver，不跑真实 3D 求解）。

覆盖：
- 体积/重量下界与多站开销估算；
- MIN_COST / MIN_CONTAINERS 柜型选择；
- 顺序填充、最后一柜降柜型、合并；
- 一柜多站：剩余货单原样透传（不按站分柜）；
- 多站区段不可行时换大柜；
- 刚性救援与不可行显式 unplaced；
- 数量拆分保留约束、超时返回 partial。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.planning import (
    ContainerOption,
    OrderPlanRequest,
    OrderPlanner,
)
from backend.solver_v2.planning.allocation import (
    clone_with_quantity,
    lower_bounds,
    manifest_for_quantities,
)


# ------------------------------------------------------------------ 测试替身


class FakeSolver:
    """按体积/重量顺序填充的假求解器，用于验证编排逻辑而非 3D 算法。"""

    def __init__(
        self,
        spec: Any,
        volume_factor: float = 1.0,
        fail: bool = False,
        record: Optional[List[Dict[str, Any]]] = None,
        picky_skus: Optional[set] = None,
        clock: Optional[List[float]] = None,
        advance: float = 0.0,
    ) -> None:
        self.spec = spec
        self.capacity = float(spec.volume) * float(volume_factor)
        self.max_weight = float(spec.max_payload_kg)
        self.fail = bool(fail)
        self.record = record if record is not None else []
        self.picky_skus = set(picky_skus or ())
        self.clock = clock
        self.advance = float(advance)

    def solve(self, cargo_list, mode=None, seed=None, time_budget=None, options=None):
        if self.clock is not None:
            self.clock[0] += self.advance
        if self.fail:
            raise ValueError("MULTISTOP_UNSATISFIABLE: fake")

        self.record.append({
            "container": self.spec.code,
            "cargo": [
                (c.sku_id, int(c.quantity.required), getattr(c, "unload_stop", None))
                for c in cargo_list
            ],
        })

        effective = list(cargo_list)
        if self.picky_skus and len(effective) > 1:
            effective = [c for c in effective if c.sku_id not in self.picky_skus]

        remaining_volume = self.capacity
        remaining_weight = self.max_weight
        placements: List[Dict[str, Any]] = []
        for sku in effective:
            volume = float(sku.box.volume)
            for _ in range(int(sku.quantity.required)):
                if volume <= remaining_volume + 1e-9 and sku.weight_kg <= remaining_weight + 1e-9:
                    placements.append({
                        "sku_id": sku.sku_id,
                        "dx": sku.box.x,
                        "dy": sku.box.y,
                        "dz": sku.box.z,
                        "weight_kg": float(sku.weight_kg),
                    })
                    remaining_volume -= volume
                    remaining_weight -= float(sku.weight_kg)
                else:
                    break

        total_required = sum(int(c.quantity.required) for c in effective)
        used_volume = sum(p["dx"] * p["dy"] * p["dz"] for p in placements)
        return SimpleNamespace(
            placements=placements,
            placed_count=len(placements),
            unplaced_count=max(0, total_required - len(placements)),
            volume_utilization_pct=(used_volume / self.capacity * 100.0) if self.capacity else 0.0,
            total_weight_kg=sum(p["weight_kg"] for p in placements),
            validation_result=SimpleNamespace(is_valid=True, violations=[], rejection_reasons=[]),
            telemetry=SimpleNamespace(),
        )


def make_factory(
    record: Optional[List[Dict[str, Any]]] = None,
    fail_codes=(),
    volume_factor: float = 1.0,
    picky_skus=(),
    clock: Optional[List[float]] = None,
    advance: float = 0.0,
):
    def factory(spec):
        return FakeSolver(
            spec,
            volume_factor=volume_factor,
            fail=spec.code in set(fail_codes),
            record=record,
            picky_skus=set(picky_skus),
            clock=clock,
            advance=advance,
        )

    return factory


# ------------------------------------------------------------------ 测试数据


def container(code: str, length: float, width: float, height: float, payload: float = 26500.0):
    return InputAdapter.parse_container({
        "code": code,
        "usable": {"L": length, "W": width, "H": height},
        "maxPayloadKg": payload,
    })


def spec_20gp():
    return container("20GP", 5.9, 2.35, 2.39, 28000.0)


def spec_40hq():
    return container("40HQ", 12.0, 2.35, 2.69, 26500.0)


def cargo(items):
    return InputAdapter.parse_cargo_list(items)


def unit_sku(sku_id: str, qty: int, weight: float = 100.0, stop: Optional[int] = None):
    item = {
        "sku": sku_id,
        "name": sku_id,
        "w": 1.0,
        "d": 1.0,
        "h": 1.0,
        "weight": weight,
        "quantity": qty,
    }
    if stop is not None:
        item["unloadStop"] = stop
    return item


def make_request(cargo_list, options, **overrides):
    params = dict(
        cargo_list=cargo_list,
        container_options=options,
        objective="MIN_COST",
        max_containers=10,
        total_time_budget_s=60.0,
        per_container_time_budget_s=5.0,
        final_time_budget_s=0.0,
        random_seed=42,
    )
    params.update(overrides)
    return OrderPlanRequest(**params)


# ------------------------------------------------------------------ 下界与拆分


class TestAllocation:
    def test_lower_bounds_volume_and_weight(self):
        cargo_list = cargo([unit_sku("A", 100, weight=100.0)])
        bounds = lower_bounds(cargo_list, [ContainerOption("40HQ", spec_40hq(), 3200)])
        # 100 m³ / 75.9 m³ ≈ 2 柜；10t / 26.5t = 1 柜。
        assert bounds["k_lb"] == 2
        assert bounds["total_volume_m3"] == pytest.approx(100.0)

    def test_multi_stop_efficiency_raises_estimate(self):
        cargo_list = cargo([
            unit_sku("A", 100, stop=1),
            unit_sku("B", 100, stop=2),
            unit_sku("C", 100, stop=3),
        ])
        bounds = lower_bounds(cargo_list, [ContainerOption("40HQ", spec_40hq(), 3200)])
        assert bounds["stop_count"] == 3
        assert bounds["multi_stop_efficiency"] < 1.0
        assert bounds["k_est"] >= bounds["k_lb"]

    def test_clone_preserves_constraints_and_stop(self):
        sku = cargo([{
            "sku": "A", "name": "A", "w": 1.0, "d": 0.8, "h": 0.6,
            "weight": 50, "quantity": 10, "unloadStop": 2,
            "maxStackLayers": 2, "mustBeOnFloor": True,
        }])[0]
        clone = clone_with_quantity(sku, 3)
        assert clone.quantity.required == 3
        assert clone.unload_stop == 2
        assert clone.stacking_policy == sku.stacking_policy
        assert clone.box == sku.box

    def test_manifest_for_quantities_skips_zero(self):
        cargo_list = cargo([unit_sku("A", 10), unit_sku("B", 10)])
        manifest = manifest_for_quantities(cargo_list, {"A": 0, "B": 4})
        assert [c.sku_id for c in manifest] == ["B"]
        assert manifest[0].quantity.required == 4


# ------------------------------------------------------------------ 柜型与填充


class TestTypeSelection:
    def test_min_cost_prefers_cheaper_total(self):
        cargo_list = cargo([unit_sku("A", 50), unit_sku("B", 50)])
        options = [
            ContainerOption("20GP", spec_20gp(), cost=500.0),
            ContainerOption("40HQ", spec_40hq(), cost=3200.0),
        ]
        plan = OrderPlanner(solver_factory=make_factory()).plan(make_request(cargo_list, options))
        # 20GP 便宜：4 柜 × 500 = 2000 < 2 柜 40HQ 6400
        assert plan.feasible
        assert plan.metrics["containerCount"] == 4
        assert plan.metrics["totalCost"] == 2000.0
        assert plan.metrics["byType"] == {"20GP": 4}

    def test_min_containers_prefers_largest(self):
        cargo_list = cargo([unit_sku("A", 50), unit_sku("B", 50)])
        options = [
            ContainerOption("20GP", spec_20gp(), cost=500.0),
            ContainerOption("40HQ", spec_40hq(), cost=3200.0),
        ]
        plan = OrderPlanner(solver_factory=make_factory()).plan(
            make_request(cargo_list, options, objective="MIN_CONTAINERS"))
        assert plan.feasible
        assert plan.metrics["containerCount"] == 2
        assert plan.metrics["byType"] == {"40HQ": 2}

    def test_last_container_downgrade(self):
        # 40 箱：1 个 40HQ（3200） vs 2 个 20GP（1000），MIN_COST 应选后者。
        cargo_list = cargo([unit_sku("A", 40)])
        options = [
            ContainerOption("20GP", spec_20gp(), cost=500.0),
            ContainerOption("40HQ", spec_40hq(), cost=3200.0),
        ]
        plan = OrderPlanner(solver_factory=make_factory()).plan(make_request(cargo_list, options))
        assert plan.metrics["containerCount"] == 2
        assert plan.metrics["totalCost"] == 1000.0

    def test_consolidate_last_container_into_larger(self):
        cargo_list = cargo([unit_sku("A", 50)])
        options = [
            ContainerOption("20GP", spec_20gp(), cost=500.0),
            ContainerOption("40HQ", spec_40hq(), cost=900.0),
        ]
        plan = OrderPlanner(solver_factory=make_factory()).plan(make_request(cargo_list, options))
        assert plan.feasible
        assert plan.metrics["containerCount"] == 1
        assert plan.metrics["byType"] == {"40HQ": 1}
        assert plan.metrics["totalCost"] == 900.0


# ------------------------------------------------------------------ 多站


class TestMultiStop:
    def test_one_container_receives_multiple_stops(self):
        record: List[Dict[str, Any]] = []
        cargo_list = cargo([
            unit_sku("S1", 10, stop=1),
            unit_sku("S2", 10, stop=2),
        ])
        options = [ContainerOption("40HQ", spec_40hq(), cost=3200.0)]
        plan = OrderPlanner(solver_factory=make_factory(record=record)).plan(
            make_request(cargo_list, options))
        assert plan.feasible
        assert plan.metrics["containerCount"] == 1
        first_call = record[0]["cargo"]
        assert {item[2] for item in first_call} == {1, 2}, "一柜多站：首柜必须同时收到两个站"
        stops = plan.containers[0].stops
        assert [s["stop"] for s in stops] == [2, 1], "输出按站序降序"
        assert stops[0]["region"]["x_start"] <= stops[0]["region"]["x_end"]

    def test_multistop_offer_is_capped_per_container(self):
        # 多站全量 800m³ 若直接交给单柜，求解器会 MULTISTOP_UNSATISFIABLE；
        # 编排层必须先按单柜目标容积分摊到各站。
        cargo_list = cargo([unit_sku("A", 400, stop=1), unit_sku("B", 400, stop=2)])
        option = ContainerOption("40HQ", spec_40hq(), 3200.0)
        request = make_request(cargo_list, [option])
        planner = OrderPlanner(solver_factory=make_factory())
        by_id = {c.sku_id: c for c in cargo_list}
        offered = planner._offer_quantities(
            request, option, {"A": 400, "B": 400}, cargo_list, by_id, target_fill=0.78)
        assert offered.get("A", 0) > 0 and offered.get("B", 0) > 0
        total_volume = sum(
            next(c for c in cargo_list if c.sku_id == sid).box.volume * qty
            for sid, qty in offered.items())
        assert total_volume < 400 * 1.0 + 400 * 1.0
        assert total_volume <= option.volume * 0.78 * 1.05

    def test_multistop_strict_solver_needs_capped_offer(self):
        class StrictMultiStopSolver(FakeSolver):
            def solve(self, cargo_list, mode=None, seed=None, time_budget=None, options=None):
                total = sum(float(c.box.volume) * int(c.quantity.required) for c in cargo_list)
                if total > 80.0:
                    raise ValueError("MULTISTOP_UNSATISFIABLE: strict fake")
                return super().solve(cargo_list, mode=mode, seed=seed,
                                     time_budget=time_budget, options=options)

        def factory(spec):
            return StrictMultiStopSolver(spec)

        cargo_list = cargo([unit_sku("A", 60, stop=1), unit_sku("B", 60, stop=2)])
        options = [ContainerOption("40HQ", spec_40hq(), 3200.0)]
        plan = OrderPlanner(solver_factory=factory).plan(
            make_request(cargo_list, options, max_containers=4,
                         total_time_budget_s=60.0, per_container_time_budget_s=5.0))
        assert plan.feasible
        assert plan.metrics["containerCount"] >= 2
        assert plan.metrics["rigidCompletionPct"] == 100.0

    def test_multistop_unsat_falls_back_to_larger_container(self):
        cargo_list = cargo([
            unit_sku("S1", 20, stop=1),
            unit_sku("S2", 20, stop=2),
        ])
        options = [
            ContainerOption("20GP", spec_20gp(), cost=500.0),
            ContainerOption("40HQ", spec_40hq(), cost=3200.0),
        ]
        plan = OrderPlanner(solver_factory=make_factory(fail_codes=("20GP",))).plan(
            make_request(cargo_list, options))
        assert plan.feasible
        assert plan.metrics["containerCount"] == 1
        assert plan.metrics["byType"] == {"40HQ": 1}


# ------------------------------------------------------------------ 救援/不可行


class TestRescueAndInfeasible:
    def test_rigid_rescue_adds_container(self):
        # A 33 箱几乎填满 20GP（33.1m³），B 10 箱无法再塞进同一柜，
        # 救援必须新开一柜；若 A 只有 10 箱，救援会优先并入已有柜（更优）。
        cargo_list = cargo([unit_sku("A", 33), unit_sku("B", 10)])
        by_id = {c.sku_id: c for c in cargo_list}
        option = ContainerOption("20GP", spec_20gp(), cost=500.0)
        request = make_request(cargo_list, [option], max_containers=2)

        planner = OrderPlanner(solver_factory=make_factory())
        only_a = manifest_for_quantities(cargo_list, {"A": 33})
        sol_a = FakeSolver(option.spec).solve(only_a)
        containers = [planner._make_container_plan(1, option, sol_a, request, cargo_list)]

        result = planner._rigid_rescue(
            request, cargo_list, by_id, containers, deadline=10**9)
        placed = sum(p.placed.get("B", 0) for p in result)
        assert len(result) == 2
        assert placed == 10

    def test_infeasible_returns_explicit_unplaced(self):
        cargo_list = cargo([unit_sku("A", 100)])
        options = [ContainerOption("40HQ", spec_40hq(), cost=3200.0)]
        plan = OrderPlanner(solver_factory=make_factory()).plan(
            make_request(cargo_list, options, max_containers=1, final_time_budget_s=0.0))
        assert plan.feasible is False
        assert plan.metrics["containerCount"] == 1
        assert plan.metrics["rigidCompletionPct"] < 100.0
        assert plan.unplaced and plan.unplaced[0]["sku"] == "A"
        assert plan.unplaced[0]["type"] == "rigid"
        assert plan.suggestions

    def test_availability_limit_is_hard(self):
        cargo_list = cargo([unit_sku("A", 100)])
        options = [ContainerOption("40HQ", spec_40hq(), cost=3200.0, available=1)]
        plan = OrderPlanner(solver_factory=make_factory()).plan(
            make_request(cargo_list, options, max_containers=3, final_time_budget_s=0.0))
        assert plan.feasible is False
        assert plan.metrics["containerCount"] == 1
        assert plan.unplaced and plan.unplaced[0]["sku"] == "A"

    def test_deadline_returns_partial_without_exception(self):
        clock = [0.0]
        cargo_list = cargo([unit_sku("A", 100)])
        options = [ContainerOption("40HQ", spec_40hq(), cost=3200.0)]
        plan = OrderPlanner(
            solver_factory=make_factory(clock=clock, advance=10.0),
            clock=lambda: clock[0],
        ).plan(make_request(
            cargo_list, options,
            total_time_budget_s=1.0,
            per_container_time_budget_s=5.0,
            final_time_budget_s=0.0,
        ))
        assert plan.deadline_exceeded is True
        assert any("时间预算" in w for w in plan.warnings)
        assert plan.metrics["containerCount"] <= 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
