"""
通用 3D 装柜构造与 Anytime 迭代加宽束搜索主内核（R2/R3/R4）。

用途：
- 整合 EMSSet + R3 约束内生复合块 + R4 地板优先 2D 分解 + R2 迭代加宽束搜索 + LNS；
- 实时硬约束预检门禁：碰撞、越界、支撑 >= 0.70、承重/同 SKU 层数、落地、严格竖放、
  重不压轻、顶空净高、人工举高、隔离净距、抗倾覆安全因子、多站 LIFO 及动态门区边界；
- 硬性清零弹性倒挂：只要存在可放置刚性 SKU，严格禁止放入弹性件；同 seed 100% 确定。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], budget_s, seed, options
- 输出：List[Placement]（0 硬约束违规、同 seed 100% 确定）

被谁调用：
- backend/solver_v2/engine/adapter.py、id_beam.py、floor_first.py、lns.py 及测试套件
"""
from dataclasses import dataclass
import math, random, time
from typing import Dict, List, Optional, Sequence, Tuple
from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, PackingRole, Placement, PlacementContext, Point3D, ZoneType
from backend.solver_v2.engine.blocks import CandidateBlock, gen_blocks
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.ems import EMS, EMSSet
from backend.solver_v2.engine.objective import score_state
from backend.solver_v2.engine.router import RoutePlan, route_solver_config

_TOL, _Z_TOL, _BUCKET_W = 1e-4, 0.015, 1.0


@dataclass
class _BoxMeta:
    """实时硬约束校验用轻量箱体元数据。"""

    x0: float; y0: float; z0: float; x1: float; y1: float; z1: float
    weight: float; sku_id: str; is_fragile: bool; allow_top: bool
    max_bearing: Optional[float]; max_pressure: Optional[float]; max_layers: Optional[int]
    layer_idx: int; top_load: float
    seg_tag: Optional[str]; incompat: Tuple[str, ...]; min_sep: float
    unload_stop: Optional[int] = None


def _compute_safe_door_depth(container: ContainerSpec, sku_map: Dict[str, CargoSKU]) -> float:
    """按门封 SKU 合法朝向几何计算保守安全封门深度（对齐独立验证器，零冻结模块依赖）。"""
    door_skus = [s for s in sku_map.values() if int(s.quantity.required) > 0 and (s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles)]
    if not door_skus:
        return float(container.door_zone_length_m)
    cs_area, max_res_depth = max(float(container.Ly) * float(container.Lz), 1e-6), 0.0
    for s in door_skus:
        qty = int(s.quantity.required)
        oris = s.orientation_policy.get_legal_orientations(s.box, PlacementContext.DOOR_SEAL) or s.orientation_policy.get_legal_orientations(s.box, PlacementContext.MAIN_WALL)
        if oris:
            best_o = min(oris, key=lambda o: o.dx)
            unit_depth, face_area = float(best_o.dx), max(float(best_o.dy) * float(best_o.dz), 1e-6)
        else:
            unit_depth, face_area = min(float(s.box.x), float(s.box.y)), max(float(s.box.y) * float(s.box.z), 1e-6)
        layer_cap = max(1, int(cs_area // face_area))
        target_share = max(1, layer_cap // max(1, len(door_skus)))
        res_qty = min(qty, max(target_share, min(qty, 2 * target_share)))
        if qty > 10 and res_qty >= qty:
            res_qty = max(target_share, int(qty * 0.4))
        max_res_depth = max(max_res_depth, math.ceil(res_qty / layer_cap) * unit_depth)
    min_depth = min(float(container.Lx) * 0.25, max(0.20, max_res_depth * 0.7))
    return min(float(container.door_zone_length_m), min_depth + 0.03)


def _lifo_ok(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float, s_c: int, m: _BoxMeta) -> bool:
    """多站 LIFO 实时硬门禁：后卸站不得晚于、阻挡或压在先卸站上方。"""
    if m.unload_stop is None or s_c == m.unload_stop:
        return True
    if s_c > m.unload_stop:
        lx0, ly0, lz0, lx1, ly1, lz1, ex0, ey0, ez0, ex1, ey1, ez1 = x0, y0, z0, x1, y1, z1, m.x0, m.y0, m.z0, m.x1, m.y1, m.z1
    else:
        lx0, ly0, lz0, lx1, ly1, lz1, ex0, ey0, ez0, ex1, ey1, ez1 = m.x0, m.y0, m.z0, m.x1, m.y1, m.z1, x0, y0, z0, x1, y1, z1
    if lx0 > ex1 + 1e-3:
        return False
    oy, oz = min(ly1, ey1) - max(ly0, ey0), min(lz1, ez1) - max(lz0, ez0)
    if oy > 1e-3 and oz > 1e-3 and lx1 > ex0 + 1e-3:
        return False
    return not (oy > 1e-3 and (min(lx1, ex1) - max(lx0, ex0)) > 1e-3 and lz0 >= ez1 - _Z_TOL)


class PlacementState:
    """可克隆增量装柜状态（含 X 轴分桶空间索引、多站索引、动态门区边界与已放计数）。"""

    __slots__ = ("container", "sku_map", "ems", "remaining", "placed_counts", "placements", "metas", "buckets", "stop_indices", "weight", "eff_lz", "has_door_skus", "has_multistop", "door_start")

    def __init__(self, container: ContainerSpec, sku_map: Dict[str, CargoSKU], remaining: Dict[str, int], ems: Optional[EMSSet] = None, *, _door_start: Optional[float] = None) -> None:
        self.container, self.sku_map = container, sku_map
        self.eff_lz = max(0.0, container.Lz - float(container.top_forklift_clearance_m))
        self.has_door_skus = any(s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles for s in sku_map.values())
        self.door_start = float(_door_start) if _door_start is not None else max(0.0, float(container.Lx) - _compute_safe_door_depth(container, sku_map))
        self.has_multistop = len({int(s.unload_stop) for s in sku_map.values() if s.unload_stop is not None}) >= 2
        self.ems = ems if ems is not None else EMSSet(container.Lx, container.Ly, self.eff_lz)
        self.remaining, self.placed_counts = dict(remaining), {sid: 0 for sid in sku_map}
        self.placements, self.metas, self.buckets, self.stop_indices, self.weight = [], [], {}, [], 0.0

    def clone(self) -> "PlacementState":
        st = PlacementState(self.container, self.sku_map, self.remaining, ems=self.ems.clone(), _door_start=self.door_start)
        st.placed_counts, st.placements = dict(self.placed_counts), list(self.placements)
        st.metas = [_BoxMeta(*m.__dict__.values()) for m in self.metas]
        st.buckets, st.stop_indices, st.weight = {k: list(v) for k, v in self.buckets.items()}, list(self.stop_indices), self.weight
        return st

    def _query(self, x0: float, x1: float, pad: float = 0.0) -> List[int]:
        seen, out = set(), []
        for b in range(int(math.floor((x0 - pad) / _BUCKET_W)), int(math.floor((x1 + pad) / _BUCKET_W)) + 1):
            for idx in self.buckets.get(b, ()):
                if idx not in seen:
                    seen.add(idx); out.append(idx)
        return out

    def _add_meta(self, m: _BoxMeta) -> None:
        idx = len(self.metas); self.metas.append(m)
        if m.unload_stop is not None: self.stop_indices.append(idx)
        for b in range(int(math.floor(m.x0 / _BUCKET_W)), int(math.floor(m.x1 / _BUCKET_W)) + 1):
            self.buckets.setdefault(b, []).append(idx)

    def has_rigid_remaining(self) -> bool:
        return any(q > 0 and not self.sku_map[sid].quantity.is_elastic for sid, q in self.remaining.items())

    def has_elastic_remaining(self) -> bool:
        return any(q > 0 and self.sku_map[sid].quantity.is_elastic for sid, q in self.remaining.items())

    def min_rem_dim(self, *, rigid_only: bool = False) -> float:
        vals = [min(self.sku_map[sid].box.x, self.sku_map[sid].box.y, self.sku_map[sid].box.z) for sid, q in self.remaining.items() if q > 0 and (not rigid_only or not self.sku_map[sid].quantity.is_elastic)]
        return min(vals) if vals else 0.0

    def _has_fwd_sup(self, x1: float, y0: float, y1: float, z0: float, z1: float, extra: Sequence[_BoxMeta]) -> bool:
        my, mz = 0.20 * (y1 - y0) - _TOL, 0.20 * (z1 - z0) - _TOL
        return any(abs(m.x0 - x1) <= 0.03 and (min(y1, m.y1) - max(y0, m.y0)) >= my and (min(z1, m.z1) - max(z0, m.z0)) >= mz for m in [self.metas[i] for i in self._query(x1 - 0.04, x1 + 0.04)] + list(extra))

    def try_commit_block(self, ems: EMS, block: CandidateBlock, *, strict_tipping: bool = False, exact_origin: bool = False) -> bool:
        """原子预检并提交候选块；任一箱体未通过实时硬约束则整块拒绝。"""
        c = self.container
        if self.weight + block.total_weight > c.max_payload_kg + 1e-5 or any(self.remaining.get(sid, 0) < cnt for sid, cnt in block.sku_counts):
            return False
        bx0, bz0 = ems.x0, ems.z0
        by0 = ems.y0 if (exact_origin or ems.y0 <= (c.Ly - ems.y1) + 1e-4) else (ems.y1 - block.dy)
        staged_m: List[_BoxMeta] = []; staged_p: List[Placement] = []
        load_d: Dict[int, float] = {}; st_d: Dict[int, float] = {}; base_step = len(self.placements)

        for i, item in enumerate(block.items):
            sku, ori = self.sku_map[item.sku_id], item.orientation
            x0, y0, z0 = bx0 + item.local_x, by0 + item.local_y, bz0 + item.local_z
            x1, y1, z1 = x0 + ori.dx, y0 + ori.dy, z0 + ori.dz
            if x0 < -_TOL or y0 < -_TOL or z0 < -_TOL or x1 > c.Lx + _TOL or y1 > c.Ly + _TOL or z1 > self.eff_lz + _TOL: return False
            op, stk = sku.orientation_policy, sku.stacking_policy
            if (op.allow_upright and not op.allow_flat and not op.allow_side and not ori.is_upright) or (z0 > 1e-3 and (stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY)): return False
            zp = sku.cargo_profile.zone_policy if sku.cargo_profile else None
            if zp and ((ZoneType.DOOR in zp.forbidden and x1 > self.door_start + _TOL) or (ZoneType.REAR in zp.forbidden and x0 <= c.rear_zone_length_m + _TOL)): return False
            if self.has_door_skus and x1 > self.door_start + _TOL and sku.target_zone != ZoneType.DOOR and PackingRole.DOOR_SEAL not in sku.packing_roles and (zp is None or (ZoneType.DOOR not in zp.allowed and ZoneType.DOOR not in zp.preferred)): return False
            hp = sku.cargo_profile.handling_policy if sku.cargo_profile else None
            if hp and hp.max_manual_lift_z_m is not None and z0 > hp.max_manual_lift_z_m + _TOL: return False
            seg, inc, msep = (hp.segregation_tag, hp.incompatible_tags, hp.min_separation_m) if hp else (None, (), 0.0)
            s_c = int(sku.unload_stop) if sku.unload_stop is not None else None
            if self.has_multistop and s_c is not None and (any(not _lifo_ok(x0, y0, z0, x1, y1, z1, s_c, self.metas[idx]) for idx in self.stop_indices) or any(not _lifo_ok(x0, y0, z0, x1, y1, z1, s_c, sm) for sm in staged_m)): return False

            sup_area, same_bl, supporters, area = 0.0, 0, [], max(ori.dx * ori.dy, 1e-9)

            def _chk(m: _BoxMeta, is_st: bool, ref: int) -> bool:
                nonlocal sup_area, same_bl
                if x0 < m.x1 - _TOL and x1 > m.x0 + _TOL and y0 < m.y1 - _TOL and y1 > m.y0 + _TOL and z0 < m.z1 - _TOL and z1 > m.z0 + _TOL: return False
                if (seg and seg in m.incompat) or (m.seg_tag and m.seg_tag in inc):
                    gx, gy, gz = max(0.0, m.x0 - x1, x0 - m.x1), max(0.0, m.y0 - y1, y0 - m.y1), max(0.0, m.z0 - z1, z0 - m.z1)
                    if math.sqrt(gx * gx + gy * gy + gz * gz) < max(msep, m.min_sep) - _TOL: return False
                if z0 > 1e-3 and abs(z0 - m.z1) <= _Z_TOL:
                    ox, oy = min(x1, m.x1) - max(x0, m.x0), min(y1, m.y1) - max(y0, m.y0)
                    if ox > 1e-4 and oy > 1e-4:
                        if not m.allow_top or (m.is_fragile and (sku.cargo_class == CargoClass.HEAVY or sku.weight_kg > m.weight * 1.4)): return False
                        if sku.weight_kg >= 12.0 and m.weight > 1e-6 and sku.weight_kg > m.weight * 1.4: return False
                        sup_area += ox * oy
                        if m.sku_id == sku.sku_id: same_bl = max(same_bl, m.layer_idx)
                        supporters.append((is_st, ref, ox * oy, m))
                if m.z0 > 1e-3 and abs(m.z0 - z1) <= 0.0205 and min(x1, m.x1) - max(x0, m.x0) > 1e-4 and min(y1, m.y1) - max(y0, m.y0) > 1e-4:
                    if (not stk.allow_stacking_on_top) or (sku.cargo_class == CargoClass.FRAGILE and m.weight > sku.weight_kg * 1.4) or (m.weight >= 12.0 and sku.weight_kg > 1e-6 and m.weight > sku.weight_kg * 1.4): return False
                return True

            pad = max(msep, 0.05) if (seg or inc) else 0.0
            if any(not _chk(self.metas[idx], False, idx) for idx in self._query(x0, x1, pad=pad)) or any(not _chk(sm, True, s_idx) for s_idx, sm in enumerate(staged_m)): return False

            layer_idx = 1
            if z0 > 1e-3:
                if sup_area / area < max(0.70, float(stk.min_support_ratio)) - 1e-4: return False
                layer_idx = same_bl + 1
                if stk.max_stack_layers is not None and layer_idx > stk.max_stack_layers: return False
                for is_st, ref, ov, m in supporters:
                    share = sku.weight_kg * (ov / max(sup_area, 1e-9))
                    tgt = st_d if is_st else load_d
                    new_load = m.top_load + tgt.get(ref, 0.0) + share
                    if (m.max_bearing is not None and new_load > m.max_bearing + 1e-4) or (m.max_pressure is not None and new_load / max((m.x1 - m.x0) * (m.y1 - m.y0), 1e-6) > m.max_pressure + 1e-4):
                        return False
                    tgt[ref] = tgt.get(ref, 0.0) + share

            staged_m.append(_BoxMeta(x0, y0, z0, x1, y1, z1, sku.weight_kg, sku.sku_id, sku.cargo_class == CargoClass.FRAGILE, stk.allow_stacking_on_top, stk.max_bearing_kg, stk.max_pressure_kg_m2, stk.max_stack_layers, layer_idx, 0.0, seg, inc, msep, s_c))
            step = base_step + i + 1
            staged_p.append(Placement(f"v2_p{step}", f"{sku.sku_id}#{step}", sku.sku_id, Point3D(round(x0, 5), round(y0, 5), round(z0, 5)), ori, sku.weight_kg, item.context, step))

        if strict_tipping and any(m.x1 < c.Lx - 0.04 - _TOL and 2.0 * (m.x1 - m.x0) < 1.5 * (m.z1 - m.z0) - _TOL and not self._has_fwd_sup(m.x1, m.y0, m.y1, m.z0, m.z1, staged_m) for m in staged_m):
            return False

        for ref, d in load_d.items(): self.metas[ref].top_load += d
        for ref, d in st_d.items(): staged_m[ref].top_load += d
        for m in staged_m: self._add_meta(m)
        self.placements.extend(staged_p); self.weight += block.total_weight
        for sid, cnt in block.sku_counts:
            self.remaining[sid] -= cnt; self.placed_counts[sid] = self.placed_counts.get(sid, 0) + cnt
        md = self.min_rem_dim()
        boxes = [EMS(bx0 + s[0], by0 + s[1], bz0 + s[2], bx0 + s[3], by0 + s[4], bz0 + s[5]) for s in block.sub_boxes] if block.sub_boxes else [EMS(bx0, by0, bz0, bx0 + block.dx, by0 + block.dy, bz0 + block.dz)]
        for b in boxes: self.ems.place(b, min_dim=md)
        return True

_PlacementState = PlacementState


def greedy_rollout(
    state: PlacementState, *, ems_strategy: str, rank_mode: str, strict_tipping: bool,
    max_steps: int = 180, hard_deadline: Optional[float] = None,
    max_ems_try: int = 8, max_blocks: int = 14, enable_composite: bool = True,
) -> PlacementState:
    """确定性贪心 rollout：固定最大步数主导，硬性先刚性后弹性（清零弹性倒挂）。"""
    dead_ems, elastic_unlocked = set(), not state.has_rigid_remaining()
    for _ in range(max_steps):
        if hard_deadline is not None and time.perf_counter() >= hard_deadline: break
        allow_el = elastic_unlocked or (not state.has_rigid_remaining())
        md = state.min_rem_dim(rigid_only=not allow_el)
        if md <= 0.0:
            if not allow_el and state.has_elastic_remaining():
                elastic_unlocked = True; dead_ems.clear(); continue
            break
        placed, tried = False, 0
        for ems in state.ems.candidates(k=len(state.ems), min_dim=md, strategy=ems_strategy):
            if ems in dead_ems: continue
            tried += 1
            blocks = gen_blocks(state.remaining, ems, state.container, state.placements, sku_map=state.sku_map, max_blocks=max_blocks, used_weight=state.weight, rank_mode=rank_mode, enable_composite=enable_composite, allow_elastic=allow_el, placed_counts=state.placed_counts, strict_tipping=strict_tipping)
            if any(state.try_commit_block(ems, blk, strict_tipping=strict_tipping) for blk in blocks):
                placed = True; break
            dead_ems.add(ems)
            if tried >= max_ems_try * 4: break
        if not placed:
            if not allow_el and state.has_elastic_remaining():
                elastic_unlocked = True; dead_ems.clear(); continue
            break
    return state


def solve_v2_construct(
    container: ContainerSpec, cargo_skus: Sequence[CargoSKU], *,
    budget_s: float = 5.0, seed: int = 42, options: Optional[Dict] = None,
) -> List[Placement]:
    """通用 3D 装柜 v2 主入口：多策略贪心 + R4 地板优先分解 + R2 迭代加宽束搜索 + LNS。"""
    from backend.solver_v2.engine.floor_first import run_floor_first_candidates
    from backend.solver_v2.engine.id_beam import run_id_beam_search
    from backend.solver_v2.engine.lns import improve_with_lns

    opts = dict(options) if options else {}
    hard_deadline = time.perf_counter() + max(3.5, float(budget_s) * 3.0)
    rng, sku_list = random.Random(int(seed)), list(cargo_skus)
    sku_map = {s.sku_id: s for s in sku_list}
    init_rem = {s.sku_id: int(s.quantity.required) for s in sku_list if s.quantity.required > 0}
    if not init_rem: return []
    route: RoutePlan = opts.get("route_plan") or route_solver_config(container, sku_list, budget_s=budget_s)
    weights, candidates = route.weights, []
    strategies = (
        (route.primary_ems_strategy, route.primary_rank_mode, True, 8, 14, route.enable_composite),
        ("xzy", "volume", True, 8, 14, route.enable_composite),
        ("xzy", "volume", True, 10, 16, False),
        ("dbl", "volume", True, 10, 16, False),
        ("dbl", "wall", True, 8, 14, route.enable_composite),
        ("xzy", "wall", True, 8, 14, False),
    )
    for strat, rmode, s_tip, k_ems, k_blk, use_comp in strategies:
        st = PlacementState(container, sku_map, init_rem)
        greedy_rollout(st, ems_strategy=strat, rank_mode=rmode, strict_tipping=s_tip, max_steps=route.rollout_max_steps, hard_deadline=hard_deadline, max_ems_try=k_ems, max_blocks=k_blk, enable_composite=use_comp)
        candidates.append((score_state(container, st.placements, st.remaining, sku_map, st.ems, weights), rng.random(), st))
    if getattr(route, "enable_floor_first", True):
        for ff_st in run_floor_first_candidates(container, sku_map, init_rem, rollout_max_steps=route.rollout_max_steps, hard_deadline=hard_deadline):
            candidates.append((score_state(container, ff_st.placements, ff_st.remaining, sku_map, ff_st.ems, weights), rng.random(), ff_st))
    candidates = run_id_beam_search(container, sku_map, init_rem, route, seed=int(seed), hard_deadline=hard_deadline, initial_candidates=candidates)
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    valid_cands = [st for _, _, st in candidates[:12] if validate_plan_hard_constraints(container, st.placements, sku_list).is_valid]
    if not valid_cands:
        valid_cands = [st for _, _, st in candidates[12:] if validate_plan_hard_constraints(container, st.placements, sku_list).is_valid][:1]
    if not valid_cands:
        st_safe = PlacementState(container, sku_map, init_rem)
        st_safe.door_start = max(0.0, float(container.Lx) - float(container.door_zone_length_m))
        greedy_rollout(st_safe, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps=route.rollout_max_steps, hard_deadline=hard_deadline, max_ems_try=8, max_blocks=12, enable_composite=False)
        if not validate_plan_hard_constraints(container, st_safe.placements, sku_list).is_valid: return []
        valid_cands = [st_safe]
    best_pls = valid_cands[0].placements
    if opts.get("enable_lns", True) and route.lns_iters > 0:
        best_pls = improve_with_lns(container, sku_list, valid_cands[0].placements, seed=int(seed), max_iters=route.lns_iters, hard_deadline=hard_deadline, weights=weights, strict_tipping=True, enable_gap_fill=route.enable_gap_fill)
        alt = max(valid_cands, key=lambda s: sum(p.volume for p in s.placements))
        if alt is not valid_cands[0] and sum(p.volume for p in alt.placements) > sum(p.volume for p in valid_cands[0].placements) + 1e-4:
            alt_pls = improve_with_lns(container, sku_list, alt.placements, seed=int(seed) + 7, max_iters=max(2, route.lns_iters // 2), hard_deadline=hard_deadline, weights=weights, strict_tipping=True, enable_gap_fill=route.enable_gap_fill)
            from backend.solver_v2.engine.lns import rebuild_state_from_placements
            s_best, s_alt = rebuild_state_from_placements(container, sku_map, init_rem, best_pls), rebuild_state_from_placements(container, sku_map, init_rem, alt_pls)
            if score_state(container, s_alt.placements, s_alt.remaining, sku_map, s_alt.ems, weights) > score_state(container, s_best.placements, s_best.remaining, sku_map, s_best.ems, weights) + 1e-5 and validate_plan_hard_constraints(container, alt_pls, sku_list).is_valid: best_pls = alt_pls
    return best_pls
