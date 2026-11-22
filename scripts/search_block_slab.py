#!/usr/bin/env python3
"""整块引擎多起点搜索：随机种子 + 不同块深，取最好合法方案。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from scripts.prototype_block_slab import run_slabs
from tests.benchmark_suite import get_benchmark_case_1_14sku


def main() -> int:
    spec, raw, case_id, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    depths = (0.7, 0.8, 0.9)
    best = None
    t0 = time.time()
    for seed in range(30):
        sol = run_slabs(container, cargo, max_slab_depth=depths[seed % len(depths)],
                        random_seed=seed)
        if not sol.validation_result.is_valid:
            continue
        gate = evaluate_delivery(sol, cargo, container)
        key = (sol.volume_utilization_pct, -len(sol.validation_result.violations))
        if best is None or key > best[0]:
            best = (key, seed, depths[seed % len(depths)], sol, gate.get('verdict'))
        print(f"seed={seed} depth={depths[seed % len(depths)]} util={sol.volume_utilization_pct:.2f} "
              f"placed={sol.placed_count} valid={sol.validation_result.is_valid}")
    if best is None:
        print("no valid solution")
        return 1
    _, seed, depth, sol, gate = best
    print(f"BEST seed={seed} depth={depth} util={sol.volume_utilization_pct:.2f} "
          f"placed={sol.placed_count} gate={gate} elapsed={time.time()-t0:.1f}s")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
