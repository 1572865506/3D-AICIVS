#!/usr/bin/env python3
"""门区双层块原型：刚性门封下层 + SKU-14 顶层。

用途：
    严格 A（门封只在门区、最后装）下，现有 PASS 模式把刚性门封堆到顶，
    门区剩 5m³ 但只有 0.35m³ 有支撑，SKU-14 无法进入。
    本脚本验证“下层刚性 ≤1.96m + 顶层 0.73m 薄板”是否物理可行。

输入：14-SKU 基准、严格 A 生产主区布局。
输出：门区块装配结果 + 合并验证器/gate/利用率。

注意：研究脚本，不改生产 solver，不写数据库。
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import Placement, Point3D
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from scripts.prototype_block_slab import run_slabs
from tests.benchmark_suite import get_benchmark_case_1_14sku

LOWER_H = 1.96
UPPER_H = 0.73


def _sub_container(code: str, length: float, width: float, height: float):
    return InputAdapter.parse_container({
        "code": code, "usable": {"L": length, "W": width, "H": height},
        "maxPayloadKg": 26500,
    })


def _shift(p: Placement, dx: float = 0.0, dz: float = 0.0) -> Placement:
    return Placement(
        placement_id=p.placement_id, instance_id=p.instance_id, sku_id=p.sku_id,
        position=Point3D(p.position.x + dx, p.position.y, p.position.z + dz),
        orientation=p.orientation, weight_kg=p.weight_kg,
        context=p.context, step_index=p.step_index,
    )


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    solver = UnifiedSolver(container)
    sol = solver.solve(cargo, time_budget=30)
    cut = float(getattr(solver, "_door_lockout_x", 0.0))
    door_len = round(container.Lx - cut, 4)
    door_ids = {c.sku_id for c in cargo if c.target_zone.name == "DOOR"}
    rigid_door = [c for c in cargo if c.sku_id in door_ids and not c.quantity.is_elastic]
    elastic_door = [c for c in cargo if c.sku_id in door_ids and c.quantity.is_elastic]
    main = [p for p in sol.placements if p.sku_id not in door_ids]

    lower = run_slabs(_sub_container("DOOR-L", door_len, container.Ly, LOWER_H),
                      rigid_door, max_slab_depth=0.8)
    upper = run_slabs(_sub_container("DOOR-U", door_len, container.Ly, UPPER_H),
                      elastic_door, max_slab_depth=0.8)
    lower_shifted = [_shift(p, dx=cut) for p in lower.placements]
    upper_shifted = [_shift(p, dx=cut, dz=LOWER_H) for p in upper.placements]

    def _box(p):
        return (p.position.x, p.position.y, p.position.z,
                p.position.x + p.orientation.dx,
                p.position.y + p.orientation.dy,
                p.position.z + p.orientation.dz)

    def _overlap(a0, a1, b0, b1):
        return max(0.0, min(a1, b1) - max(a0, b0))

    lower_boxes = [_box(p) for p in lower_shifted]
    supported_upper = []
    for p in upper_shifted:
        c = _box(p)
        area = max(1e-9, (c[3] - c[0]) * (c[4] - c[1]))
        contact = 0.0
        for b in lower_boxes:
            if abs(b[5] - c[2]) <= 2e-3:
                contact += _overlap(c[0], c[3], b[0], b[3]) * _overlap(c[1], c[4], b[1], b[4])
        if contact / area >= 0.70:
            supported_upper.append(p)
    door_block = lower_shifted + supported_upper
    placements = main + door_block

    val = IndependentGlobalValidator.validate(container, placements, cargo)
    volume = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in placements)
    out = SolverSolution(
        "SUCCESS" if val.is_valid else "INVALID", container, placements,
        len(placements), sum(c.quantity.required for c in cargo) - len(placements),
        100.0 * volume / container.volume, sum(p.weight_kg for p in placements),
        val, SolverTelemetry(runtime_ms=0, steps_committed=len(placements)),
    )
    gate = evaluate_delivery(out, cargo, container)
    lower_count = sum(1 for p in lower.placements)
    upper_count = sum(1 for p in upper.placements)
    print("lower", lower_count, "expected", sum(c.quantity.required for c in rigid_door),
          "util", round(lower.volume_utilization_pct, 2), "valid", lower.validation_result.is_valid)
    print("upper", upper_count, "expected", sum(c.quantity.required for c in elastic_door),
          "util", round(upper.volume_utilization_pct, 2), "valid", upper.validation_result.is_valid,
          "supported", len(supported_upper))
    print("combined", len(placements), "util", round(out.volume_utilization_pct, 2),
          "valid", val.is_valid, "viol", len(val.violations), "gate", gate.get("verdict"),
          "blocked", gate.get("blocked_by"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
