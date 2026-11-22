#!/usr/bin/env python3
"""全局精确块引擎 — 全宽/全高板块沿 X 拼柜原型（不改生产）。

思路：
    1. 门区仍用 bidirectional EMS 逆向封门；
    2. 主区用 exact_recipe_builder 生成 target_h=柜高、max_w=柜宽的大块；
    3. 每次选一个填充率高、宽度接近柜宽的大块，沿 X 推进；
    4. 最后用 gap fill 补剩余货物，并走独立验证器。

用法：
    python scripts/prototype_block_slab.py
"""

from __future__ import annotations

import copy
import random
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import PlacementContext
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.bidirectional_ems_prototype import (
    EMS,
    _SingleStrategyRunner,
    _EPS,
)
from backend.solver_v2.solver.exact_recipe_builder import generate_mixed_height_blocks
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from tests.benchmark_suite import get_benchmark_case_1_14sku


def run_slabs(container, cargo, max_slab_depth: float = 1.5,
              depth_candidates=None, block_limit: int = 80,
              tail_reserve: float = 0.0, random_seed: int | None = None,
              verbose: bool = False) -> SolverSolution:
    t0 = time.time()
    runner = _SingleStrategyRunner(container, cargo, "volume_first", False)
    # 14-SKU 的门封件在生产方案中也会分布到主区；这里让全货参与整块，
    # 门区只作为最后的收尾，避免 DOOR 件被锁在门区造成饥饿。
    door_lockout = 0.20
    door_min_x = container.Lx - door_lockout
    main_limit = door_min_x - max(0.0, tail_reserve)
    door_rem_ems = []
    main_tensors = list(runner.tensors)
    depths = depth_candidates or [max_slab_depth]
    rng = random.Random(random_seed) if random_seed is not None else None
    x = 0.0
    slab_count = 0
    while x < main_limit - 0.10:
        placed = False
        for depth in depths:
            avail = min(depth, main_limit - x)
            if avail < 0.15:
                continue
            blocks = generate_mixed_height_blocks(
                main_tensors, runner.rem_qty, container.Lz, container.Ly, avail,
                True, False, block_limit,
            )
            # 优先：宽度接近柜宽、填充率高、体积大
            blocks = [
                b for b in blocks
                if b.dx <= avail + _EPS
                and b.dy <= container.Ly + _EPS
                and b.dz <= container.Lz + _EPS
                and b.dy >= container.Ly - 0.08
            ]
            blocks.sort(
                key=lambda b: (b.fill_ratio, round(b.dy / max(1e-6, container.Ly), 3), b.cargo_vol),
                reverse=True,
            )
            if rng is not None:
                head = blocks[:12]
                rng.shuffle(head)
                blocks = head + blocks[12:]
            for block in blocks[:12]:
                if runner._try_place_block(block, x, 0.0, 0.0, PlacementContext.MAIN_WALL):
                    x = round(x + block.dx, 4)
                    slab_count += 1
                    placed = True
                    break
            if placed:
                break
        if not placed:
            break

    # 剩余主区/门区用单件回填
    # 主区剩余长度用单件回填，避免整块放不下时留下大段空隙。
    if x < door_min_x - 0.02:
        runner._fill_singles(
            [EMS(x, 0.0, 0.0, door_min_x, container.Ly, container.Lz)],
            main_tensors, reverse_x=False, context=PlacementContext.GAP_FILL,
            door_min_x=door_min_x)

    # 末段 0.2m door lockout 只允许门封件；避免非门封件越界。
    if verbose:
        print(f"  slabs={slab_count} x={x:.3f} door_min_x={door_min_x:.3f}")
    if x < container.Lx - 0.02:
        door_tensors = [t for t in runner.tensors
                        if t.zone_preference.name == "DOOR" and runner.rem_qty[t.sku_id] > 0]
        if door_tensors:
            runner._fill_singles(
                [EMS(x, 0.0, 0.0, container.Lx, container.Ly, container.Lz)],
                door_tensors, reverse_x=True, context=PlacementContext.DOOR_SEAL,
                door_min_x=x)
    placements = [r.placement for r in runner.placed]
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    volume = sum(p.volume for p in placements)
    return SolverSolution(
        "SUCCESS" if val.is_valid else "INVALID",
        container,
        placements,
        len(placements),
        sum(c.quantity.required for c in cargo) - len(placements),
        100.0 * volume / max(1e-9, container.volume),
        sum(p.weight_kg for p in placements),
        val,
        SolverTelemetry(runtime_ms=(time.time() - t0) * 1000.0, steps_committed=len(placements)),
    )


def _slab_candidates(runner, container, x, depth, limit=6):
    avail = min(depth, container.Lx - 0.20 - x)
    if avail < 0.15:
        return []
    blocks = generate_mixed_height_blocks(
        runner.tensors, runner.rem_qty, container.Lz, container.Ly, avail,
        True, False, 80,
    )
    blocks = [
        b for b in blocks
        if b.dx <= avail + _EPS
        and b.dy <= container.Ly + _EPS
        and b.dz <= container.Lz + _EPS
        and b.dy >= container.Ly - 0.08
    ]
    blocks.sort(key=lambda b: (b.fill_ratio, b.dy, b.cargo_vol), reverse=True)
    return blocks[:limit]


def _finish_state(runner, container, cargo, x):
    door_min_x = container.Lx - 0.20
    if x < door_min_x - 0.02:
        runner._fill_singles(
            [EMS(x, 0.0, 0.0, door_min_x, container.Ly, container.Lz)],
            runner.tensors, reverse_x=False, context=PlacementContext.GAP_FILL,
            door_min_x=door_min_x)
    if x < container.Lx - 0.02:
        door_tensors = [t for t in runner.tensors
                        if t.zone_preference.name == "DOOR" and runner.rem_qty[t.sku_id] > 0]
        if door_tensors:
            runner._fill_singles(
                [EMS(x, 0.0, 0.0, container.Lx, container.Ly, container.Lz)],
                door_tensors, reverse_x=True, context=PlacementContext.DOOR_SEAL,
                door_min_x=x)
    placements = [r.placement for r in runner.placed]
    val = IndependentGlobalValidator.validate(container, placements, cargo)
    volume = sum(p.volume for p in placements)
    return SolverSolution(
        "SUCCESS" if val.is_valid else "INVALID", container, placements, len(placements),
        sum(c.quantity.required for c in cargo) - len(placements),
        100.0 * volume / max(1e-9, container.volume),
        sum(p.weight_kg for p in placements), val,
        SolverTelemetry(runtime_ms=0.0, steps_committed=len(placements)),
    )


def run_slabs_beam(container, cargo, beam_width: int = 3,
                   depth: float = 0.8, max_steps: int = 20) -> SolverSolution:
    base = _SingleStrategyRunner(container, cargo, "volume_first", False)
    states = [(base, 0.0)]
    for _ in range(max_steps):
        children = []
        for runner, x in states:
            for block in _slab_candidates(runner, container, x, depth, 6):
                child = copy.deepcopy(runner)
                if child._try_place_block(block, x, 0.0, 0.0, PlacementContext.MAIN_WALL):
                    children.append((child, round(x + block.dx, 4)))
        if not children:
            break
        # 去重 + 保留装入体积最大的 beam_width 个状态
        seen = set()
        unique = []
        for runner, x in children:
            counts = {}
            for r in runner.placed:
                counts[r.placement.sku_id] = counts.get(r.placement.sku_id, 0) + 1
            sig = (x, tuple(sorted(counts.items())))
            if sig in seen:
                continue
            seen.add(sig)
            unique.append((runner, x))
        unique.sort(key=lambda s: sum(r.placement.volume for r in s[0].placed), reverse=True)
        states = unique[:beam_width]

    best = None
    for runner, x in states:
        sol = _finish_state(runner, container, cargo, x)
        if best is None or sol.volume_utilization_pct > best.volume_utilization_pct:
            best = sol
    assert best is not None
    return best


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    t0 = time.time()
    sol = run_slabs(container, cargo, max_slab_depth=0.8)
    print(
        f"{case_id} slabs={sol.placed_count} util={sol.volume_utilization_pct:.2f}% "
        f"valid={sol.validation_result.is_valid} viol={len(sol.validation_result.violations)} "
        f"elapsed={time.time()-t0:.1f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
