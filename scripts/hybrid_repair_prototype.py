#!/usr/bin/env python3
"""Hybrid 原型：UnifiedSolver 全柜构造 + WSLS 局部断面修复。

流程：
    1. 跑严格 A 的 UnifiedSolver 基线；
    2. 找出未装刚性件；
    3. 选主区最后一个窗口 [cut-window, cut]；
    4. 移除该窗口内基线 placement；
    5. 用 WSLS 动态地面模板重排“窗口内已移除 + 未装刚性”；
    6. 拼回全柜，过 IndependentGlobalValidator/DeliveryGate；
    7. 只有刚性提升且验证通过才接受。

研究脚本，不接生产。
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import (
    CargoSKU, Placement, Point3D, QuantityPlan,
)
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.solver.stack_search.dynamic_floor import solve_floor_dynamic
from backend.solver_v2.solver.stack_search.search_driver import SolverGate, to_evaluation
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator
from tests.benchmark_suite import get_benchmark_case_1_14sku


def _rigid_placed(placements, cargo):
    rigid_ids = {c.sku_id for c in cargo if not c.quantity.is_elastic}
    return sum(1 for p in placements if p.sku_id in rigid_ids)


def _window_cargo(cargo, removed_counts, unplaced_counts):
    out = []
    for c in cargo:
        q = removed_counts.get(c.sku_id, 0) + unplaced_counts.get(c.sku_id, 0)
        if q <= 0:
            continue
        out.append(replace(c, quantity=QuantityPlan(
            required=q, min_quantity=0, max_quantity=q,
            is_elastic=c.quantity.is_elastic,
        )))
    return out


def main() -> int:
    spec, raw, _, _, _ = get_benchmark_case_1_14sku()
    full = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    t0 = time.time()
    solver = UnifiedSolver(full)
    base = solver.solve(cargo, time_budget=30)
    cut = float(getattr(solver, "_door_lockout_x", full.Lx))
    base_counts = Counter(p.sku_id for p in base.placements)
    unplaced = {}
    for c in cargo:
        n = c.quantity.required - base_counts.get(c.sku_id, 0)
        if n > 0:
            unplaced[c.sku_id] = n
    print("baseline", base.placed_count, round(base.volume_utilization_pct, 2),
          "rigid", _rigid_placed(base.placements, cargo), "cut", cut,
          "unplaced", unplaced, "elapsed", round(time.time() - t0, 1))

    # 只修主区最后 window_len；门区不碰
    for window_len in (2.0, 2.8):
        x0 = round(max(0.0, cut - window_len), 4)
        in_window = [p for p in base.placements
                     if p.position.x < cut - 1e-6 and p.position.x + p.orientation.dx > x0 + 1e-6]
        if not in_window:
            continue
        removed = Counter(p.sku_id for p in in_window)
        section_cargo = _window_cargo(cargo, removed, unplaced)
        if not section_cargo:
            continue
        section = InputAdapter.parse_container({
            "code": "REPAIR", "usable": {"L": window_len, "W": full.Ly, "H": full.Lz},
            "maxPayloadKg": full.max_payload_kg,
        })
        gate = SolverGate(section, section_cargo)
        st = solve_floor_dynamic(section, section_cargo, max_columns=40, beam_width=4, gate=gate)
        if st is None:
            print("window", window_len, "no wsls state")
            continue
        outside = [p for p in base.placements if p not in in_window]
        shifted = [
            Placement(p.placement_id, p.instance_id, p.sku_id,
                      Point3D(round(p.position.x + x0, 4), p.position.y, p.position.z),
                      p.orientation, p.weight_kg, p.context, p.step_index)
            for p in st.placements
        ]
        combined = outside + shifted
        val = IndependentGlobalValidator.validate(full, combined, cargo)
        vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in combined)
        sol = SolverSolution(
            "SUCCESS" if val.is_valid else "INVALID", full, combined, len(combined),
            sum(c.quantity.required for c in cargo) - len(combined),
            100.0 * vol / full.volume, sum(p.weight_kg for p in combined), val,
            SolverTelemetry(runtime_ms=0.0, steps_committed=len(combined)),
        )
        g = evaluate_delivery(sol, cargo, full)
        print("window", window_len, "removed", len(in_window), "wsls", len(st.placements),
              "combined", len(combined), "util", round(sol.volume_utilization_pct, 2),
              "rigid", _rigid_placed(combined, cargo), "valid", val.is_valid,
              "gate", g.get("verdict"), "blocked", g.get("blocked_by"))
        # 只验证可行性；是否接受由调用方判断。这里不修改生产。
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
