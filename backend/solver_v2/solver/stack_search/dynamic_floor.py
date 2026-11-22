"""WSLS 动态地面排布原型：按自由矩形即时选择 base/window/模板。

与 floor_packer 的区别：
    - 不再使用全局固定模板池；
    - 每个自由矩形按剩余 SKU + 可放入 footprint 选 base；
    - base + 2 个同阶段 SKU 生成模板并缓存；
    - 仍由 SolverGate/Validator/DeliveryGate 裁决。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement

from .floor_packer import EPS, FloorState, FreeRect, _fits, _score_state, _split
from .models import StackTemplate, TemplateLimits
from .orientations import permitted_orientations
from .search_driver import ColumnAction, SolverGate, _evaluate, _template_placements
from .template_enumerator import enumerate_templates
from .window import _phase_of


def _footprint_ok(sku: CargoSKU, rect: FreeRect, height: float) -> bool:
    for o in permitted_orientations(sku):
        if o.dx <= rect.w + EPS and o.dy <= rect.h + EPS and o.dz <= height + EPS:
            return True
    return False


def _dynamic_window(
    cargo: Sequence[CargoSKU], remaining: Dict[str, int], base: CargoSKU, k: int = 3,
) -> Tuple[str, ...]:
    """base + 同阶段、仍有剩余的 2 个 SKU；小 footprint/大剩余优先。"""
    phase = _phase_of(base)
    others = [
        c for c in cargo
        if c.sku_id != base.sku_id and remaining.get(c.sku_id, 0) > 0 and _phase_of(c) == phase
    ]
    others.sort(key=lambda c: (
        c.box.x * c.box.y,          # 小 footprint 优先
        -remaining.get(c.sku_id, 0),
        c.sku_id,
    ))
    return tuple([base.sku_id] + [c.sku_id for c in others[:max(0, k - 1)]])


def solve_floor_dynamic(
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    max_columns: int = 120,
    beam_width: int = 6,
    gate: Optional[SolverGate] = None,
    limits: Optional[TemplateLimits] = None,
) -> Optional[FloorState]:
    limits = limits or TemplateLimits(max_layers=6, max_templates=40, max_branches=4000)
    by = {c.sku_id: c for c in cargo}
    required = {c.sku_id: c.quantity.required for c in cargo}
    cache: Dict[Tuple[str, Tuple[str, ...]], List[StackTemplate]] = {}
    remaining = dict(required)
    states = [FloorState(remaining=remaining, free=[FreeRect(0, 0, container.Lx, container.Ly)])]

    def templates_for(base: CargoSKU, rect: FreeRect, rem: Dict[str, int]):
        window = _dynamic_window(cargo, rem, base, k=3)
        key = (base.sku_id, window)
        if key not in cache:
            cache[key] = enumerate_templates(
                by, base.sku_id, window, required, container.Lz, limits,
            )
        return [t for t in cache[key] if _fits(rect, t, container)]

    for step in range(max_columns):
        children: List[FloorState] = []
        for st in states:
            if not st.free:
                continue
            rects = sorted(st.free, key=lambda r: r.area, reverse=True)[:3]
            for rect in rects:
                # 只考虑能放入该矩形的 base；小 footprint 优先
                bases = [
                    c for c in cargo
                    if st.remaining.get(c.sku_id, 0) > 0 and _footprint_ok(c, rect, container.Lz)
                ]
                # 大 footprint 先占位，避免小件先把地面切碎，导致 SKU-05/06 无法进入。
                bases.sort(key=lambda c: (-(c.box.x * c.box.y), -st.remaining.get(c.sku_id, 0)))
                for base in bases[:5]:
                    for tpl in templates_for(base, rect, st.remaining)[:8]:
                        if any(st.remaining.get(sid, 0) < n for sid, n in tpl.counts.items()):
                            continue
                        for mode in ("horizontal", "vertical"):
                            child = st.clone()
                            child.free.remove(rect)
                            child.free.extend(_split(rect, tpl.base_footprint[0], tpl.base_footprint[1], mode))
                            block = _template_placements(
                                tpl, rect.x, rect.y, step * 100 + len(child.placements),
                                existing=child.placements, gate=gate,
                            )
                            if block is None:
                                continue
                            child.placements.extend(block)
                            for sid, n in tpl.counts.items():
                                child.remaining[sid] = child.remaining.get(sid, 0) - n
                            child.actions.append(ColumnAction(tpl, rect.x, rect.y))
                            child.score = _score_state(child)
                            children.append(child)
                            if len(children) > 500:
                                break
                        if len(children) > 500:
                            break
                    if len(children) > 500:
                        break
        if not children:
            break
        children.sort(key=lambda s: s.score, reverse=True)
        states = children[:max(1, beam_width)]
    best: Optional[FloorState] = None
    for st in states:
        ok, score, _gate = _evaluate(st.to_column_state(), cargo, container)
        if ok and (best is None or score > best.score):
            best = st
    return best
