#!/usr/bin/env python3
"""WSLS P1/P2 原型报告：模板枚举 + 小柜柱位搜索。

不接生产 UnifiedSolver；用于验证：
    1. 2–3 SKU 混合模板能生成；
    2. 模板数量/层数/高度可控；
    3. 小柜柱位搜索能过独立验证器并调用 DeliveryGate。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.solver.stack_search import TemplateLimits, enumerate_all_templates, enumerate_templates
from backend.solver_v2.loading.sequence_planner import compute_loading_order
from backend.solver_v2.solver.stack_search.search_driver import SolverGate, solve_columns, solve_columns_dfs, to_evaluation
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from tests.benchmark_suite import get_benchmark_case_1_14sku


def _coverage() -> list[dict]:
    _, raw, _, _, _ = get_benchmark_case_1_14sku()
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    rem = {c.sku_id: c.quantity.required for c in cargo}
    groups = [
        ("door-rigid", "SKU-02", ["SKU-02", "SKU-03", "SKU-04"]),
        ("main-rigid", "SKU-05", ["SKU-05", "SKU-08", "SKU-13"]),
        ("door-elastic", "SKU-14", ["SKU-14", "SKU-02", "SKU-03"]),
    ]
    rows = []
    for name, base, ids in groups:
        t0 = time.time()
        templates = enumerate_all_templates(
            by, ids, rem, container_height=2.698,
            limits=TemplateLimits(max_layers=6, max_templates=40, max_branches=4000),
        )
        rows.append({
            "group": name, "bases": ids, "window": ids,
            "templates": len(templates),
            "mixed_templates": sum(1 for t in templates if len(t.counts) >= 2),
            "max_layers": max((t.layer_count for t in templates), default=0),
            "max_height_m": max((t.total_height for t in templates), default=0.0),
            "max_volume_m3": max((t.total_volume_m3 for t in templates), default=0.0),
            "elapsed_ms": round((time.time() - t0) * 1000, 2),
        })
    return rows


def _small_column_demo() -> dict:
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({
        "code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000,
    })
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    rem = {c.sku_id: c.quantity.required for c in cargo}
    templates = enumerate_templates(
        by, "A", ["A", "B"], rem, container_height=2.0,
        limits=TemplateLimits(max_layers=4, max_templates=20, max_branches=1000),
    )
    baseline = UnifiedSolver(container).solve(cargo, time_budget=3)
    baseline_gate = evaluate_delivery(
        baseline, cargo, container,
        sequence_report=compute_loading_order(baseline.placements, container),
    )
    baseline_info = {
        "placed": baseline.placed_count,
        "utilization_pct": round(baseline.volume_utilization_pct, 2),
        "validator_valid": bool(baseline.validation_result.is_valid),
        "gate": baseline_gate.get("verdict"),
    }
    state = solve_columns(
        container, cargo, templates, max_columns=4, beam_width=4,
        gate=SolverGate(container, cargo),
    )
    if state is None:
        return {"valid": False, "placed": 0}
    sol, gate, score = to_evaluation(state, cargo, container)
    dfs_state = solve_columns_dfs(
        container, cargo, templates, max_columns=4, node_budget=200,
        gate=SolverGate(container, cargo),
    )
    dfs = {"valid": False, "placed": 0}
    if dfs_state is not None:
        dfs_sol, dfs_gate, _ = to_evaluation(dfs_state, cargo, container)
        dfs = {
            "placed": len(dfs_state.placements),
            "utilization_pct": round(dfs_sol.volume_utilization_pct, 2),
            "validator_valid": bool(dfs_sol.validation_result.is_valid),
            "gate": dfs_gate.get("verdict"),
        }
    return {
        "baseline": baseline_info,
        "templates": len(templates),
        "columns": state.columns,
        "placed": len(state.placements),
        "utilization_pct": round(sol.volume_utilization_pct, 2),
        "validator_valid": bool(sol.validation_result.is_valid),
        "gate": gate.get("verdict"),
        "score": round(score, 2),
        "dfs": dfs,
    }


def main() -> int:
    report = {
        "coverage_14sku": _coverage(),
        "small_column_demo": _small_column_demo(),
        "note": "P1/P2 prototype only; not production; final validator/gate still authoritative",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
