"""WSLS 原型 LNS：按柱位做“移除/替换/重建”，接受或回滚。

限制：
    - 只做单柱位邻域，不是完整 destroy-rebuild LNS；
    - 重建后仍过 SolverGate + IndependentGlobalValidator + DeliveryGate；
    - 研究原型，不接生产。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec

from .models import StackTemplate
from .search_driver import (
    ColumnAction, ColumnState, SolverGate, _evaluate, _template_placements,
)


def rebuild_from_actions(
    actions: Sequence[ColumnAction],
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    gate: Optional[SolverGate] = None,
) -> Optional[ColumnState]:
    """按柱位动作顺序重建完整状态；任一层门禁失败则返回 None。"""
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    state = ColumnState(remaining=remaining)
    for idx, action in enumerate(actions):
        tpl = action.template
        if any(state.remaining.get(sid, 0) < n for sid, n in tpl.counts.items()):
            return None
        block = _template_placements(
            tpl, action.x, action.y, idx * 100 + len(state.placements),
            existing=state.placements, gate=gate,
        )
        if block is None:
            return None
        state.placements.extend(block)
        for sid, n in tpl.counts.items():
            state.remaining[sid] = state.remaining.get(sid, 0) - n
        state.actions.append(action)
        state.columns += 1
    return state


def lns_improve_columns(
    state: ColumnState,
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    templates: Sequence[StackTemplate],
    gate: Optional[SolverGate] = None,
    max_rounds: int = 2,
    max_alternatives: int = 12,
) -> ColumnState:
    """对每根柱位尝试替换模板；只有重建后验证通过且评分提升才接受。"""
    if not state.actions:
        return state
    best = state
    best_ok, best_score, _ = _evaluate(best, cargo, container)
    current = list(state.actions)
    for _round in range(max(1, max_rounds)):
        improved = False
        for i, old in enumerate(current):
            candidates = [
                t for t in templates
                if t.template_id != old.template.template_id
                and t.base_footprint == old.template.base_footprint
            ][:max_alternatives]
            for alt in candidates:
                trial_actions = list(current)
                trial_actions[i] = ColumnAction(alt, old.x, old.y)
                trial = rebuild_from_actions(trial_actions, container, cargo, gate)
                if trial is None:
                    continue
                ok, score, _gate = _evaluate(trial, cargo, container)
                if ok and score > best_score + 1e-6:
                    best, best_ok, best_score = trial, ok, score
                    current = trial_actions
                    improved = True
                    break
        if not improved:
            break
    return best
