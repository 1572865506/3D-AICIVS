"""
硬边界按类逐堵横墙构造器（Phase 2 - Transverse Wall-Section Builder）。

用途：
- 彻底改变自由 EMS 纵向劈厢的摆放方式，模拟仓库工人“一堵横墙装一类、按类从车头
  向车尾整齐码过去”的工业装柜作业；
- 核心机制：
  1. 每堵横墙硬锁切片边界 `x ∈ [cur_x, cur_x + wall_dx]`，主力 SKU 铺完后将伴侣件
     截断在主力齐平前沿 `lead_max_x` 内，消除墙间锯齿与地板空袋；
  2. 伴侣补宽仅取队列紧邻 3 个邻居或小批量/封顶件，严禁把后方大宗主力拆散穿插；
  3. 逐墙封顶 + 终态局部上层收口（刚性先填、弹性补空），保持低同类 X 跨度同时填满空腔；
  4. 支持满高横墙与不满柜低重心平铺两档候选，全部经过硬约束预检与确定性预算控制。

输入/输出：
- 输入：ContainerSpec, sku_map, init_rem, budget/deadline 等
- 输出：List[PlacementState]（参与 `solve_v2_construct` 候选择优）

被谁调用：
- backend/solver_v2/engine/construct.py、tests/test_wall_section_builder.py
"""
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.ems import EMS
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.engine.wall_planner import (
    is_confined_door_sku,
    is_door_sku,
    pick_local_companions,
    pick_slice_backfill_skus,
    pick_wall_depth,
    plan_wall_sequence,
)

if TYPE_CHECKING:
    from backend.solver_v2.engine.construct import PlacementState

_EPS = 1e-4


def _slice_fill_ratio(state: "PlacementState", x_lo: float, x_hi: float, target_lz: float) -> float:
    """计算切片 `[x_lo, x_hi] × [0, Ly] × [0, target_lz]` 的实际体积填充率。"""
    span_x = max(x_hi - x_lo, 1e-6)
    slice_vol = max(span_x * float(state.container.Ly) * max(target_lz, 0.1), 1e-9)
    occ = 0.0
    for p in state.placements:
        ov_x = min(p.max_x, x_hi) - max(p.min_x, x_lo)
        if ov_x > 1e-5:
            occ += ov_x * max(0.0, p.max_y - p.min_y) * max(0.0, min(p.max_z, target_lz) - p.min_z)
    return occ / slice_vol


def _clipped_slice_ems(
    state: "PlacementState", x_lo: float, x_hi: float, target_lz: float,
    min_dim: float, *, z_min: float = 0.0, pocket_back_x: Optional[float] = None,
) -> List[EMS]:
    """将全局 EMS 裁剪到当前横墙切片；对跨越 x_lo 的开放底面凹槽允许回退至 pocket_back_x 顺延贴合。"""
    md = max(min_dim, 0.04) - _EPS
    back_lim = x_lo if pocket_back_x is None else min(x_lo, max(0.0, float(pocket_back_x)))
    min_recess_dy = max(md, float(state.container.Ly) * 0.22)
    out, seen = [], set()
    for sp in state.ems.spaces:
        # 仅对跨过当前墙前沿 x_lo 且宽度足够的开放底面/大凹槽保留其真实起点 sp.x0（下限 back_lim），
        # 防止新墙硬从 x_lo 起墙把异深伴侣后方浅口袋永久封死，同时避免零碎小缝跨墙拉散同类 X 跨度
        can_nest = (
            back_lim < x_lo - 1e-4
            and sp.z0 <= 1e-3
            and sp.dy >= min_recess_dy
            and sp.x0 < x_lo - 0.03
            and sp.x1 > x_lo + 0.05
        )
        eff_x0 = max(sp.x0, back_lim) if can_nest else max(sp.x0, x_lo)
        cx0, cx1 = eff_x0, min(sp.x1, x_hi)
        cz0, cz1 = max(sp.z0, z_min), min(sp.z1, target_lz)
        if cx1 - cx0 < md or sp.dy < md or cz1 - cz0 < md:
            continue
        sub = EMS(round(cx0, 5), round(sp.y0, 5), round(cz0, 5), round(cx1, 5), round(sp.y1, 5), round(cz1, 5))
        if sub not in seen:
            seen.add(sub)
            out.append(sub)
    out.sort(key=lambda s: (round(s.z0, 3), round(s.x0, 3), round(s.y0, 3), -s.volume))
    return out


def _slice_support_anchors(
    state: "PlacementState", x_lo: float, x_hi: float, target_lz: float,
    min_dim: float, *, z_min: float = 1e-3, pocket_back_x: Optional[float] = None,
) -> List[EMS]:
    """在指定 X 区间内提取实底箱顶锚点，确保高空封顶不发生悬空拒放。"""
    md = max(min_dim, 0.04) - _EPS
    anchors, seen = [], set()
    for sp in _clipped_slice_ems(state, x_lo, x_hi, target_lz, min_dim, z_min=z_min, pocket_back_x=pocket_back_x)[:18]:
        xs, ys = set(), set()
        for idx in state._query(sp.x0, sp.x1):
            m = state.metas[idx]
            if abs(m.z1 - sp.z0) <= 1e-3 and m.allow_top:
                if min(sp.x1, m.x1) - max(sp.x0, m.x0) >= md and min(sp.y1, m.y1) - max(sp.y0, m.y0) >= md:
                    xs.add(round(max(sp.x0, m.x0), 4))
                    ys.add(round(max(sp.y0, m.y0), 4))
        for ax in sorted(xs)[:4]:
            for ay in sorted(ys)[:4]:
                if sp.x1 - ax >= md and sp.y1 - ay >= md:
                    sub = EMS(ax, ay, sp.z0, sp.x1, sp.y1, sp.z1)
                    if sub not in seen:
                        seen.add(sub)
                        anchors.append(sub)
                        if len(anchors) >= 28:
                            return anchors
    return anchors


def _fill_slice_with_sku_subset(
    state: "PlacementState", allowed_sids: Sequence[str], x_lo: float, x_hi: float,
    target_lz: float, *, allow_elastic: bool, strict_tipping: bool,
    hard_deadline: Optional[float], exec_budget: Optional[ExecutionBudget],
    max_commits: int = 28, z_min: float = 0.0, allow_single_fallback: bool = False,
    pocket_back_x: Optional[float] = None,
) -> int:
    """在硬切片 `[x_lo, x_hi] × [z_min, target_lz]` 内用指定 SKU 子集执行满宽横排与实底补缝。"""
    placed_n, dead = 0, set()
    for _ in range(max_commits):
        if (exec_budget is not None and exec_budget.exhausted) or (
            hard_deadline is not None and time.perf_counter() >= hard_deadline
        ):
            break
        sub_rem = {sid: state.remaining.get(sid, 0) for sid in allowed_sids if state.remaining.get(sid, 0) > 0}
        if not sub_rem:
            break
        md = min(min(state.sku_map[s].box.x, state.sku_map[s].box.y, state.sku_map[s].box.z) for s in sub_rem)
        committed = False
        for sp in _clipped_slice_ems(state, x_lo, x_hi, target_lz, md, z_min=z_min, pocket_back_x=pocket_back_x):
            if sp in dead:
                continue
            if exec_budget is not None and exec_budget.exhausted:
                break
            blks = gen_blocks(
                sub_rem, sp, state.container, state.placements,
                sku_map=state.sku_map, max_blocks=10, used_weight=state.weight,
                rank_mode="wall", enable_composite=True, allow_elastic=allow_elastic,
                placed_counts=state.placed_counts, strict_tipping=strict_tipping,
                door_open_stability=state.door_open_stability, min_composite_fill=0.80,
            )
            for blk in blks:
                if exec_budget is not None and not exec_budget.consume(1):
                    return placed_n
                if state.try_commit_block(sp, blk, strict_tipping=strict_tipping, try_alt_y=allow_single_fallback):
                    placed_n += len(blk.items)
                    committed = True
                    dead.clear()
                    break
            if committed:
                break
            if allow_single_fallback:
                singles = gen_blocks(
                    sub_rem, sp, state.container, state.placements,
                    sku_map=state.sku_map, max_blocks=6, used_weight=state.weight,
                    rank_mode="wall", enable_composite=False, allow_elastic=allow_elastic,
                    single_box_only=True, placed_counts=state.placed_counts,
                    strict_tipping=strict_tipping, door_open_stability=state.door_open_stability,
                )
                for blk in singles:
                    if exec_budget is not None and not exec_budget.consume(1):
                        return placed_n
                    if state.try_commit_block(sp, blk, strict_tipping=strict_tipping, try_alt_y=True):
                        placed_n += len(blk.items)
                        committed = True
                        dead.clear()
                        break
                if committed:
                    break
            dead.add(sp)
        if not committed:
            for sub in _slice_support_anchors(state, x_lo, x_hi, target_lz, md, z_min=max(1e-3, z_min), pocket_back_x=pocket_back_x):
                if exec_budget is not None and exec_budget.exhausted:
                    break
                blks = gen_blocks(
                    sub_rem, sub, state.container, state.placements,
                    sku_map=state.sku_map, max_blocks=8, used_weight=state.weight,
                    rank_mode="wall", enable_composite=False, allow_elastic=allow_elastic,
                    placed_counts=state.placed_counts, strict_tipping=strict_tipping,
                    door_open_stability=state.door_open_stability,
                )
                for blk in blks:
                    if exec_budget is not None and not exec_budget.consume(1):
                        return placed_n
                    if state.try_commit_block(sub, blk, strict_tipping=strict_tipping, exact_origin=True):
                        placed_n += len(blk.items)
                        committed = True
                        dead.clear()
                        break
                if committed:
                    break
        if not committed:
            break
    return placed_n


def _sweep_upper_and_tail_pockets(
    state: "PlacementState", queue: Sequence[str], sku_tiers: Dict[str, int],
    target_lz: float, *, hard_deadline: Optional[float], exec_budget: Optional[ExecutionBudget],
) -> None:
    """终态横墙封顶与尾区收口：先刚性后弹性，按局部 2.4m 段把墙顶与尾区空腔填实。"""
    if not state.placements:
        return
    full_lx = float(state.container.Lx)
    passes = [False, True] if state.has_elastic_remaining() else [False]
    for allow_el in passes:
        if (exec_budget is not None and exec_budget.exhausted) or (
            hard_deadline is not None and time.perf_counter() >= hard_deadline
        ):
            break
        sku_x_sum, sku_cnt = {}, {}
        for p in state.placements:
            sku_x_sum[p.sku_id] = sku_x_sum.get(p.sku_id, 0.0) + 0.5 * (p.min_x + p.max_x)
            sku_cnt[p.sku_id] = sku_cnt.get(p.sku_id, 0) + 1
        sku_cx = {sid: sku_x_sum[sid] / max(1, sku_cnt[sid]) for sid in sku_x_sum}

        max_x, seg_w, sx = max(p.max_x for p in state.placements), 2.4, 0.0
        while sx < max_x - 0.05:
            if (exec_budget is not None and exec_budget.exhausted) or (
                hard_deadline is not None and time.perf_counter() >= hard_deadline
            ):
                break
            sx_hi = min(full_lx, sx + seg_w)
            mid_x = 0.5 * (sx + sx_hi)
            seg_sids = [
                s for s in queue
                if state.remaining.get(s, 0) > 0 and (allow_el or not state.sku_map[s].quantity.is_elastic)
                and not (state.has_door_skus and is_confined_door_sku(state.sku_map[s], state.door_seal_confine) and sx_hi < state.door_band_start - 0.05)
                and ((s in sku_cx and abs(sku_cx[s] - mid_x) <= 2.4) or (s not in sku_cx) or sku_tiers.get(s, 0) >= 2)
            ]
            if seg_sids:
                _fill_slice_with_sku_subset(
                    state, seg_sids[:28], sx, sx_hi, target_lz,
                    allow_elastic=allow_el, strict_tipping=True,
                    hard_deadline=hard_deadline, exec_budget=exec_budget, max_commits=14, z_min=0.20,
                )
                for p in state.placements:
                    if p.sku_id not in sku_cx:
                        sku_cx[p.sku_id] = 0.5 * (p.min_x + p.max_x)
            sx += seg_w

        # 第二遍低稀疏段全范围补洞（多 SKU 杂散单放宽至 0.88，少 SKU 保持横墙聚类仅对 <0.78 稀疏段激活）
        dense_w = 1.8 if len(queue) >= 12 else 2.4
        dense_thresh = 0.88 if len(queue) >= 12 else 0.78
        dx_cur = 0.0
        while dx_cur < max_x - 0.05:
            if (exec_budget is not None and exec_budget.exhausted) or (
                hard_deadline is not None and time.perf_counter() >= hard_deadline
            ):
                break
            dx_hi = min(full_lx, dx_cur + dense_w)
            if _slice_fill_ratio(state, dx_cur, dx_hi, target_lz) < dense_thresh:
                open_sids = pick_slice_backfill_skus(state, queue, dx_hi - dx_cur, dx_hi, target_lz, allow_el)
                if open_sids:
                    _fill_slice_with_sku_subset(
                        state, open_sids, dx_cur, dx_hi, target_lz,
                        allow_elastic=allow_el, strict_tipping=True,
                        hard_deadline=hard_deadline, exec_budget=exec_budget,
                        max_commits=18 if len(queue) >= 12 else 10, z_min=0.0, allow_single_fallback=True,
                    )
            dx_cur += dense_w

        rem_tail = [
            s for s in queue
            if state.remaining.get(s, 0) > 0 and (allow_el or not state.sku_map[s].quantity.is_elastic)
        ]
        if rem_tail and max_x < full_lx - 0.08:
            door_rem = [s for s in rem_tail if is_door_sku(state.sku_map[s])]
            other_rem = [s for s in rem_tail if not is_door_sku(state.sku_map[s])]
            tail_sids = (door_rem + other_rem[:24])[:32]
            _fill_slice_with_sku_subset(
                state, tail_sids, max(0.0, max_x - 0.35), full_lx, target_lz,
                allow_elastic=allow_el, strict_tipping=True,
                hard_deadline=hard_deadline, exec_budget=exec_budget, max_commits=18,
            )


def _build_single_wall_plan(
    container: ContainerSpec, sku_map: Dict[str, CargoSKU], init_rem: Dict[str, int],
    order: Sequence[str], sku_tiers: Dict[str, int], target_lz: float, *,
    door_open_stability: bool, door_seal_confine: bool,
    hard_deadline: Optional[float], exec_budget: Optional[ExecutionBudget],
) -> "PlacementState":
    """沿 +X 逐堵构建齐面横墙：主力成墙 → 齐面伴侣补宽 → 本墙封顶 → 局部上层收口。"""
    from backend.solver_v2.engine.construct import PlacementState

    st = PlacementState(
        container, sku_map, init_rem,
        door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
    )
    cur_x, prev_wall_x, queue, full_lx = 0.0, 0.0, list(order), float(container.Lx)
    elastic_unlocked = not st.has_rigid_remaining()

    for _wall_idx in range(64):
        if (exec_budget is not None and exec_budget.exhausted) or (
            hard_deadline is not None and time.perf_counter() >= hard_deadline
        ):
            break
        allow_el = elastic_unlocked or (not st.has_rigid_remaining())
        if full_lx - cur_x < 0.06:
            break

        lead_sid, wall_dx, sku_x_lim = None, None, full_lx
        for sid in queue:
            q = st.remaining.get(sid, 0)
            if q <= 0:
                continue
            s = sku_map[sid]
            if st.has_door_skus and is_confined_door_sku(s, door_seal_confine) and cur_x < st.door_band_start - 0.15:
                continue
            if (not allow_el) and s.quantity.is_elastic:
                continue
            if st.weight + s.weight_kg > container.max_payload_kg + 1e-5:
                continue
            lim = full_lx if (not st.has_door_skus or is_door_sku(s)) else st.door_start
            rem_x = max(0.0, lim - cur_x)
            if rem_x < 0.06:
                continue
            avail = q if s.weight_kg <= 1e-6 else min(q, int((max(0.0, container.max_payload_kg - st.weight) + 1e-6) // s.weight_kg))
            wdx = pick_wall_depth(s, avail, container, rem_x, target_lz, cur_x, door_open_stability, prefer_clean_y=len(queue) >= 12)
            if wdx is not None and wdx >= 0.05:
                lead_sid, wall_dx, sku_x_lim = sid, wdx, lim
                break

        if lead_sid is None or wall_dx is None:
            if st.has_door_skus and door_seal_confine and cur_x < st.door_band_start - 1e-3:
                has_rem_door = any(
                    st.remaining.get(s, 0) > 0
                    and is_confined_door_sku(sku_map[s], door_seal_confine)
                    and (allow_el or not sku_map[s].quantity.is_elastic)
                    for s in queue
                )
                if has_rem_door:
                    cur_x = max(cur_x + 0.05, st.door_band_start)
                    continue
            if not allow_el and st.has_elastic_remaining():
                elastic_unlocked = True
                continue
            break

        x_lo, x_hi = cur_x, min(sku_x_lim, cur_x + wall_dx)
        before_n, lead_before = len(st.placements), st.remaining[lead_sid]
        # 允许新墙主力与补宽件顺延贴合上一墙后方宽敞底面凹槽（最多回退 0.45m 且不跨门封带），
        # 既消除异深伴侣后方浅口袋封死，又不增加额外步数消耗或打散同类 X 跨度
        pocket_back_x = max(prev_wall_x, x_lo - 0.45)
        if st.has_door_skus and door_seal_confine and is_confined_door_sku(sku_map[lead_sid], door_seal_confine):
            pocket_back_x = max(pocket_back_x, st.door_band_start)

        allow_s = len(queue) >= 12
        _fill_slice_with_sku_subset(
            st, (lead_sid,), x_lo, x_hi, target_lz,
            allow_elastic=allow_el, strict_tipping=True,
            hard_deadline=hard_deadline, exec_budget=exec_budget, max_commits=24,
            allow_single_fallback=allow_s,
        )
        lead_max_x = max((p.max_x for p in st.placements[before_n:]), default=x_hi)
        comp_x_hi = min(x_hi, max(x_lo + 0.06, lead_max_x + 0.005))
        width_cands, cap_cands = pick_local_companions(st, queue, sku_tiers, lead_sid, comp_x_hi - x_lo, comp_x_hi, allow_el)
        if width_cands:
            _fill_slice_with_sku_subset(
                st, width_cands, x_lo, comp_x_hi, target_lz,
                allow_elastic=allow_el, strict_tipping=True,
                hard_deadline=hard_deadline, exec_budget=exec_budget, max_commits=14,
                allow_single_fallback=allow_s, pocket_back_x=pocket_back_x,
            )
        if cap_cands:
            _fill_slice_with_sku_subset(
                st, cap_cands, x_lo, comp_x_hi, target_lz,
                allow_elastic=allow_el, strict_tipping=True,
                hard_deadline=hard_deadline, exec_budget=exec_budget, max_commits=10, z_min=0.15,
                allow_single_fallback=allow_s,
            )
        backfill_thresh = 0.84 if len(queue) >= 12 else 0.65
        if _slice_fill_ratio(st, x_lo, comp_x_hi, target_lz) < backfill_thresh:
            backfill = pick_slice_backfill_skus(st, queue, comp_x_hi - x_lo, comp_x_hi, target_lz, allow_el)
            if backfill:
                _fill_slice_with_sku_subset(
                    st, backfill, x_lo, comp_x_hi, target_lz,
                    allow_elastic=allow_el, strict_tipping=True,
                    hard_deadline=hard_deadline, exec_budget=exec_budget,
                    max_commits=22 if len(queue) >= 12 else 12, z_min=0.0, allow_single_fallback=True,
                    pocket_back_x=pocket_back_x,
                )

        if st.remaining.get(lead_sid, 0) == lead_before:
            queue = [s for s in queue if s != lead_sid] + [lead_sid]

        if len(st.placements) == before_n:
            all_allowed = [
                s for s in queue
                if st.remaining.get(s, 0) > 0 and (allow_el or not sku_map[s].quantity.is_elastic)
                and not (st.has_door_skus and is_confined_door_sku(sku_map[s], door_seal_confine))
            ]
            _fill_slice_with_sku_subset(
                st, all_allowed, x_lo, full_lx, target_lz,
                allow_elastic=allow_el, strict_tipping=True,
                hard_deadline=hard_deadline, exec_budget=exec_budget, max_commits=10,
            )
            if len(st.placements) == before_n:
                if not allow_el and st.has_elastic_remaining():
                    elastic_unlocked = True
                    continue
                break

        prev_wall_x = x_lo
        cur_x = max(cur_x + 0.05, max(p.max_x for p in st.placements[before_n:]))

    _sweep_upper_and_tail_pockets(
        st, queue, sku_tiers, target_lz, hard_deadline=hard_deadline, exec_budget=exec_budget,
    )
    return st


def build_wall_section_candidates(
    container: ContainerSpec, sku_map: Dict[str, CargoSKU], init_rem: Dict[str, int], *,
    door_open_stability: bool = False, door_seal_confine: bool = False,
    hard_deadline: Optional[float] = None, exec_budget: Optional[ExecutionBudget] = None,
) -> List["PlacementState"]:
    """生成 2 组工业按类逐堵横墙候选（满高横墙 + 不满柜低重心平铺 / 深度族横墙）。"""
    eff_lz = max(0.0, float(container.Lz) - float(container.top_forklift_clearance_m))
    plan = plan_wall_sequence(container, sku_map, init_rem, eff_lz=eff_lz, door_seal_confine=door_seal_confine)
    configs: List[Tuple[Sequence[str], float]] = []
    if plan.is_partial_load and len(plan.target_heights) >= 2:
        configs.append((plan.primary_order, plan.target_heights[1][1]))
        configs.append((plan.primary_order, plan.target_heights[0][1]))
    else:
        configs.append((plan.primary_order, eff_lz))
        if plan.secondary_order != plan.primary_order:
            configs.append((plan.secondary_order, eff_lz))

    results: List["PlacementState"] = []
    for order, t_lz in configs:
        if (exec_budget is not None and exec_budget.exhausted) or (
            hard_deadline is not None and time.perf_counter() >= hard_deadline
        ):
            break
        st = _build_single_wall_plan(
            container, sku_map, init_rem, order, plan.sku_tiers, t_lz,
            door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
            hard_deadline=hard_deadline, exec_budget=exec_budget,
        )
        if st.placements:
            results.append(st)
    return results
