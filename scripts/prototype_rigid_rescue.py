#!/usr/bin/env python3
"""刚性救援原型：只给遗漏刚性件扫描主区空位。

边界：
    - 不改生产 solver；
    - 每个候选先过 AABB/支撑检查，最终过 IndependentGlobalValidator；
    - 不触碰门封件，不把刚性件放进非目标区域。
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import Placement, PlacementContext, Point3D
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from tests.benchmark_suite import get_benchmark_case_1_14sku

EPS = 1e-4


def _box(p):
    return (p.position.x, p.position.y, p.position.z,
            p.position.x + p.orientation.dx,
            p.position.y + p.orientation.dy,
            p.position.z + p.orientation.dz)


def _ov(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def main() -> int:
    spec, raw, _, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    solver = UnifiedSolver(container)
    sol = solver.solve(cargo, time_budget=60)
    cut = float(getattr(solver, "_door_lockout_x", container.Lx))
    placements = list(sol.placements)
    boxes = [_box(p) for p in placements]
    counts = Counter(p.sku_id for p in placements)
    tensor_map = {t.sku_id: t for t in solver._convert_cargo_skus_to_tensors(cargo)}
    added = 0
    for c in cargo:
        if c.quantity.is_elastic or counts.get(c.sku_id, 0) >= c.quantity.required:
            continue
        need = c.quantity.required - counts.get(c.sku_id, 0)
        if c.target_zone.name == "DOOR":
            continue
        oris = solver._get_permitted_orientations(tensor_map[c.sku_id])
        for _ in range(need):
            placed = None
            x_max = cut if c.target_zone.name in ("MIDDLE", "REAR") else container.Lx
            for ix in range(0, int(x_max / 0.05) + 1):
                if placed:
                    break
                x = round(ix * 0.05, 3)
                for iy in range(0, int(container.Ly / 0.05) + 1):
                    if placed:
                        break
                    y = round(iy * 0.05, 3)
                    # 支撑面：地面 + 该 x/y 列上已有箱顶
                    levels = {0.0}
                    for b in boxes:
                        if _ov(x, x + 0.05, b[0], b[3]) > 0 and _ov(y, y + 0.05, b[1], b[4]) > 0:
                            levels.add(round(b[5], 4))
                    for z in sorted(levels, reverse=True):
                        for o in oris:
                            if x + o.dx > x_max + EPS or y + o.dy > container.Ly + EPS or z + o.dz > container.Lz + EPS:
                                continue
                            cand = (x, y, z, x + o.dx, y + o.dy, z + o.dz)
                            if any(_ov(cand[0], cand[3], b[0], b[3]) > EPS
                                   and _ov(cand[1], cand[4], b[1], b[4]) > EPS
                                   and _ov(cand[2], cand[5], b[2], b[5]) > EPS for b in boxes):
                                continue
                            area = max(1e-9, (cand[3] - cand[0]) * (cand[4] - cand[1]))
                            contact = 0.0
                            if z <= 1e-3:
                                contact = area
                            else:
                                for b in boxes:
                                    if abs(b[5] - z) <= 2e-3:
                                        contact += _ov(cand[0], cand[3], b[0], b[3]) * _ov(cand[1], cand[4], b[1], b[4])
                            if contact / area < 0.70:
                                continue
                            placed = Placement(
                                placement_id=f"rigid_rescue_{added}", instance_id=f"rigid_rescue_{added}",
                                sku_id=c.sku_id, position=Point3D(x, y, z),
                                orientation=o, weight_kg=c.weight_kg,
                                context=PlacementContext.GAP_FILL, step_index=len(placements),
                            )
                            break
                        if placed:
                            break
            if placed:
                trial = placements + [placed]
                if IndependentGlobalValidator.validate(container, trial, cargo).is_valid:
                    placements = trial
                    boxes.append(_box(placed))
                    added += 1
            counts = Counter(p.sku_id for p in placements)
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in placements)
    out = SolverSolution("SUCCESS" if val.is_valid else "INVALID", container, placements,
                         len(placements), sum(c.quantity.required for c in cargo) - len(placements),
                         100.0 * vol / container.volume, sum(p.weight_kg for p in placements),
                         val, SolverTelemetry(runtime_ms=0, steps_committed=len(placements)))
    gate = evaluate_delivery(out, cargo, container)
    rigid_req = sum(c.quantity.required for c in cargo if not c.quantity.is_elastic)
    rigid_placed = sum(1 for p in placements if not next(c for c in cargo if c.sku_id == p.sku_id).quantity.is_elastic)
    print("added", added, "util", round(out.volume_utilization_pct, 2),
          "rigid", rigid_placed, "/", rigid_req, "valid", val.is_valid,
          "gate", gate.get("verdict"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
