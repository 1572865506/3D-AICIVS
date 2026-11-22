"""WSLS 原型 opt-in 入口（库级，不接生产 API）。

用法：
    state, solution, gate = solve_wsls(container, cargo, window_ids=[...])
"""

from __future__ import annotations

from typing import Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec

from .lns import lns_improve_columns
from .models import StackTemplate, TemplateLimits
from .search_driver import (
    ColumnState, SolverGate, solve_columns, solve_columns_dfs, to_evaluation,
)
from .template_enumerator import enumerate_all_templates
from .window import select_window


def solve_wsls(
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    window_ids: Optional[Sequence[str]] = None,
    templates: Optional[Sequence[StackTemplate]] = None,
    max_columns: int = 8,
    beam_width: int = 4,
    node_budget: int = 500,
    use_lns: bool = True,
    limits: Optional[TemplateLimits] = None,
    floor_mode: str = "dfs",
):
    """运行 WSLS 原型；返回 (state, solution, gate)。失败时 state 为 None。"""
    rem = {c.sku_id: c.quantity.required for c in cargo}
    if window_ids is None:
        window = select_window(cargo, rem, k=3)
        window_ids = window.sku_ids
    if templates is None:
        by = {c.sku_id: c for c in cargo}
        templates = enumerate_all_templates(
            by, list(window_ids), rem, container.Lz,
            limits or TemplateLimits(max_layers=6, max_templates=40, max_branches=4000),
        )
    gate = SolverGate(container, cargo)
    state = None
    if floor_mode in ("floor", "dynamic"):
        try:
            if floor_mode == "dynamic":
                from .dynamic_floor import solve_floor_dynamic
                fs = solve_floor_dynamic(
                    container, cargo, max_columns=max_columns,
                    beam_width=beam_width, gate=gate, limits=limits,
                )
            else:
                from .floor_packer import solve_floor
                fs = solve_floor(
                    container, cargo, templates, max_columns=max_columns,
                    beam_width=beam_width, gate=gate,
                )
            if fs is not None:
                state = fs.to_column_state()
        except Exception:
            state = None
    if state is None:
        state = solve_columns_dfs(
            container, cargo, templates, max_columns=max_columns,
            node_budget=node_budget, gate=gate,
        )
    if state is None:
        state = solve_columns(
            container, cargo, templates, max_columns=max_columns,
            beam_width=beam_width, gate=gate,
        )
    if state is None:
        return None, None, None
    if use_lns:
        state = lns_improve_columns(state, container, cargo, templates, gate=gate)
    sol, gate_report, _score = to_evaluation(state, cargo, container)
    return state, sol, gate_report
