"""门封件作业顺序：只准门区 + 必须最后装。

这是业务硬约束，不是利用率优化。
"""

from __future__ import annotations

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.loading.sequence_planner import compute_loading_order
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from tests.benchmark_suite import get_benchmark_case_1_14sku


def test_door_seal_confined_to_door_reserve_and_loaded_last():
    spec, raw, _, _, _ = get_benchmark_case_1_14sku()
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw)
    solver = UnifiedSolver(container)
    sol = solver.solve(cargo, time_budget=10)
    cut = float(getattr(solver, "_door_lockout_x", 0.0))
    door_ids = {c.sku_id for c in cargo if c.target_zone.name == "DOOR"}
    door = [p for p in sol.placements if p.sku_id in door_ids]
    main = [p for p in sol.placements if p.sku_id not in door_ids]
    assert door, "门封件至少应有一部分被放置"
    # 1) 门封件不得落在门区预留段之前
    assert all(p.position.x + p.orientation.dx >= cut - 1e-4 for p in door)
    # 2) 非门货不得进入门区预留段
    assert all(p.position.x + p.orientation.dx <= cut + 1e-4 for p in main)
    # 3) 装载顺序：所有门封件必须晚于所有非门货
    order = compute_loading_order(sol.placements, container).get("order") or []
    idx = {pid: i for i, pid in enumerate(order)}
    main_idx = [idx[p.placement_id] for p in main if p.placement_id in idx]
    door_idx = [idx[p.placement_id] for p in door if p.placement_id in idx]
    assert main_idx and door_idx
    assert min(door_idx) > max(main_idx)
