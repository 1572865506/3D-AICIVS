#!/usr/bin/env python3
"""14-SKU 空腔治理演练：重算空腔 → 保守填充 → 重算 KPI/gate。

边界：
    - 不修改 solver；
    - 填充候选必须通过 IndependentGlobalValidator；
    - 只做研究，不写入生产。
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from itertools import permutations
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    Orientation3D, Placement, PlacementContext, Point3D,
)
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


def _overlap(a0, a1, b0, b1):
    return min(a1, b1) - max(a0, b0)


def _fits(c, boxes):
    for b in boxes:
        if (_overlap(c[0], c[3], b[0], b[3]) > EPS
                and _overlap(c[1], c[4], b[1], b[4]) > EPS
                and _overlap(c[2], c[5], b[2], b[5]) > EPS):
            return False
    return True


def _support(c, boxes):
    if c[2] <= 1e-3:
        return 1.0
    area = max(EPS, (c[3] - c[0]) * (c[4] - c[1]))
    contact = 0.0
    for b in boxes:
        if abs(b[5] - c[2]) > 2e-3:
            continue
        contact += max(0.0, _overlap(c[0], c[3], b[0], b[3])) * max(
            0.0, _overlap(c[1], c[4], b[1], b[4]))
    return min(1.0, contact / area)


def _orientations(sku):
    dims = (sku.box.x, sku.box.y, sku.box.z)
    pol = sku.orientation_policy
    out, seen = [], set()
    for perm in permutations(range(3)):
        dx, dy, dz = dims[perm[0]], dims[perm[1]], dims[perm[2]]
        key = (round(dx, 4), round(dy, 4), round(dz, 4))
        if key in seen:
            continue
        seen.add(key)
        if dz == sku.box.z and pol.allow_upright:
            out.append((dx, dy, dz, "UPRIGHT_NORMAL"))
        elif dz == sku.box.y and pol.allow_flat:
            out.append((dx, dy, dz, "FLAT_NORMAL"))
        elif dz == sku.box.x and pol.allow_side:
            out.append((dx, dy, dz, "SIDE_NORMAL"))
    return out


def _cavity_summary(cavs):
    cats = Counter()
    for c in cavs:
        cats[str(c.get("exclusion_category") or "UNKNOWN")] += float(c.get("volume") or 0)
    total = sum(float(c.get("volume") or 0) for c in cavs)
    return {
        "count": len(cavs), "total": round(total, 4),
        "categories": {k: round(v, 4) for k, v in cats.items()},
    }


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    solver = UnifiedSolver(container)
    t0 = time.time()
    sol = solver.solve(cargo, time_budget=60)
    tensors = solver._convert_cargo_skus_to_tensors(cargo)
    raw_pls = [{"x": p.position.x, "y": p.position.y, "z": p.position.z,
                "dx": p.orientation.dx, "dy": p.orientation.dy, "dz": p.orientation.dz}
               for p in sol.placements]
    cav0 = solver._compute_cavity_diagnostics(raw_pls, tensors)
    print("initial", _cavity_summary(cav0), "placed", sol.placed_count,
          "util", round(sol.volume_utilization_pct, 2), "elapsed", round(time.time() - t0, 1))

    counts = Counter(p.sku_id for p in sol.placements)
    remaining = {c.sku_id: c.quantity.required - counts.get(c.sku_id, 0) for c in cargo}
    sku_map = {c.sku_id: c for c in cargo}
    boxes = [_box(p) for p in sol.placements]
    placements = list(sol.placements)
    added = 0

    # 只处理可解释的 STRATEGY_ABANDONED，保守尝试
    for cav in cav0:
        if cav.get("exclusion_category") != "STRATEGY_ABANDONED" or not cav.get("box"):
            continue
        x0, y0, z0, x1, y1, z1 = [float(v) for v in cav["box"]]
        cands = [c for c in cargo if remaining.get(c.sku_id, 0) > 0]
        cands.sort(key=lambda c: c.box.x * c.box.y * c.box.z)
        for sku in cands:
            if remaining.get(sku.sku_id, 0) <= 0:
                continue
            for dx, dy, dz, name in _orientations(sku):
                if dx > x1 - x0 + EPS or dy > y1 - y0 + EPS or dz > z1 - z0 + EPS:
                    continue
                # 从腔底/腔顶向内网格尝试
                step = 0.10
                zs = sorted({round(z0, 4), round(z1 - dz, 4)})
                for z in zs:
                    if z + dz > z1 + EPS:
                        continue
                    y = y0
                    while y + dy <= y1 + EPS:
                        x = x0
                        while x + dx <= x1 + EPS:
                            c = (x, y, z, x + dx, y + dy, z + dz)
                            if _fits(c, boxes) and _support(c, boxes) >= 0.70 - 1e-4:
                                placements.append(Placement(
                                    placement_id=f"cav_{added}", instance_id=f"cav_{added}",
                                    sku_id=sku.sku_id,
                                    position=Point3D(x, y, z),
                                    orientation=Orientation3D(
                                        dx, dy, dz, name,
                                        "UPRIGHT" in name, "FLAT" in name, "SIDE" in name),
                                    weight_kg=sku.weight_kg,
                                    context=PlacementContext.GAP_FILL,
                                    step_index=len(placements),
                                ))
                                boxes.append(c)
                                remaining[sku.sku_id] -= 1
                                added += 1
                                break
                            x += step
                        if added and placements[-1].sku_id == sku.sku_id and placements[-1].position.z == z and placements[-1].position.y == y:
                            break
                        y += step
                    if placements and placements[-1].sku_id == sku.sku_id and placements[-1].position.x >= x0:
                        break
                if placements and placements[-1].sku_id == sku.sku_id:
                    break
            if placements and placements[-1].sku_id == sku.sku_id:
                break
        # 每个腔最多一个，先验证；不合法就回滚到该腔前
        val = IndependentGlobalValidator.validate(container, placements, cargo)
        if not val.is_valid:
            # 回滚到最后一次合法快照（简化：丢弃本腔新增）
            while placements and str(placements[-1].placement_id).startswith("cav_"):
                placements.pop()
                boxes.pop()
                # remaining 不精确恢复：保守停止
            break

    final_raw = [{"x": p.position.x, "y": p.position.y, "z": p.position.z,
                  "dx": p.orientation.dx, "dy": p.orientation.dy, "dz": p.orientation.dz}
                 for p in placements]
    cav1 = solver._compute_cavity_diagnostics(final_raw, tensors)
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
    volume = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in placements)
    sol2 = SolverSolution("SUCCESS" if val.is_valid else "INVALID", container, placements,
                          len(placements), sum(c.quantity.required for c in cargo) - len(placements),
                          100.0 * volume / container.volume, sum(p.weight_kg for p in placements),
                          val, SolverTelemetry(runtime_ms=0, steps_committed=len(placements)))
    gate = evaluate_delivery(sol2, cargo, container)
    print("added", added, "valid", val.is_valid, "viol", len(val.violations),
          "final", _cavity_summary(cav1), "gate", gate.get("verdict"),
          "util", round(sol2.volume_utilization_pct, 2), "placed", len(placements))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
