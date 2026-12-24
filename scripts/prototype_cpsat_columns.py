#!/usr/bin/env python3
"""3D 精确装箱 v0：CP-SAT 铺满高列到柜底（研究原型）。

模型：
    1. 从 exact_recipe_builder 生成满高列（dz≈柜高），每列是一个 3D 块；
    2. 每列允许若干副本；CP-SAT 决定 x/y 位置与是否使用；
    3. AddNoOverlap2D 保证柜底矩形互不重叠；
    4. 目标最大化装入货物体积；门区 0.2m 只允许门封列。

说明：这是研究原型，不接入 server/API；生产路径仍是 UnifiedSolver。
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

EPS = 1e-4


def _name(box) -> str:
    return box.orientation or "UPRIGHT_NORMAL"


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    tensors = [_sku_to_tensor(c, False) for c in cargo]
    rem = {c.sku_id: c.quantity.required for c in cargo}
    metas = er._extract_sku_metas(tensors, rem, True, False)
    cols = (er._make_pure_columns(metas, container.Lz, container.Ly, 1.2)
            + er._make_mixed_columns(metas, container.Lz, container.Ly, 1.2))
    cols = [c for c in cols if c.dz >= container.Lz - 0.03]
    # 去重 + 按体积排序
    seen, unique = set(), []
    for c in sorted(cols, key=lambda c: c.cargo_vol, reverse=True):
        key = (round(c.dx, 3), round(c.dy, 3), tuple(sorted(c.sku_counts.items())))
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)
    print(f"full-height unique columns={len(unique)}")

    model = cp_model.CpModel()
    L, W, H = (int(round(container.Lx * 1000)), int(round(container.Ly * 1000)),
               int(round(container.Lz * 1000)))
    door_x = L - 200
    instances = []
    x_ivs, y_ivs = [], []
    sku_terms = {}
    for ci, col in enumerate(unique):
        dx, dy, dz = int(round(col.dx * 1000)), int(round(col.dy * 1000)), int(round(col.dz * 1000))
        if dx > L or dy > W or dz > H + 2:
            continue
        max_copies = min(3, max(0, min(rem.get(sid, 0) // max(1, cnt)
                                      for sid, cnt in col.sku_counts.items())))
        for k in range(max_copies):
            x = model.NewIntVar(0, L - dx, f"x_{ci}_{k}")
            y = model.NewIntVar(0, W - dy, f"y_{ci}_{k}")
            use = model.NewBoolVar(f"use_{ci}_{k}")
            xi = model.NewOptionalIntervalVar(x, dx, x + dx, use, f"xi_{ci}_{k}")
            yi = model.NewOptionalIntervalVar(y, dy, y + dy, use, f"yi2_{ci}_{k}")
            if col.is_door:
                pass
            else:
                model.Add(x + dx <= door_x).OnlyEnforceIf(use)
            instances.append((col, x, y, use, xi, yi))
            x_ivs.append(xi)
            y_ivs.append(yi)
            for sid, cnt in col.sku_counts.items():
                sku_terms.setdefault(sid, []).append((use, cnt))
    for sid, terms in sku_terms.items():
        model.Add(sum(v * c for v, c in terms) <= rem.get(sid, 0))
    model.AddNoOverlap2D(x_ivs, y_ivs)
    model.Maximize(sum(int(round(c.cargo_vol * 1000)) * use for c, _, _, use, _, _ in instances))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 30.0
    solver.parameters.num_search_workers = 8
    t0 = time.time()
    status = solver.Solve(model)
    print('status', solver.StatusName(status), 'elapsed', round(time.time() - t0, 1))
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return 1

    placements = []
    for col, x, y, use, _, _ in instances:
        if not solver.Value(use):
            continue
        px, py = solver.Value(x) / 1000.0, solver.Value(y) / 1000.0
        ctx = PlacementContext.DOOR_SEAL if col.is_door else PlacementContext.MAIN_WALL
        for box in col.boxes:
            name = _name(box)
            placements.append(Placement(
                placement_id=f"cp_{len(placements)}",
                instance_id=f"cp_{len(placements)}",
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
