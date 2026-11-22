"""WSLS 地面 2D 柱位排布原型：自由矩形 + Guillotine 切分。

替代 search_driver 的行/列推进骨架：
    - 每个自由矩形可选择任意可放入的 StackTemplate；
    - 放好后把剩余区域切成右/上两个自由矩形；
    - beam 搜索保留多个地面状态；
    - 每层仍过 SolverGate，最终过 IndependentGlobalValidator/DeliveryGate。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement

from .search_driver import (
    ColumnAction, ColumnState, SolverGate, _evaluate, _template_placements,
)
from .models import StackTemplate

EPS = 1e-4


@dataclass(frozen=True)
class FreeRect:
    x: float
    y: float
    w: float
    h: float

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)


@dataclass
class FloorState:
    placements: List[Placement] = field(default_factory=list)
    remaining: Dict[str, int] = field(default_factory=dict)
    free: List[FreeRect] = field(default_factory=list)
    actions: List[ColumnAction] = field(default_factory=list)
    score: float = 0.0

    def clone(self) -> "FloorState":
        return FloorState(
            placements=list(self.placements), remaining=dict(self.remaining),
            free=list(self.free), actions=list(self.actions), score=self.score,
        )

    def to_column_state(self) -> ColumnState:
        return ColumnState(
            placements=list(self.placements), remaining=dict(self.remaining),
            columns=len(self.actions), score=self.score, actions=list(self.actions),
        )


def _split(rect: FreeRect, dx: float, dy: float, mode: str) -> List[FreeRect]:
    out: List[FreeRect] = []
    if mode == "horizontal":
        # 右侧整高 + 上方剩余
        if rect.w - dx > EPS:
            out.append(FreeRect(round(rect.x + dx, 4), rect.y, round(rect.w - dx, 4), rect.h))
        if rect.h - dy > EPS:
            out.append(FreeRect(rect.x, round(rect.y + dy, 4), dx, round(rect.h - dy, 4)))
    else:
        # 右侧本行高 + 上方整宽
        if rect.w - dx > EPS:
            out.append(FreeRect(round(rect.x + dx, 4), rect.y, round(rect.w - dx, 4), dy))
        if rect.h - dy > EPS:
            out.append(FreeRect(rect.x, round(rect.y + dy, 4), rect.w, round(rect.h - dy, 4)))
    return [r for r in out if r.w > EPS and r.h > EPS]


def _fits(rect: FreeRect, tpl: StackTemplate, container: ContainerSpec) -> bool:
    dx, dy = tpl.base_footprint
    return (rect.x + dx <= container.Lx + EPS and rect.y + dy <= container.Ly + EPS
            and dx <= rect.w + EPS and dy <= rect.h + EPS)


def _score_state(st: FloorState) -> float:
    vol = sum(p.orientation.dx * p.orientation.dy * p.orientation.dz for p in st.placements)
    return vol * 40.0 + len(st.placements) * 0.05


def solve_floor(
    container: ContainerSpec,
    cargo: Sequence[CargoSKU],
    templates: Sequence[StackTemplate],
    max_columns: int = 120,
    beam_width: int = 8,
    gate: Optional[SolverGate] = None,
) -> Optional[FloorState]:
    """自由矩形 beam：每步选一个自由矩形 + 模板，切分地面。"""
    remaining = {c.sku_id: c.quantity.required for c in cargo}
    initial = FloorState(remaining=remaining, free=[FreeRect(0.0, 0.0, container.Lx, container.Ly)])
    states = [initial]
    for step in range(max_columns):
        children: List[FloorState] = []
        for st in states:
            if not st.free:
                continue
            # 优先最大自由矩形，减少碎片
            rects = sorted(st.free, key=lambda r: r.area, reverse=True)[:4]
            for rect in rects:
                for tpl in templates:
                    if not _fits(rect, tpl, container):
                        continue
                    if any(st.remaining.get(sid, 0) < n for sid, n in tpl.counts.items()):
                        continue
                    for mode in ("horizontal", "vertical"):
                        child = st.clone()
                        child.free.remove(rect)
                        child.free.extend(_split(rect, tpl.base_footprint[0], tpl.base_footprint[1], mode))
                        # 只保留非重叠/正面积（切分自单一矩形，天然不重叠）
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
                        if len(children) > 400:
                            break
                    if len(children) > 400:
                        break
                if len(children) > 400:
                    break
        if not children:
            break
        children.sort(key=lambda s: s.score, reverse=True)
        states = children[:max(1, beam_width)]
    best: Optional[FloorState] = None
    for st in states:
        cs = st.to_column_state()
        ok, score, _gate = _evaluate(cs, cargo, container)
        if ok and (best is None or score > best.score):
            best = st
    return best
