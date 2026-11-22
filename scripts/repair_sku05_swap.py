#!/usr/bin/env python3
"""局部修复原型：用未装 SKU-05 替换占位的弹性箱。

逻辑：
    1. 跑严格 A 基线；
    2. 对未装 SKU-05，扫描有支撑的候选位置；
    3. 若候选与少量“弹性件”冲突，移除这些弹性件；
    4. 放入 SKU-05；
    5. 完整 IndependentGlobalValidator + DeliveryGate；
    6. 只有 valid 才接受。

研究脚本，不改生产 solver。
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    Orientation3D, Placement, PlacementContext, Point3D,
)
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


def _support_ratio(c, boxes):
    x0, y0, z, x1, y1, _ = c
    area = max(1e-9, (x1 - x0) * (y1 - y0))
    if z <= 1e-3:
        return 1.0
    contact = 0.0
    for b in boxes:
        if abs(b[5] - z) > 2e-3:
            continue
        contact += _ov(x0, x1, b[0], b[3]) * _ov(y0, y1, b[1], b[4])
    return min(1.0, contact / area)


def _collides(c, boxes):
    return [b for b in boxes
            if _ov(c[0], c[3], b[0], b[3]) > EPS
            and _ov(c[1], c[4], b[1], b[4]) > EPS
            and _ov(c[2], c[5], b[2], b[5]) > EPS]


def main() -> int:
    spec, raw, _, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    solver = UnifiedSolver(container)
    sol = solver.solve(cargo, time_budget=60)
    cut = float(getattr(solver, "_door_lockout_x", container.Lx))
    required = {c.sku_id: c.quantity.required for c in cargo}
    placed = Counter(p.sku_id for p in sol.placements)
    missing = required.get("SKU-05", 0) - placed.get("SKU-05", 0)
    print("baseline", len(sol.placements), round(sol.volume_utilization_pct, 2),
          "SKU-05", placed.get("SKU-05", 0), "missing", missing, "elapsed", "start")

    sku05 = next(c for c in cargo if c.sku_id == "SKU-05")
    tensor_map = {t.sku_id: t for t in solver._convert_cargo_skus_to_tensors(cargo)}
    # 只对 SKU-05 使用 solver 允许朝向
    oris = solver._get_permitted_orientations(tensor_map["SKU-05"])
    placements = list(sol.placements)
    added = 0
    for _ in range(missing):
        boxes = [_box(p) for p in placements]
        levels = {0.0}
        for b in boxes:
            levels.add(round(b[5], 4))
        found = None
        for z in sorted(levels, reverse=True):
            if z + min(o.dz for o in oris) > container.Lz + EPS:
                continue
            for ix in range(0, int(cut / 0.10) + 1):
                if found:
                    break
                x = round(ix * 0.10, 3)
                for iy in range(0, int(container.Ly / 0.10) + 1):
                    if found:
                        break
                    y = round(iy * 0.10, 3)
                    for o in oris:
                        if z + o.dz > container.Lz + EPS:
                            continue
                        if x + o.dx > cut + EPS or y + o.dy > container.Ly + EPS:
                            continue
                        c = (x, y, z, x + o.dx, y + o.dy, z + o.dz)
                        if _support_ratio(c, boxes) < 0.70:
                            continue
                        hits = _collides(c, boxes)
                        hit_skus = [p.sku_id for p in placements if _box(p) in hits]
                        if any(not next(c2 for c2 in cargo if c2.sku_id == sid).quantity.is_elastic
                               for sid in hit_skus):
                            continue
                        if len(hits) > 4:
                            continue
                        # 移除冲突弹性箱
                        remove_ids = {p.placement_id for p in placements if _box(p) in hits}
                        trial = [p for p in placements if p.placement_id not in remove_ids]
                        nn = Placement(
                            placement_id=f"sku05_fix_{added}", instance_id=f"sku05_fix_{added}",
                            sku_id="SKU-05", position=Point3D(x, y, z), orientation=o,
                            weight_kg=sku05.weight_kg, context=PlacementContext.MAIN_WALL,
                            step_index=len(trial),
                        )
                        trial.append(nn)
                        if IndependentGlobalValidator.validate(container, trial, cargo).is_valid:
                            found = trial
                            added += 1
                            print("fix at", x, y, z, "removed", len(remove_ids), "skus", hit_skus)
                            break
        if not found:
            print("no valid local fix for remaining SKU-05")
            break
        placements = found
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in placements)
    out = SolverSolution("SUCCESS" if val.is_valid else "INVALID", container, placements,
                         len(placements), sum(c.quantity.required for c in cargo) - len(placements),
                         100.0 * vol / container.volume, sum(p.weight_kg for p in placements), val,
                         SolverTelemetry(runtime_ms=0.0, steps_committed=len(placements)))
    gate = evaluate_delivery(out, cargo, container)
    print("added", added, "placed", len(placements), "util", round(out.volume_utilization_pct, 2),
          "valid", val.is_valid, "gate", gate.get("verdict"), "blocked", gate.get("blocked_by"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
