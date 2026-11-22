"""WSLS 模板枚举/窗口/朝向单测。"""

from __future__ import annotations

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.solver.stack_search import (
    TemplateLimits, enumerate_templates, select_window,
)
from backend.solver_v2.solver.stack_search.orientations import permitted_orientations
from tests.benchmark_suite import get_benchmark_case_1_14sku


def _cargo():
    _, raw, _, _, _ = get_benchmark_case_1_14sku()
    cargo = InputAdapter.parse_cargo_list(raw)
    return {c.sku_id: c for c in cargo}, cargo


def test_window_selects_two_or_three_types_and_door_phase():
    by, cargo = _cargo()
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    w = select_window(cargo, remaining, k=3)
    assert 2 <= len(w.sku_ids) <= 3
    assert w.phase == "DOOR_LAST"
    assert all(by[s].target_zone.name == "DOOR" for s in w.sku_ids)


def test_mixed_stack_template_uses_multiple_skus_and_height():
    by, cargo = _cargo()
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    skus = ["SKU-05", "SKU-08", "SKU-13"]
    templates = enumerate_templates(
        by, "SKU-05", skus, remaining, container_height=2.698,
        limits=TemplateLimits(max_layers=6, max_templates=30, max_branches=3000),
    )
    assert templates
    mixed = [t for t in templates if len(t.counts) >= 2]
    assert mixed, "应能生成跨 SKU 混合堆叠模板"
    for t in templates:
        assert t.total_height <= 2.698 + 1e-4
        assert t.layer_count <= 6
        assert all(l.dz > 0 for l in t.layers)
        # 上层 footprint 不得大于下层
        for lower, upper in zip(t.layers, t.layers[1:]):
            assert upper.dx <= lower.dx + 1e-4
            assert upper.dy <= lower.dy + 1e-4
    # 数量不超过剩余
    for t in templates:
        for sid, n in t.counts.items():
            assert n <= remaining[sid]


def test_door_template_does_not_mix_main_sku():
    by, cargo = _cargo()
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    templates = enumerate_templates(
        by, "SKU-02", ["SKU-02", "SKU-03", "SKU-04"], remaining,
        container_height=2.698, limits=TemplateLimits(max_layers=4, max_templates=20),
    )
    assert templates
    for t in templates:
        assert {l.sku_id for l in t.layers} <= {"SKU-02", "SKU-03", "SKU-04"}
        assert t.phase == "DOOR_LAST"


def test_orientations_respect_policy():
    by, _ = _cargo()
    # SKU-05 仅竖放；不能出现 FLAT/SIDE
    names = {o.name for o in permitted_orientations(by["SKU-05"])}
    assert "UPRIGHT_NORMAL" in names
    assert not any("FLAT" in n or "SIDE" in n for n in names)

    # SKU-02 允许平放；策略必须被保留
    names2 = {o.name for o in permitted_orientations(by["SKU-02"])}
    assert "FLAT_NORMAL" in names2


def test_column_search_builds_valid_layout_on_small_case():
    from backend.solver_v2.solver.stack_search.search_driver import solve_columns, to_evaluation
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    templates = enumerate_templates(
        by, "A", ["A", "B"], remaining, container_height=2.0,
        limits=TemplateLimits(max_layers=4, max_templates=20, max_branches=1000),
    )
    assert templates
    state = solve_columns(container, cargo, templates, max_columns=4, beam_width=4)
    assert state is not None
    assert state.placements
    sol, gate, _score = to_evaluation(state, cargo, container)
    assert sol.validation_result.is_valid
    # 小合成货量不足以让门禁 PASS；这里只验证门禁被真实调用并给出裁决。
    assert gate["verdict"] in ("PASS", "WARN", "REJECT")
    assert "checks" in gate


def test_all_base_enumeration_finds_mixed_door_templates():
    from backend.solver_v2.solver.stack_search import enumerate_all_templates
    by, cargo = _cargo()
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    templates = enumerate_all_templates(
        by, ["SKU-02", "SKU-03", "SKU-04"], remaining, container_height=2.698,
        limits=TemplateLimits(max_layers=6, max_templates=40, max_branches=4000),
    )
    assert templates
    assert any(len(t.counts) >= 2 for t in templates)
    for t in templates:
        assert t.phase == "DOOR_LAST"
        assert set(t.counts) <= {"SKU-02", "SKU-03", "SKU-04"}


def test_column_search_uses_real_precheck_gate():
    from backend.solver_v2.solver.stack_search.search_driver import SolverGate, solve_columns
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    templates = enumerate_templates(
        by, "A", ["A", "B"], {c.sku_id: c.quantity.required for c in cargo},
        container_height=2.0, limits=TemplateLimits(max_layers=4, max_templates=20),
    )
    state = solve_columns(container, cargo, templates, max_columns=4, beam_width=4,
                          gate=SolverGate(container, cargo))
    assert state is not None
    assert state.placements


def test_column_search_dfs_with_budget():
    from backend.solver_v2.solver.stack_search.search_driver import (
        SolverGate, solve_columns_dfs,
    )
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    templates = enumerate_templates(
        by, "A", ["A", "B"], {c.sku_id: c.quantity.required for c in cargo},
        container_height=2.0, limits=TemplateLimits(max_layers=4, max_templates=20),
    )
    state = solve_columns_dfs(
        container, cargo, templates, max_columns=4, node_budget=200,
        gate=SolverGate(container, cargo),
    )
    assert state is not None
    assert state.placements


def test_column_lns_returns_rebuilt_state():
    from backend.solver_v2.solver.stack_search.lns import lns_improve_columns
    from backend.solver_v2.solver.stack_search.search_driver import (
        SolverGate, solve_columns_dfs, to_evaluation,
    )
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    templates = enumerate_templates(
        by, "A", ["A", "B"], {c.sku_id: c.quantity.required for c in cargo},
        container_height=2.0, limits=TemplateLimits(max_layers=4, max_templates=20),
    )
    gate = SolverGate(container, cargo)
    state = solve_columns_dfs(container, cargo, templates, max_columns=4, node_budget=200, gate=gate)
    assert state is not None
    improved = lns_improve_columns(state, container, cargo, templates, gate=gate)
    assert improved is not None
    assert improved.placements


def test_wsls_optin_service_returns_solution_and_gate():
    from backend.solver_v2.solver.stack_search import solve_wsls
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    state, sol, gate = solve_wsls(container, cargo, window_ids=["A", "B"], max_columns=4, node_budget=200)
    assert state is not None
    assert sol is not None and sol.validation_result.is_valid
    assert gate["verdict"] in ("PASS", "WARN", "REJECT")


def test_floor_packer_returns_valid_state():
    from backend.solver_v2.solver.stack_search.floor_packer import solve_floor
    from backend.solver_v2.solver.stack_search.search_driver import SolverGate
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    by = {c.sku_id: c for c in cargo}
    templates = enumerate_templates(
        by, "A", ["A", "B"], {c.sku_id: c.quantity.required for c in cargo},
        container_height=2.0, limits=TemplateLimits(max_layers=4, max_templates=20),
    )
    state = solve_floor(
        container, cargo, templates, max_columns=20, beam_width=6,
        gate=SolverGate(container, cargo),
    )
    assert state is not None
    assert state.placements


def test_dynamic_floor_packer_synthetic():
    from backend.solver_v2.solver.stack_search.dynamic_floor import solve_floor_dynamic
    from backend.solver_v2.solver.stack_search.search_driver import SolverGate
    raw = [
        {"sku": "A", "name": "A", "w": 1.0, "d": 1.0, "h": 0.5, "weight": 10, "quantity": 4, "requirement": "随意"},
        {"sku": "B", "name": "B", "w": 0.5, "d": 0.5, "h": 0.25, "weight": 2, "quantity": 8, "requirement": "随意"},
    ]
    container = InputAdapter.parse_container({"code": "T", "usable": {"L": 4.0, "W": 4.0, "H": 2.0}, "maxPayloadKg": 1000})
    cargo = InputAdapter.parse_cargo_list(raw)
    state = solve_floor_dynamic(
        container, cargo, max_columns=20, beam_width=4,
        gate=SolverGate(container, cargo),
    )
    assert state is not None
    assert state.placements
