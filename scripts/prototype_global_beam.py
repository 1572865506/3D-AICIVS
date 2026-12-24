#!/usr/bin/env python3
"""全局 3D 布局引擎 — beam search 原型（不改生产求解器）。

思路：
    1. 门区沿用 bidirectional_ems 的逆向封门；
    2. 主区对 (EMS, mixed-height block) 做多分支 beam search；
    3. 每个 state 保存独立 runner 副本 + EMS 列表；
    4. 以已装入体积为主目标，保留 top-K 状态，抗贪心局部最优。

用法：
    python scripts/prototype_global_beam.py --time-budget 30 --beam-width 3
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from pathlib import Path
from typing import List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import PlacementContext
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.bidirectional_ems_prototype import (
    EMS,
    _SingleStrategyRunner,
    _update_ems_list,
)
from backend.solver_v2.solver.exact_recipe_builder import generate_mixed_height_blocks
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from tests.benchmark_suite import get_benchmark_case_1_14sku

_EPS = 1e-4


def packed_volume(runner: _SingleStrategyRunner) -> float:
    return sum(r.placement.volume for r in runner.placed)


def expand_state(runner: _SingleStrategyRunner, ems_list: List[EMS],
                 max_ems: int, max_blocks: int) -> List[Tuple[_SingleStrategyRunner, List[EMS]]]:
    """从一个状态扩展出候选子状态。"""
    main_tensors = [t for t in runner.tensors if t.zone_preference.name != "DOOR"]
    if not any(runner.rem_qty[t.sku_id] > 0 for t in main_tensors):
        return []
    out = []
    ems_sorted = sorted(
        ems_list,
        key=lambda e: (e.z0 >= 1e-3, e.dy < 0.45, round(e.x0, 2), round(e.z0, 2), round(e.y0, 2)),
    )[:max_ems]
    for ems in ems_sorted:
        if ems.volume < 0.04 or ems.dx < 0.25 or ems.dy < 0.25 or ems.dz < 0.30:
            continue
        front_wall = runner._has_front_wall(ems)
        blocks = generate_mixed_height_blocks(
            main_tensors, runner.rem_qty, ems.dz, ems.dy, ems.dx,
            False, runner.flexible_unspecified, 22,
        )
        blocks.sort(key=lambda b: runner._score_block(b, ems), reverse=True)
        for block in blocks[:max_blocks]:
            if runner._score_block(block, ems) < -1e8:
                continue
            positions = [ems.x1 - block.dx, ems.x0] if front_wall else [ems.x0]
            for bx0 in positions:
                if bx0 < ems.x0 - _EPS:
                    continue
                child = copy.deepcopy(runner)
                if child._try_place_block(block, bx0, ems.y0, ems.z0, PlacementContext.MAIN_WALL):
                    child_ems = _update_ems_list(
                        ems_list, bx0, ems.y0, ems.z0,
                        bx0 + block.dx, ems.y0 + block.dy, ems.z0 + block.dz,
                        child.min_sku_edge,
                    )
                    out.append((child, child_ems))
                    break
    return out


def run_beam(container, cargo, beam_width: int, time_budget: float,
             max_ems: int = 8, max_blocks: int = 4):
    base = _SingleStrategyRunner(container, cargo, "volume_first", False)
    door_min_x, door_rem_ems = base._pack_door_reverse()
    base_ems = [EMS(0.0, 0.0, 0.0, max(0.0, door_min_x), container.Ly, container.Lz)]
    states = [(base, base_ems)]
    deadline = time.time() + time_budget
    best = states[0]

    while time.time() < deadline and states:
        children = []
        for runner, ems_list in states:
            children.extend(expand_state(runner, ems_list, max_ems, max_blocks))
        if not children:
            break
        # 去重：件数 + 体积 + SKU 计数签名
        seen = set()
        unique = []
        for runner, ems_list in children:
            counts = {}
            for r in runner.placed:
                counts[r.placement.sku_id] = counts.get(r.placement.sku_id, 0) + 1
            sig = (len(runner.placed), round(packed_volume(runner), 2), tuple(sorted(counts.items())))
            if sig in seen:
                continue
            seen.add(sig)
            unique.append((runner, ems_list))
        unique.sort(key=lambda s: packed_volume(s[0]), reverse=True)
        states = unique[:beam_width]
        if states and packed_volume(states[0][0]) > packed_volume(best[0]):
            best = states[0]
            print(f"  beam step: states={len(states)} best_vol={packed_volume(best[0]):.3f}")

    runner, ems_list = best
    runner._fill_singles(ems_list, [t for t in runner.tensors if t.zone_preference.name != "DOOR"],
                         reverse_x=False, context=PlacementContext.GAP_FILL, door_min_x=door_min_x)
    placements = [r.placement for r in runner.placed]
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    volume = sum(p.volume for p in placements)
    util = 100.0 * volume / max(1e-9, container.volume)
    return SolverSolution(
        "SUCCESS" if val.is_valid else "INVALID",
        container,
        placements,
        len(placements),
        sum(c.quantity.required for c in cargo) - len(placements),
        util,
        sum(p.weight_kg for p in placements),
        val,
        SolverTelemetry(runtime_ms=0.0, steps_committed=len(placements)),
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--time-budget", type=float, default=30.0)
    ap.add_argument("--beam-width", type=int, default=3)
    args = ap.parse_args()
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    t0 = time.time()
    sol = run_beam(container, cargo, args.beam_width, args.time_budget)
    elapsed = time.time() - t0
    print(
        f"beam={args.beam_width} elapsed={elapsed:.1f}s placed={sol.placed_count} "
        f"util={sol.volume_utilization_pct:.2f}% valid={sol.validation_result.is_valid} "
        f"viol={len(sol.validation_result.violations)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
