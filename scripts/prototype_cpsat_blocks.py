#!/usr/bin/env python3
"""3D 精确装箱 v1：CP-SAT 全局铺满高复合块（研究原型）。

与 v0 的区别：
    v0 铺的是“单 SKU 满高列”，粒度过细；
    v1 直接铺 exact_recipe 的满高复合块（混合 SKU、填充率 95%+），
    CP-SAT 在柜底二维平面上做全局无重叠布局，目标最大化装入体积。

说明：研究原型，不接入 server/API；生产路径仍是 UnifiedSolver。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ortools.sat.python import cp_model

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    Orientation3D,
    Placement,
    PlacementContext,
    Point3D,
)
from backend.solver_v2.solver.bidirectional_ems_prototype import _sku_to_tensor
from backend.solver_v2.solver import exact_recipe_builder as er
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from tests.benchmark_suite import get_benchmark_case_1_14sku


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    tensors = [_sku_to_tensor(c, False) for c in cargo]
    rem = {c.sku_id: c.quantity.required for c in cargo}
    blocks = er.generate_mixed_height_blocks(
        tensors, rem, container.Lz, container.Ly, 1.5, True, False, 300)
    blocks = [b for b in blocks if b.dz >= container.Lz - 0.08]
    print(f"full-height blocks={len(blocks)}")
    if not blocks:
        return 1

    model = cp_model.CpModel()
    L = int(round(container.Lx * 1000))
    W = int(round(container.Ly * 1000))
    door_x = L - 200
    instances = []
    x_ivs, y_ivs = [], []
    sku_terms = {}
    for bi, blk in enumerate(blocks):
        dx, dy = int(round(blk.dx * 1000)), int(round(blk.dy * 1000))
        if dx > L or dy > W:
            continue
        max_copies = min(4, max(0, min(rem.get(sid, 0) // max(1, cnt)
                                      for sid, cnt in blk.sku_counts.items())))
        for k in range(max_copies):
            x = model.NewIntVar(0, L - dx, f"x_{bi}_{k}")
            y = model.NewIntVar(0, W - dy, f"y_{bi}_{k}")
            use = model.NewBoolVar(f"u_{bi}_{k}")
            xi = model.NewOptionalIntervalVar(x, dx, x + dx, use, f"xi_{bi}_{k}")
            yi = model.NewOptionalIntervalVar(y, dy, y + dy, use, f"yi_{bi}_{k}")
            if not blk.is_door_block:
                model.Add(x + dx <= door_x).OnlyEnforceIf(use)
            instances.append((blk, x, y, use, xi, yi))
            x_ivs.append(xi)
            y_ivs.append(yi)
            for sid, cnt in blk.sku_counts.items():
                sku_terms.setdefault(sid, []).append((use, cnt))
    for sid, terms in sku_terms.items():
        model.Add(sum(v * c for v, c in terms) <= rem.get(sid, 0))
    model.AddNoOverlap2D(x_ivs, y_ivs)
    model.Maximize(sum(int(round(b.cargo_vol * 1000)) * use for b, _, _, use, _, _ in instances))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 30.0
    solver.parameters.num_search_workers = 8
    t0 = time.time()
    status = solver.Solve(model)
    print('status', solver.StatusName(status), 'elapsed', round(time.time() - t0, 1))
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return 1

    placements = []
    for blk, x, y, use, _, _ in instances:
        if not solver.Value(use):
            continue
        px, py = solver.Value(x) / 1000.0, solver.Value(y) / 1000.0
        ctx = PlacementContext.DOOR_SEAL if blk.is_door_block else PlacementContext.MAIN_WALL
        for box in blk.boxes:
            name = box.orientation or "UPRIGHT_NORMAL"
            placements.append(Placement(
                placement_id=f"cb_{len(placements)}",
                instance_id=f"cb_{len(placements)}",
                sku_id=box.sku_id,
                position=Point3D(px + box.ox, py + box.oy, box.oz),
                orientation=Orientation3D(
                    box.dx, box.dy, box.dz, name,
                    "UPRIGHT" in name, "FLAT" in name, "SIDE" in name,
                ),
                weight_kg=box.weight_kg,
                context=ctx,
                step_index=len(placements),
            ))
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    volume = sum(p.volume for p in placements)
    print('placed', len(placements), 'util', round(100.0 * volume / container.volume, 2),
          'valid', val.is_valid, 'viol', len(val.violations))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
