"""全宽整块引擎原型回归：14-SKU 应达到 92%+ 且几何 0 违规。

说明：
    这是研究原型，不接入 server/API；生产路径仍是 UnifiedSolver。
    断言只钉住“原型能力不回退”，门禁 DG-004 仍因 39 个刚性件未装而 REJECT。
"""

from __future__ import annotations

from backend.solver_v2.api.adapter import InputAdapter
from scripts.prototype_block_slab import run_slabs
from tests.benchmark_suite import get_benchmark_case_1_14sku


def test_full_width_block_slab_reaches_92pct_valid():
    spec, raw, _, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    sol = run_slabs(container, cargo, max_slab_depth=0.8)
    assert sol.validation_result.is_valid
    assert len(sol.validation_result.violations) == 0
    assert sol.volume_utilization_pct >= 92.0
    assert sol.placed_count >= 2100
