"""WSLS 柱位搜索原型：在地面排布 StackTemplate，最终过独立验证器。

边界：
    - 研究原型，不替换生产 UnifiedSolver；
    - 每根柱位内部层已由模板保证 footprint 收敛；
    - 最终整柜仍必须过 IndependentGlobalValidator / DeliveryGate；
    - 当前不处理门区/多站复杂交互，只验证柱位模板搜索骨架。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import (
    CargoSKU, ContainerSpec, Orientation3D, Placement, PlacementContext, Point3D,
)
from backend.solver_v2.solver.baseline_solver import SolverSolution, SolverTelemetry
from backend.solver_v2.validation.delivery_gate import evaluate_delivery
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator

from .models import StackTemplate

EPS = 1e-4
GAP = 0.0


@dataclass
class ColumnState:
    placements: List[Placement] = field(default_factory=list)
    remaining: Dict[str, int] = field(default_factory=dict)
    x: float = 0.0
    y: float = 0.0
    row_depth: float = 0.0
    columns: int = 0
    score: float = 0.0

    def clone(self) -> "ColumnState":
        return ColumnState(
            placements=list(self.placements), remaining=dict(self.remaining),
            x=self.x, y=self.y, row_depth=self.row_depth,
            columns=self.columns, score=self.score,
        )


def _can_consume(state: ColumnState, tpl: StackTemplate) -> bool:
    return all(state.remaining.get(sid, 0) >= n for sid, n in tpl.counts.items())


def _consume(state: ColumnState, tpl: StackTemplate) -> None:
    for sid, n in tpl.counts.items():
        state.remaining[sid] = state.remaining.get(sid, 0) - n


def _template_placements(tpl: StackTemplate, x: float, y: float, step: int) -> List[Placement]:
    out: List[Placement] = []
    z = 0.0
    for idx, layer in enumerate(tpl.layers):
        # 上层在 base footprint 内居中，保证直接支撑
        cx = round(x + (tpl.base_footprint[0] - layer.dx) / 2.0, 4)
        cy = round(y + (tpl.base_footprint[1] - layer.dy) / 2.0, 4)
        out.append(Placement(
            placement_id=f"wsls_{step}_{idx}_{layer.sku_id}",
            instance_id=f"wsls_inst_{step}_{idx}_{layer.sku_id}",
            sku_id=layer.sku_id,
            position=Point3D(cx, cy, round(z, 4)),
            orientation=Orientation3D(
                layer.dx, layer.dy, layer.dz, layer.orientation,
                is_upright="UPRIGHT" in layer.orientation,
                is_flat=layer.is_flat, is_side=layer.is_side,
            ),
            weight_kg=layer.weight_kg,
            context=(PlacementContext.DOOR_SEAL if tpl.phase == "DOOR_LAST"
                     else PlacementContext.MAIN_WALL),
            step_index=step,
        ))
        z = round(z + layer.dz, 4)
    return out


def _advance(state: ColumnState, tpl: StackTemplate, container: ContainerSpec) -> None:
    dx, dy = tpl.base_footprint
    state.x = round(state.x + dx + GAP, 4)
    state.row_depth = max(state.row_depth, dy)
    if state.x + dx > container.Lx + EPS:
        state.x = 0.0
        state.y = round(state.y + state.row_depth + GAP, 4)
        state.row_depth = dy


def _can_fit(state: ColumnState, tpl: StackTemplate, container: ContainerSpec) -> bool:
    dx, dy = tpl.base_footprint
    if state.x + dx > container.Lx + EPS:
        # 换行后是否还有高度
        if state.y + state.row_depth + dy > container.Ly + EPS:
            return False
    return state.y + dy <= container.Ly + EPS


def _evaluate(state: ColumnState, cargo: Sequence[CargoSKU], container: ContainerSpec) -> Tuple[bool, float, dict]:
    vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in state.placements)
    out = SolverSolution(
        "SUCCESS", container, state.placements, len(state.placements),
        sum(c.quantity.required for c in cargo) - len(state.placements),
        100.0 * vol / container.volume, sum(p.weight_kg for p in state.placements),
        IndependentGlobalValidator.validate(container, state.placements, cargo),
        SolverTelemetry(runtime_ms=0.0, steps_committed=len(state.placements)),
    )
    gate = evaluate_delivery(out, cargo, container)
    score = out.volume_utilization_pct + 0.05 * sum(1 for p in state.placements)
    return bool(out.validation_result.is_valid), score, gate


def solve_columns(
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    templates: Sequence[StackTemplate],
    max_columns: int = 20,
    beam_width: int = 4,
) -> Optional[ColumnState]:
    """束搜索：每个柱位选择模板；最后返回验证通过的最优状态。"""
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    states = [ColumnState(remaining=remaining)]
    for step in range(max_columns):
        children: List[ColumnState] = []
        for st in states:
            for tpl in templates:
                if not _can_consume(st, tpl):
                    continue
                dx, dy = tpl.base_footprint
                px, py = st.x, st.y
                if px + dx > container.Lx + EPS:
                    px, py = 0.0, round(st.y + st.row_depth, 4)
                if py + dy > container.Ly + EPS:
                    continue
                child = st.clone()
                child.x, child.y = px, py
                _consume(child, tpl)
                child.placements.extend(_template_placements(
                    tpl, px, py, step * 100 + len(child.placements)))
                child.columns += 1
                child.score += tpl.total_volume_m3 * 40.0 + tpl.rigid_count * 10.0
                _advance(child, tpl, container)
                children.append(child)
        if not children:
            break
        # 先去重（按已放数量/位置），再按 score 保留
        children.sort(key=lambda s: s.score, reverse=True)
        states = children[:max(1, beam_width)]
    best: Optional[ColumnState] = None
    for st in states:
        ok, score, _gate = _evaluate(st, cargo, container)
        if ok and (best is None or score > best.score):
            best = st
    return best


def to_evaluation(state: ColumnState, cargo: Sequence[CargoSKU], container: ContainerSpec):
    """返回 (solution, gate, score)，供原型脚本打印。"""
    ok, score, gate = _evaluate(state, cargo, container)
    vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in state.placements)
    sol = SolverSolution(
        "SUCCESS" if ok else "INVALID", container, state.placements, len(state.placements),
        sum(c.quantity.required for c in cargo) - len(state.placements),
        100.0 * vol / container.volume, sum(p.weight_kg for p in state.placements),
        IndependentGlobalValidator.validate(container, state.placements, cargo),
        SolverTelemetry(runtime_ms=0.0, steps_committed=len(state.placements)),
    )
    return sol, gate, score
