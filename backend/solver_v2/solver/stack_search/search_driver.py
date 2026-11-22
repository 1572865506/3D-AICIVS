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
from backend.solver_v2.loading.sequence_planner import compute_loading_order
from backend.solver_v2.validation.independent_validator import IndependentGlobalValidator

from .models import StackTemplate

EPS = 1e-4
GAP = 0.0


@dataclass(frozen=True)
class ColumnAction:
    """已提交的一根柱位：模板 + 地面位置。"""
    template: StackTemplate
    x: float
    y: float


@dataclass
class SearchState:
    """WSLS 搜索状态快照（与 ColumnState 同构，显式命名便于扩展）。"""
    placements: List[Placement] = field(default_factory=list)
    remaining: Dict[str, int] = field(default_factory=dict)
    actions: List[ColumnAction] = field(default_factory=list)
    score: float = 0.0
    snapshot_id: int = 0


@dataclass
class ColumnState:
    placements: List[Placement] = field(default_factory=list)
    remaining: Dict[str, int] = field(default_factory=dict)
    x: float = 0.0
    y: float = 0.0
    row_depth: float = 0.0
    columns: int = 0
    score: float = 0.0
    actions: List[ColumnAction] = field(default_factory=list)

    def clone(self) -> "ColumnState":
        return ColumnState(
            placements=list(self.placements), remaining=dict(self.remaining),
            x=self.x, y=self.y, row_depth=self.row_depth,
            columns=self.columns, score=self.score, actions=list(self.actions),
        )


class SolverGate:
    """把 WSLS 层候选接到 UnifiedSolver 的真实前置门禁。

    只用于原型/opt-in；不修改生产 solver 行为。
    """

    def __init__(self, container: ContainerSpec, cargo: Sequence[CargoSKU]):
        from backend.solver_v2.solver.unified_solver import UnifiedSolver
        self.solver = UnifiedSolver(container)
        self.solver._sku_tensor_map = {
            t.sku_id: t for t in self.solver._convert_cargo_skus_to_tensors(cargo)
        }
        self.solver._has_door_skus = any(
            getattr(c, "target_zone", None) is not None and c.target_zone.name == "DOOR"
            for c in cargo
        )
        self.solver._actual_door_zone_len = 0.2
        self.solver._door_lockout_x = round(container.Lx - 0.2, 4)
        self.solver._door_seal_confine = False
        self.solver._door_contiguous_mode = False
        self.solver._curr_payload_weight = 0.0
        self.solver._current_rejection_counts = {}
        self.solver._spatial_idx = None

    def check(self, cand: dict, raw_placements: List[dict]) -> bool:
        self.solver._curr_payload_weight = sum(p.get("weight_kg", 0.0) for p in raw_placements)
        return self.solver._check_candidate_validity_with_reason(cand, raw_placements)


def _can_consume(state: ColumnState, tpl: StackTemplate) -> bool:
    return all(state.remaining.get(sid, 0) >= n for sid, n in tpl.counts.items())


def _consume(state: ColumnState, tpl: StackTemplate) -> None:
    for sid, n in tpl.counts.items():
        state.remaining[sid] = state.remaining.get(sid, 0) - n


def _placement_to_dict(p: Placement) -> dict:
    return {
        "sku_id": p.sku_id, "x": p.position.x, "y": p.position.y, "z": p.position.z,
        "dx": p.orientation.dx, "dy": p.orientation.dy, "dz": p.orientation.dz,
        "weight_kg": p.weight_kg, "orientation": p.orientation.name,
        "context": p.context.value, "step": p.step_index,
    }


def _template_placements(
    tpl: StackTemplate, x: float, y: float, step: int,
    existing: Sequence[Placement] = (),
    gate: Optional[SolverGate] = None,
) -> Optional[List[Placement]]:
    out: List[Placement] = []
    raw = [_placement_to_dict(p) for p in existing]
    z = 0.0
    for idx, layer in enumerate(tpl.layers):
        # 上层在 base footprint 内居中，保证直接支撑
        cx = round(x + (tpl.base_footprint[0] - layer.dx) / 2.0, 4)
        cy = round(y + (tpl.base_footprint[1] - layer.dy) / 2.0, 4)
        placement = Placement(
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
        )
        cand = _placement_to_dict(placement)
        if gate is not None and not gate.check(cand, raw):
            return None
        out.append(placement)
        raw.append(cand)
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


def _center_state(state: ColumnState, container: ContainerSpec) -> ColumnState:
    """原型用：把整组柱位平移到柜体中心，避免左侧堆积导致 DG-011。

    只做整体平移，不删箱；平移后仍由验证器/门禁裁决。
    门区/多站场景不得使用该简化。
    """
    if not state.placements:
        return state
    xs0 = min(p.position.x for p in state.placements)
    xs1 = max(p.position.x + p.orientation.dx for p in state.placements)
    ys0 = min(p.position.y for p in state.placements)
    ys1 = max(p.position.y + p.orientation.dy for p in state.placements)
    dx = round((container.Lx - (xs1 - xs0)) / 2.0 - xs0, 4)
    dy = round((container.Ly - (ys1 - ys0)) / 2.0 - ys0, 4)
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return state
    out = state.clone()
    out.placements = [
        Placement(
            placement_id=p.placement_id, instance_id=p.instance_id, sku_id=p.sku_id,
            position=Point3D(round(p.position.x + dx, 4), round(p.position.y + dy, 4), p.position.z),
            orientation=p.orientation, weight_kg=p.weight_kg, context=p.context,
            step_index=p.step_index,
        ) for p in state.placements
    ]
    return out


def _evaluate(state: ColumnState, cargo: Sequence[CargoSKU], container: ContainerSpec) -> Tuple[bool, float, dict]:
    vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in state.placements)
    out = SolverSolution(
        "SUCCESS", container, state.placements, len(state.placements),
        sum(c.quantity.required for c in cargo) - len(state.placements),
        100.0 * vol / container.volume, sum(p.weight_kg for p in state.placements),
        IndependentGlobalValidator.validate(container, state.placements, cargo),
        SolverTelemetry(runtime_ms=0.0, steps_committed=len(state.placements)),
    )
    seq = compute_loading_order(state.placements, container)
    gate = evaluate_delivery(out, cargo, container, sequence_report=seq)
    score = out.volume_utilization_pct + 0.05 * sum(1 for p in state.placements)
    return bool(out.validation_result.is_valid), score, gate


def solve_columns(
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    templates: Sequence[StackTemplate],
    max_columns: int = 20,
    beam_width: int = 4,
    gate: Optional[SolverGate] = None,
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
                block = _template_placements(
                    tpl, px, py, step * 100 + len(child.placements),
                    existing=child.placements, gate=gate,
                )
                if block is None:
                    continue
                child.placements.extend(block)
                child.actions.append(ColumnAction(tpl, px, py))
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
        centered = _center_state(st, container)
        ok, score, _gate = _evaluate(centered, cargo, container)
        if ok and (best is None or score > best.score):
            best = centered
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
    seq = compute_loading_order(state.placements, container)
    gate = evaluate_delivery(sol, cargo, container, sequence_report=seq)
    return sol, gate, score


def solve_columns_dfs(
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    templates: Sequence[StackTemplate],
    max_columns: int = 8,
    node_budget: int = 2000,
    gate: Optional[SolverGate] = None,
) -> Optional[ColumnState]:
    """有限回溯版本：柱位级 DFS，节点预算耗尽即停。

    与 solve_columns 的 beam 版本共享同一套模板/门禁/验证逻辑；
    仅用于原型对比，不代表生产搜索。
    """
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    best: Optional[ColumnState] = None
    nodes = 0

    def score_state(st: ColumnState) -> float:
        vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in st.placements)
        return 100.0 * vol / container.volume + 0.05 * len(st.placements)

    def dfs(st: ColumnState, depth: int) -> None:
        nonlocal best, nodes
        if nodes >= node_budget:
            return
        nodes += 1
        if depth >= max_columns:
            if not st.placements:
                return
            ok, score, _gate = _evaluate(st, cargo, container)
            if ok and (best is None or score > score_state(best)):
                best = st.clone()
            return
        expanded = False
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
            block = _template_placements(
                tpl, px, py, depth * 100 + len(child.placements),
                existing=child.placements, gate=gate,
            )
            if block is None:
                continue
            child.placements.extend(block)
            child.actions.append(ColumnAction(tpl, px, py))
            child.columns += 1
            child.score = score_state(child)
            _advance(child, tpl, container)
            expanded = True
            dfs(child, depth + 1)
            if nodes >= node_budget:
                return
        if not expanded and st.placements:
            ok, score, _gate = _evaluate(st, cargo, container)
            if ok and (best is None or score > score_state(best)):
                best = st.clone()

    dfs(ColumnState(remaining=remaining), 0)
    if best is not None:
        best = _center_state(best, container)
    return best
