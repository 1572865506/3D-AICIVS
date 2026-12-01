"""
通用地板优先 2D 分解构造策略（R4：2D MaxRects 铺底 + 面积均衡平台 + 顶面置顶 + 3D 精填）。

用途：
- 针对含不可堆叠/必须落地/重货底座/易碎顶帽混装的货单，提供与标准 3D 墙体构造互补的
  两阶段分解策略（作为 v2 多策略候选并行择优，绝不依赖僵硬阈值或硬编码）：
  1. 第一阶段（z=0 地板平面 2D MaxRects）：
     - 立柱锁定件（必须落地且禁顶叠）沿侧壁/内壁紧凑成排，绝不打碎大片中心地板；
     - 可承重底座按三种通用高度模式铺底：顶帽留空平台、面积均衡摊平平台（按底座总体积/地板面积
       自动摊平以最大化顶面承重面积）、满叠底座；
     - 多站货单严格按 unload_stop 降序分批排布，天然保持 LIFO；
  2. 第二阶段（顶面置顶 + 3D 残余空间补填）：
     - 优先在底座顶面 EMS（z0 > 0）铺装易碎/禁顶叠顶帽件，再由 greedy_rollout 精填。

输入/输出：
- 输入：ContainerSpec, sku_map, init_rem, hard_deadline 等
- 输出：List[PlacementState]（多模式合法候选状态）

被谁调用：
- backend/solver_v2/engine/construct.py、tests/test_r2_r3_idbeam_composite.py
"""
import time
from typing import Dict, List, NamedTuple, Optional, Tuple

from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, PackingRole, ZoneType
from backend.solver_v2.engine.blocks import (
    _is_floor_only_sku, _is_top_cap_sku, _materialize_homo, _max_layers_for_sku,
    gen_blocks, get_legal_orientations,
)
from backend.solver_v2.engine.construct import PlacementState, greedy_rollout
from backend.solver_v2.engine.ems import EMS

_EPS = 1e-5


class _Rect2D(NamedTuple):
    x0: float; y0: float; x1: float; y1: float

    @property
    def dx(self) -> float:
        return self.x1 - self.x0

    @property
    def dy(self) -> float:
        return self.y1 - self.y0


class _MaxRects2D:
    """轻量 2D MaxRects 地板空间管理器（支持 4 面切分与去包含）。"""

    __slots__ = ("lx", "ly", "rects")

    def __init__(self, lx: float, ly: float) -> None:
        self.lx, self.ly = float(lx), float(ly)
        self.rects: List[_Rect2D] = [_Rect2D(0.0, 0.0, self.lx, self.ly)]

    def place(self, bx0: float, by0: float, bx1: float, by1: float, min_dim: float = 0.05) -> None:
        unaffected, raw, md = [], [], max(min_dim, _EPS) - _EPS
        for r in self.rects:
            if r.x1 <= bx0 + _EPS or r.x0 >= bx1 - _EPS or r.y1 <= by0 + _EPS or r.y0 >= by1 - _EPS:
                unaffected.append(r); continue
            if bx0 - r.x0 > md: raw.append(_Rect2D(r.x0, r.y0, bx0, r.y1))
            if r.x1 - bx1 > md: raw.append(_Rect2D(bx1, r.y0, r.x1, r.y1))
            if by0 - r.y0 > md: raw.append(_Rect2D(r.x0, r.y0, r.x1, by0))
            if r.y1 - by1 > md: raw.append(_Rect2D(r.x0, by1, r.x1, r.y1))
        if not raw:
            self.rects = unaffected; return
        raw.sort(key=lambda r: r.dx * r.dy, reverse=True)
        kept: List[_Rect2D] = []
        for c in raw:
            if c.dx <= md or c.dy <= md:
                continue
            if any(u.x0 <= c.x0 + _EPS and u.x1 >= c.x1 - _EPS and u.y0 <= c.y0 + _EPS and u.y1 >= c.y1 - _EPS for u in unaffected):
                continue
            if any(p.x0 <= c.x0 + _EPS and p.x1 >= c.x1 - _EPS and p.y0 <= c.y0 + _EPS and p.y1 >= c.y1 - _EPS for p in kept):
                continue
            kept.append(c)
        self.rects = unaffected + kept


def _is_door_only_sku(sku: CargoSKU) -> bool:
    return bool(sku.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in sku.packing_roles)


def _place_sku_on_floor(
    state: PlacementState, mr: _MaxRects2D, sku: CargoSKU, *,
    target_height: float, side_wall_only: bool, strict_tipping: bool,
    platforms: Optional[List[EMS]] = None,
) -> int:
    """在 2D MaxRects 地板上按目标平台高度为单个 SKU 连续排布紧凑块，返回新放置箱数。"""
    placed_cnt, container = 0, state.container
    oris = get_legal_orientations(sku, EMS(0.0, 0.0, 0.0, mr.lx, mr.ly, state.eff_lz), container)
    if not oris:
        return 0
    is_cap = _is_top_cap_sku(sku)

    while state.remaining.get(sku.sku_id, 0) > 0:
        qty = state.remaining[sku.sku_id]
        rem_w = max(0.0, float(container.max_payload_kg) - state.weight)
        avail = min(qty, int((rem_w + 1e-6) // sku.weight_kg)) if sku.weight_kg > 1e-6 else qty
        if avail <= 0:
            break
        best_choice: Optional[Tuple[Tuple, float, float, object]] = None
        for r in mr.rects:
            if r.dx < 0.05 or r.dy < 0.05:
                continue
            near_wall = (r.y0 <= 1e-3) or (r.y1 >= mr.ly - 1e-3)
            ems_r = EMS(r.x0, r.y0, 0.0, r.x1, r.y1, state.eff_lz)
            for ori, ctx in oris:
                if ori.dx > r.dx + _EPS or ori.dy > r.dy + _EPS or ori.dz > state.eff_lz + _EPS:
                    continue
                mz = _max_layers_for_sku(sku, ems_r, ori)
                if mz <= 0:
                    continue
                if target_height > 1e-3 and not is_cap and mz >= 2:
                    nz_fit = int((target_height + _EPS) // ori.dz)
                    nz = max(1, min(mz, nz_fit))
                else:
                    nz = mz
                mx, my = int((r.dx + _EPS) // ori.dx), int((r.dy + _EPS) // ori.dy)
                if mx <= 0 or my <= 0:
                    continue
                ny = min(my, max(1, avail // max(1, nz)))
                nx = min(mx, max(1, avail // max(1, ny * nz)))
                cnt = nx * ny * nz
                if cnt <= 0 or cnt > avail: continue
                bdx, bdy = nx * ori.dx, ny * ori.dy
                by0 = r.y0 if r.y0 <= (mr.ly - r.y1) + 1e-4 else (r.y1 - bdy)
                score_k = (
                    (1 if near_wall else 0) if side_wall_only else 0,
                    -round(r.x0, 3),
                    round(bdy / max(r.dy, 1e-6), 3),
                    -round(abs(r.dy - bdy), 3),
                    round(bdx * bdy * nz * ori.dz, 4),
                )
                if best_choice is None or score_k > best_choice[0]:
                    best_choice = (score_k, r.x0, by0, _materialize_homo(sku, ori, ctx, nx, ny, nz, is_cap, False))

        if best_choice is None: break
        _, px0, py0, blk = best_choice
        if not state.try_commit_block(EMS(px0, py0, 0.0, px0 + blk.dx, py0 + blk.dy, state.eff_lz), blk, strict_tipping=strict_tipping, exact_origin=True):
            if len(blk.items) > 1:
                it0 = blk.items[0]
                single = _materialize_homo(sku, it0.orientation, it0.context, 1, 1, 1, is_cap, False)
                if state.try_commit_block(EMS(px0, py0, 0.0, px0 + single.dx, py0 + single.dy, state.eff_lz), single, strict_tipping=strict_tipping, exact_origin=True):
                    mr.place(px0, py0, px0 + single.dx, py0 + single.dy); placed_cnt += 1; continue
            break
        mr.place(px0, py0, px0 + blk.dx, py0 + blk.dy)
        if platforms is not None and not is_cap and not side_wall_only and blk.dz < state.eff_lz - 0.05:
            platforms.append(EMS(px0, py0, blk.dz, px0 + blk.dx, py0 + blk.dy, state.eff_lz))
        placed_cnt += len(blk.items)
    return placed_cnt


def _fill_elevated_subset(
    state: PlacementState, subset_ids: set, *, max_top_z: float,
    strict_tipping: bool, hard_deadline: Optional[float], platforms: Optional[List[EMS]] = None,
) -> None:
    """在底座精确顶面平台与顶面 EMS 上优先铺装指定子集（零悬空精准对齐）。"""
    if platforms:
        for plat in platforms:
            if hard_deadline is not None and time.perf_counter() >= hard_deadline: break
            eff_p = EMS(plat.x0, plat.y0, plat.z0, plat.x1, plat.y1, min(plat.z1, max_top_z))
            sub_rem = {sid: qty for sid, qty in state.remaining.items() if qty > 0 and sid in subset_ids}
            if eff_p.dz <= 0.05 or not sub_rem: continue
            blocks = gen_blocks(sub_rem, eff_p, state.container, state.placements, sku_map=state.sku_map, max_blocks=10, used_weight=state.weight, rank_mode="volume", enable_composite=False, allow_elastic=False, placed_counts=state.placed_counts, strict_tipping=strict_tipping)
            for blk in blocks:
                if state.try_commit_block(eff_p, blk, strict_tipping=strict_tipping, exact_origin=True): break
    dead: set = set()
    for _ in range(70):
        if hard_deadline is not None and time.perf_counter() >= hard_deadline: break
        sub_rem = {sid: qty for sid, qty in state.remaining.items() if qty > 0 and sid in subset_ids}
        if not sub_rem: break
        md = min(min(state.sku_map[sid].box.x, state.sku_map[sid].box.y, state.sku_map[sid].box.z) for sid in sub_rem)
        elevated = [e for e in state.ems.candidates(k=len(state.ems), min_dim=md, strategy="xzy") if e.z0 > 1e-3 and e not in dead]
        if not elevated: break
        placed = False
        for ems in elevated[:14]:
            eff_ems = EMS(ems.x0, ems.y0, ems.z0, ems.x1, ems.y1, min(ems.z1, max_top_z))
            if eff_ems.dz < md - _EPS: dead.add(ems); continue
            blocks = gen_blocks(sub_rem, eff_ems, state.container, state.placements, sku_map=state.sku_map, max_blocks=10, used_weight=state.weight, rank_mode="wall", enable_composite=False, allow_elastic=False, placed_counts=state.placed_counts, strict_tipping=strict_tipping)
            if any(state.try_commit_block(eff_ems, blk, strict_tipping=strict_tipping, exact_origin=eo) for blk in blocks for eo in (False, True)):
                placed = True; break
            dead.add(ems)
        if not placed: break


def run_floor_first_candidates(
    container: ContainerSpec, sku_map: Dict[str, CargoSKU], init_rem: Dict[str, int], *,
    rollout_max_steps: int = 180, hard_deadline: Optional[float] = None,
) -> List[PlacementState]:
    """执行地板优先 2D 分解多模式构造（面积均衡摊平平台 + 顶帽留空平台 + 满叠底座）。"""
    rigid_skus = [sku_map[sid] for sid, q in init_rem.items() if q > 0 and not sku_map[sid].quantity.is_elastic and not _is_door_only_sku(sku_map[sid])]
    if not rigid_skus:
        return []
    locked_floor = [s for s in rigid_skus if _is_floor_only_sku(s) and not s.stacking_policy.allow_stacking_on_top]
    top_caps = [s for s in rigid_skus if _is_top_cap_sku(s)]
    bases = [s for s in rigid_skus if not _is_top_cap_sku(s) and not (_is_floor_only_sku(s) and not s.stacking_policy.allow_stacking_on_top)]
    if not (top_caps or locked_floor) or not bases:
        return []

    eff_lz = max(0.0, container.Lz - float(container.top_forklift_clearance_m))
    max_cap_dz = max((s.box.z for s in top_caps), default=0.0)
    base_vol = sum(s.box.volume * init_rem[s.sku_id] for s in bases)
    floor_area = max(container.Lx * container.Ly * 0.85, 1e-6)
    spread_h = min(max(0.1, eff_lz - max_cap_dz), max(0.3, base_vol / floor_area)) if top_caps else 0.0
    reserve_h = max(0.1, eff_lz - max_cap_dz) if top_caps else 0.0
    stops = sorted({int(s.unload_stop or 0) for s in rigid_skus}, reverse=True)

    modes: List[Tuple[float, str]] = [(reserve_h, "xzy"), (spread_h, "dbl")] if top_caps else [(0.0, "dbl")]
    seen_h, uniq_modes = set(), []
    for h, s in modes:
        key = (round(h, 2), s)
        if key not in seen_h:
            seen_h.add(key); uniq_modes.append((h, s))

    out: List[PlacementState] = []
    for tgt_h, post_strat in uniq_modes:
        if hard_deadline is not None and time.perf_counter() >= hard_deadline:
            break
        st = PlacementState(container, sku_map, init_rem)
        mr = _MaxRects2D(st.door_start if st.has_door_skus else container.Lx, container.Ly)
        platforms: List[EMS] = []
        for stop_val in stops:
            for s in sorted([x for x in locked_floor if int(x.unload_stop or 0) == stop_val], key=lambda x: (-x.weight_kg, -x.box.x * x.box.y, x.sku_id)):
                _place_sku_on_floor(st, mr, s, target_height=0.0, side_wall_only=True, strict_tipping=True)
            for s in sorted([x for x in bases if int(x.unload_stop or 0) == stop_val], key=lambda x: (0 if x.cargo_class == CargoClass.HEAVY else 1, -x.weight_kg, -x.box.volume, x.sku_id)):
                _place_sku_on_floor(st, mr, s, target_height=tgt_h, side_wall_only=False, strict_tipping=True, platforms=platforms)
        if top_caps:
            base_ids, cap_ids = {s.sku_id for s in bases}, {s.sku_id for s in top_caps}
            if tgt_h > 1e-3:
                _fill_elevated_subset(st, base_ids, max_top_z=max(0.2, eff_lz - max_cap_dz), strict_tipping=True, hard_deadline=hard_deadline, platforms=platforms)
            _fill_elevated_subset(st, cap_ids, max_top_z=eff_lz, strict_tipping=True, hard_deadline=hard_deadline, platforms=platforms)
        greedy_rollout(
            st, ems_strategy=post_strat, rank_mode="volume" if post_strat == "dbl" else "wall",
            strict_tipping=True, max_steps=rollout_max_steps, hard_deadline=hard_deadline,
            max_ems_try=10, max_blocks=14, enable_composite=False,
        )
        out.append(st)
    return out
