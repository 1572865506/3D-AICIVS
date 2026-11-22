#!/usr/bin/env python3
"""严格 A 生产基线 A/B（真实 14-SKU 货单，受控）。

A: UnifiedSolver 严格 A，60s
B: 严格 A + LNS 60s
可选 C: 严格 A 120s

所有变体统一：
  - 门封硬顺序（f5d180d）
  - 门区预留 0.82（dba4b58）
  - IndependentGlobalValidator + DeliveryGate
  - 输出 rigid/gate/cavity/sequence。

不伪造线上用户 A/B；这是真实货单的受控 A/B。
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.loading.sequence_planner import compute_loading_order
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from tests.benchmark_suite import get_benchmark_case_1_14sku


def run_variant(name: str, time_budget: float, options: dict) -> dict:
    spec, raw, _, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    t0 = time.time()
    sol = UnifiedSolver(container).solve(cargo, time_budget=time_budget, options=options)
    elapsed = time.time() - t0
    seq = compute_loading_order(sol.placements, container)
    gate = evaluate_delivery(sol, cargo, container, sequence_report=seq)
    required = {c.sku_id: c.quantity.required for c in cargo}
    placed = Counter(p.sku_id for p in sol.placements)
    rigid_req = sum(c.quantity.required for c in cargo if not c.quantity.is_elastic)
    rigid_placed = sum(1 for p in sol.placements
                       if not next(c for c in cargo if c.sku_id == p.sku_id).quantity.is_elastic)
    qa = sol.telemetry.geometry_qa or {}
    cav = qa.get("cavities") or {}
    return {
        "variant": name,
        "time_budget_s": time_budget,
        "options": options,
        "elapsed_s": round(elapsed, 1),
        "placed": sol.placed_count,
        "utilization_pct": round(sol.volume_utilization_pct, 2),
        "rigid_placed": rigid_placed,
        "rigid_required": rigid_req,
        "rigid_pct": round(100.0 * rigid_placed / max(1, rigid_req), 2),
        "unplaced_by_sku": {s: max(0, q - placed.get(s, 0)) for s, q in required.items() if q - placed.get(s, 0) > 0},
        "sequence_feasible": bool(seq.get("feasible")),
        "gate": gate.get("verdict"),
        "gate_blocked_by": gate.get("blocked_by") or [],
        "gate_warnings": gate.get("warnings") or [],
        "cavity_total_m3": cav.get("total_volume_m3"),
        "cavity_abandoned_m3": (cav.get("category_volume_m3") or {}).get("STRATEGY_ABANDONED"),
        "sku14": placed.get("SKU-14", 0),
        "sku05": placed.get("SKU-05", 0),
        "sku07": placed.get("SKU-07", 0),
    }


def main() -> int:
    variants = [
        ("A_strict_a_60s", 60.0, {}),
        ("B_strict_a_lns_60s", 60.0, {"lns_enabled": True, "lns_budget_s": 60, "lns_rounds": 50}),
    ]
    results = [run_variant(*v) for v in variants]
    report = {"manifest": "14-SKU", "results": results,
              "note": "controlled A/B on real manifest; not live-user traffic"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    out = PROJECT_ROOT / "docs" / "strict_a_ab_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
