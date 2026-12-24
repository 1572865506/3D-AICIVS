"""
通用 3D 装柜大邻域搜索（LNS）与残余空间精填引擎（R2/R3/R4 增强版）。

用途：
- 对构造阶段产出的合法方案执行确定性大邻域搜索优化（禁止停滞早停，充分用足轮次）：
  1. 残余空间精填（gap_fill_state）：利用同一套硬约束门禁在顶空与窄缝 EMS 中补填单箱/小块，
     严格遵守先刚性后弹性、0 倒压、0 违规；
  2. X 轴低填充墙段拆除重排（Destroy-Repair X-Slice）；
  3. 最大空腔邻域局部重排（Cavity Destroy-Repair）；
  4. 底层顶帽（Top-Cap）释放重排；
  5. 高 z 顶层拆除重排（High-Z Repack）：保留稳固底座，重新用复合块与顶帽策略收顶；
- 仅接受通过 validate_plan_hard_constraints 且综合评分严格提升的新解，同 seed 100% 确定。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], initial_placements, seed, max_iters, weights 等
- 输出：优化后的 List[Placement]（保证 0 硬约束违规且不劣于初始方案）

被谁调用：
- backend/solver_v2/engine/construct.py、tests/test_p2_lns_router.py
"""
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.blocks import BlockItemSpec, CandidateBlock, gen_blocks
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import PlacementState, greedy_rollout
from backend.solver_v2.engine.ems import EMS
from backend.solver_v2.engine.objective import ObjectiveWeights, score_state
from backend.solver_v2.engine.router import is_top_cap_sku
from backend.solver_v2.engine.step_budget import ExecutionBudget

_NEAR_PERFECT_FILL = 0.992


def rebuild_state_from_placements(
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    init_rem: Dict[str, int],
    keep_placements: Sequence[Placement],
    *,
    door_open_stability: bool = False,
    door_seal_confine: bool = False,
) -> PlacementState:
    """从保留的已放置列表重建一致的 PlacementState（含分桶、承重与 EMS）。"""
    state = PlacementState(
        container, sku_map, init_rem,
        door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
    )
    ordered = sorted(
        keep_placements,
        key=lambda p: (round(p.min_z, 4), round(p.min_x, 4), round(p.min_y, 4), p.placement_id),
    )
    for p in ordered:
        sku = sku_map.get(p.sku_id)
        if sku is None or state.remaining.get(p.sku_id, 0) <= 0:
            continue
        ori = p.orientation
        item = BlockItemSpec(p.sku_id, ori, 0.0, 0.0, 0.0, p.context)
        blk = CandidateBlock(
            dx=ori.dx, dy=ori.dy, dz=ori.dz,
            items=(item,), sku_counts=((p.sku_id, 1),),
            volume=ori.dx * ori.dy * ori.dz, fill_ratio=1.0,
            has_rigid=not sku.quantity.is_elastic, total_weight=sku.weight_kg,
            is_composite=False, tipping_safe=(2.0 * ori.dx >= 1.5 * ori.dz - 1e-5),
            is_top_cap=is_top_cap_sku(sku),
            stop_key=int(sku.unload_stop) if sku.unload_stop is not None else 0,
        )
        ems = EMS(p.min_x, p.min_y, p.min_z, p.max_x, p.max_y, p.max_z)
        state.try_commit_block(ems, blk, strict_tipping=False, exact_origin=True)
    return state


def _support_surface_anchors(state: PlacementState, min_dim: float, max_anchors: int = 48) -> List[EMS]:
    """针对高处悬空角落 EMS，提取落在该平面 z0 上的实体箱顶真实支撑子 EMS（消除蜂窝死锁）。"""
    anchors: List[EMS] = []
    seen = set()
    md = max(min_dim, 0.05) - 1e-4
    top_ems = [s for s in state.ems.spaces if s.z0 > 1e-3 and s.min_dim >= md]
    top_ems.sort(key=lambda sp: (round(sp.z0, 3), round(sp.x0, 3), -sp.volume))
    for sp in top_ems[:36]:
        xs, ys = set(), set()
        for idx in state._query(sp.x0, sp.x1):
            m = state.metas[idx]
            if abs(m.z1 - sp.z0) <= 1e-3 and m.allow_top:
                if min(sp.x1, m.x1) - max(sp.x0, m.x0) >= md and min(sp.y1, m.y1) - max(sp.y0, m.y0) >= md:
                    xs.add(round(max(sp.x0, m.x0), 4))
                    ys.add(round(max(sp.y0, m.y0), 4))
        for ax in sorted(xs)[:5]:
            for ay in sorted(ys)[:5]:
                if sp.x1 - ax >= md and sp.y1 - ay >= md:
                    sub = EMS(ax, ay, sp.z0, sp.x1, sp.y1, sp.z1)
                    if sub not in seen:
                        seen.add(sub); anchors.append(sub)
                        if len(anchors) >= max_anchors:
                            return anchors
    return anchors


def gap_fill_state(
    state: PlacementState,
    *,
    strict_tipping: bool = True,
    max_steps: int = 240,
    hard_deadline: Optional[float] = None,
    block_generator_fn: Optional[Callable[..., Any]] = None,
    exec_budget: Optional[ExecutionBudget] = None,
) -> int:
    """顶空/窄缝残余空间精填：先刚性后弹性，0 倒挂 0 违规，返回新补填箱体数。"""
    gen_fn = block_generator_fn or gen_blocks
    before = len(state.placements)
    dead_ems: set = set()
    elastic_unlocked = not state.has_rigid_remaining()

    for _ in range(max_steps):
        if exec_budget is not None and exec_budget.exhausted:
            break
        if hard_deadline is not None and time.perf_counter() >= hard_deadline:
            break
        allow_el = elastic_unlocked or (not state.has_rigid_remaining())
        md = state.min_rem_dim(rigid_only=not allow_el)
        if md <= 0.0:
            if not allow_el and state.has_elastic_remaining():
                elastic_unlocked = True; dead_ems.clear(); continue
            break

        cands = state.ems.candidates(k=len(state.ems), min_dim=md, strategy="dbl")
        placed = False
        for ems in cands:
            if ems in dead_ems:
                continue
            if exec_budget is not None and exec_budget.exhausted:
                break
            blocks = gen_fn(
                state.remaining, ems, state.container, state.placements,
                sku_map=state.sku_map, max_blocks=8, used_weight=state.weight,
                rank_mode="volume", enable_composite=False,
                allow_elastic=allow_el, placed_counts=state.placed_counts,
                strict_tipping=strict_tipping,
                door_open_stability=state.door_open_stability,
            )
            for blk in blocks:
                if exec_budget is not None and not exec_budget.consume(1):
                    return len(state.placements) - before
                if state.try_commit_block(ems, blk, strict_tipping=strict_tipping, try_alt_y=True):
                    placed = True; break
            if placed:
                break
            singles = gen_fn(
                state.remaining, ems, state.container, state.placements,
                sku_map=state.sku_map, max_blocks=12, used_weight=state.weight,
                rank_mode="volume", enable_composite=False,
                allow_elastic=allow_el, placed_counts=state.placed_counts,
                single_box_only=True, strict_tipping=strict_tipping,
                door_open_stability=state.door_open_stability,
            )
            for blk in singles:
                if exec_budget is not None and not exec_budget.consume(1):
                    return len(state.placements) - before
                if state.try_commit_block(ems, blk, strict_tipping=strict_tipping, try_alt_y=True):
                    placed = True; break
            if placed:
                break
            dead_ems.add(ems)

        if not placed:
            # 悬空角落全拒时，切入实底箱顶支撑锚点补填（消除多 SKU 混高蜂窝空腔）
            for sub in _support_surface_anchors(state, md):
                if exec_budget is not None and exec_budget.exhausted:
                    break
                if hard_deadline is not None and time.perf_counter() >= hard_deadline:
                    break
                for single_only, mb in ((False, 6), (True, 10)):
                    s_blks = gen_fn(
                        state.remaining, sub, state.container, state.placements,
                        sku_map=state.sku_map, max_blocks=mb, used_weight=state.weight,
                        rank_mode="wall", enable_composite=False,
                        allow_elastic=allow_el, placed_counts=state.placed_counts,
                        single_box_only=single_only, strict_tipping=strict_tipping,
                        door_open_stability=state.door_open_stability,
                    )
                    for blk in s_blks:
                        if exec_budget is not None and not exec_budget.consume(1):
                            return len(state.placements) - before
                        if state.try_commit_block(sub, blk, strict_tipping=strict_tipping, exact_origin=True):
                            placed = True; dead_ems.clear(); break
                    if placed:
                        break
                if placed:
                    break
        if not placed:
            if not allow_el and state.has_elastic_remaining():
                elastic_unlocked = True; dead_ems.clear(); continue
            break

    return len(state.placements) - before


def _select_low_fill_slice_x(container: ContainerSpec, placements: Sequence[Placement], n_slices: int = 5) -> List[float]:
    """按 X 轴将已装区域切片，返回按填充率由低到高排序的切点列表。"""
    if not placements:
        return []
    max_x = max(p.max_x for p in placements)
    if max_x <= 0.3:
        return [0.0]
    width = max_x / n_slices
    slice_vol = max(width * container.Ly * container.Lz, 1e-9)
    scored: List[Tuple[float, float]] = []
    for k in range(n_slices):
        sx0, sx1 = k * width, (k + 1) * width
        occ = 0.0
        for p in placements:
            ov = min(p.max_x, sx1) - max(p.min_x, sx0)
            if ov > 1e-4:
                occ += ov * (p.max_y - p.min_y) * (p.max_z - p.min_z)
        scored.append((occ / slice_vol, sx0))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [sx0 for _, sx0 in scored]


def _select_cavity_cut_x(state: PlacementState) -> Optional[float]:
    """寻找当前最大残余空腔对应的 X 轴拆除切点。"""
    if not state.ems.spaces:
        return None
    largest = max(state.ems.spaces, key=lambda sp: sp.volume)
    return max(0.0, largest.x0 - 0.10)


def _select_target_shell_keep(
    state: PlacementState,
    target_box: Tuple[float, float, float, float, float, float],
    pad: float = 0.35,
) -> Optional[List[Placement]]:
    """指定 3D 目标空腔/集群的局部壳层拆除：移除邻域箱体及其上方级联支撑链，保留外围稳固结构。"""
    if not state.placements:
        return None
    sx0, sy0, sz0, sx1, sy1, sz1 = (
        target_box[0] - pad, target_box[1] - pad, target_box[2] - pad,
        target_box[3] + pad, target_box[4] + pad, target_box[5] + pad,
    )
    ordered = sorted(state.placements, key=lambda p: (round(p.min_z, 4), round(p.min_x, 4), p.placement_id))
    removed: List[Placement] = []
    kept: List[Placement] = []
    for p in ordered:
        in_shell = (
            p.min_x < sx1 and p.max_x > sx0
            and p.min_y < sy1 and p.max_y > sy0
            and p.min_z < sz1 and p.max_z > sz0
        )
        supported_by_removed = (
            p.min_z > 1e-3 and any(
                abs(p.min_z - r.max_z) <= 0.02
                and min(p.max_x, r.max_x) - max(p.min_x, r.min_x) > 1e-3
                and min(p.max_y, r.max_y) - max(p.min_y, r.min_y) > 1e-3
                for r in removed
            )
        )
        if in_shell or supported_by_removed:
            removed.append(p)
        else:
            kept.append(p)
    return kept if removed else None


def _select_cavity_shell_keep(state: PlacementState, pad: float = 0.35) -> Optional[List[Placement]]:
    """空腔局部壳层拆除兜底：无诊断目标时选取最大残余 EMS 壳层。"""
    if not state.ems.spaces or not state.placements:
        return None
    cav = max(state.ems.spaces, key=lambda sp: sp.volume)
    return _select_target_shell_keep(state, (cav.x0, cav.y0, cav.z0, cav.x1, cav.y1, cav.z1), pad=pad)


def _solvable_cavity_targets(
    container: ContainerSpec, state: PlacementState, sku_list: List[CargoSKU],
) -> Tuple[List[Tuple[float, float, float, float, float, float]], List[Tuple[float, float, float, float, float, float]]]:
    """提取第一性原理诊断下的直接可解腔与邻域可重排碎片集群边界（快速模式）。"""
    if not state.placements or len(sku_list) < 4:
        return [], []
    from backend.solver_v2.diagnostics.cavity_analyzer import analyze_cavities
    rep = analyze_cavities(container, state.placements, sku_list, state=state, max_cavities=12, fast=True)
    direct = [tuple(c["box"]) for c in rep["cavities"] if c.get("box") and c.get("solvability_status") == "SOLVABLE_DIRECT"]
    nbrs = [tuple(cl["box"]) for cl in rep["summary"].get("fragment_clusters", []) if cl.get("box")]
    return direct, nbrs


def _select_floor_topcap_cut_x(state: PlacementState) -> Optional[float]:
    """寻找最早铺底的禁顶叠/易碎件 X 起点，用于释放被锁死的立柱。"""
    xs = [
        p.min_x for p in state.placements
        if p.min_z <= 1e-3 and p.sku_id in state.sku_map and is_top_cap_sku(state.sku_map[p.sku_id])
    ]
    return min(xs) if xs else None


def improve_with_lns(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    initial_placements: Sequence[Placement],
    *,
    seed: int = 42,
    max_iters: int = 6,
    hard_deadline: Optional[float] = None,
    weights: ObjectiveWeights = ObjectiveWeights(),
    strict_tipping: bool = True,
    enable_gap_fill: bool = True,
    block_generator_fn: Optional[Callable[..., Any]] = None,
    state_scorer_fn: Optional[Callable[..., float]] = None,
    lns_extra_ops: Sequence[Callable[..., Optional[List[Placement]]]] = (),
    exec_budget: Optional[ExecutionBudget] = None,
    door_open_stability: bool = False,
    door_seal_confine: bool = False,
) -> List[Placement]:
    """通用确定性 LNS 优化主入口（4 类拆除重排算子 + 进化注入算子 + 残余精填）。"""
    gen_fn = block_generator_fn or gen_blocks
    score_fn = state_scorer_fn or score_state
    sku_list = list(cargo_skus)
    sku_map = {s.sku_id: s for s in sku_list}
    init_rem = {s.sku_id: int(s.quantity.required) for s in sku_list if s.quantity.required > 0}
    if not init_rem:
        return list(initial_placements)

    c_vol = max(float(container.volume), 1e-9)
    best_state = rebuild_state_from_placements(
        container, sku_map, init_rem, initial_placements,
        door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
    )
    best_score = score_fn(container, best_state.placements, best_state.remaining, sku_map, best_state.ems, weights)
    best_pls = list(initial_placements)

    cached_n_pls = -1
    cached_targets: Tuple[List[Tuple[float, float, float, float, float, float]], List[Tuple[float, float, float, float, float, float]]] = ([], [])

    if enable_gap_fill and sum(best_state.remaining.values()) > 0 and (exec_budget is None or not exec_budget.exhausted):
        cand = best_state.clone()
        added = gap_fill_state(cand, strict_tipping=strict_tipping, max_steps=240, hard_deadline=hard_deadline, block_generator_fn=gen_fn, exec_budget=exec_budget)
        if added > 0:
            sc = score_fn(container, cand.placements, cand.remaining, sku_map, cand.ems, weights)
            if sc > best_score + 1e-5 and validate_plan_hard_constraints(container, cand.placements, sku_list).is_valid:
                best_state, best_score, best_pls = cand, sc, list(cand.placements)

    if max_iters <= 0 or sum(best_state.remaining.values()) <= 0:
        return best_pls
    if (sum(p.volume for p in best_pls) / c_vol) >= _NEAR_PERFECT_FILL:
        return best_pls

    eff_iters = max(2, int(max_iters))
    rng = random.Random(int(seed) ^ 0x5A5A)
    repair_modes = (
        ("dbl", "wall", True),
        ("xzy", "volume", True),
        ("dbl", "volume", True),
        ("xzy", "wall", True),
        ("dbl", "volume", False),
    )

    for it in range(eff_iters):
        if exec_budget is not None and exec_budget.exhausted:
            break
        if hard_deadline is not None and time.perf_counter() >= hard_deadline:
            break
        if sum(best_state.remaining.values()) <= 0 or (sum(p.volume for p in best_pls) / c_vol) >= _NEAR_PERFECT_FILL:
            break

        op_kind = it % 4
        keep: Optional[List[Placement]] = None
        if op_kind == 3:
            # 高 z 顶层拆除重排：保留下半稳固底座，重新用复合块与顶帽收顶
            cut_z = float(container.Lz) * (0.45 if (it // 4) % 2 == 0 else 0.60)
            kept_low = [p for p in best_state.placements if p.max_z <= cut_z + 1e-3]
            if len(kept_low) < len(best_state.placements):
                keep = kept_low
        elif op_kind == 1 and (it // 4) % 2 == 0:
            if cached_n_pls != len(best_pls):
                cached_targets = _solvable_cavity_targets(container, best_state, sku_list)
                cached_n_pls = len(best_pls)
            sol_boxes = cached_targets[0] + cached_targets[1]
            if sol_boxes:
                tgt = sol_boxes[(it // 8) % len(sol_boxes)]
                keep = _select_target_shell_keep(best_state, tgt, pad=0.35)
            if keep is None:
                keep = _select_cavity_shell_keep(best_state)
        if keep is None:
            cut_x: Optional[float] = None
            if op_kind == 0:
                slices = _select_low_fill_slice_x(container, best_state.placements, n_slices=5)
                if slices:
                    cut_x = slices[min(len(slices) - 1, (it // 4) % len(slices))]
            elif op_kind == 1:
                cut_x = _select_cavity_cut_x(best_state)
            else:
                cut_x = _select_floor_topcap_cut_x(best_state)
                if cut_x is None:
                    slices = _select_low_fill_slice_x(container, best_state.placements, n_slices=4)
                    cut_x = slices[rng.randrange(len(slices))] if slices else 0.0
            if cut_x is None:
                continue
            keep = [p for p in best_state.placements if p.max_x <= cut_x + 1e-3]

        cand = rebuild_state_from_placements(
            container, sku_map, init_rem, keep,
            door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
        )
        ems_strat, rank_mode, use_comp = repair_modes[(it + rng.randrange(len(repair_modes))) % len(repair_modes)]
        repair_steps = max(200, min(480, sum(cand.remaining.values()) + 80)) if len(sku_list) >= 30 else 160
        greedy_rollout(
            cand, ems_strategy=ems_strat, rank_mode=rank_mode,
            strict_tipping=strict_tipping, max_steps=repair_steps, hard_deadline=hard_deadline,
            max_ems_try=9, max_blocks=14, enable_composite=use_comp,
            block_generator_fn=gen_fn, exec_budget=exec_budget,
        )
        if enable_gap_fill and sum(cand.remaining.values()) > 0 and (exec_budget is None or not exec_budget.exhausted):
            gap_fill_state(cand, strict_tipping=strict_tipping, max_steps=180, hard_deadline=hard_deadline, block_generator_fn=gen_fn, exec_budget=exec_budget)

        sc = score_fn(container, cand.placements, cand.remaining, sku_map, cand.ems, weights)
        if sc > best_score + 1e-5 and validate_plan_hard_constraints(container, cand.placements, sku_list).is_valid:
            best_state, best_score, best_pls = cand, sc, list(cand.placements)

    for extra_op in lns_extra_ops:
        if hard_deadline is not None and time.perf_counter() >= hard_deadline:
            break
        try:
            ext_pls = extra_op(list(best_pls), container, sku_map, init_rem, rng, weights)
        except Exception:
            ext_pls = None
        if not ext_pls:
            continue
        ext_st = rebuild_state_from_placements(
            container, sku_map, init_rem, ext_pls,
            door_open_stability=door_open_stability, door_seal_confine=door_seal_confine,
        )
        ext_sc = score_fn(container, ext_st.placements, ext_st.remaining, sku_map, ext_st.ems, weights)
        if ext_sc > best_score + 1e-5 and validate_plan_hard_constraints(container, ext_st.placements, sku_list).is_valid:
            best_state, best_score, best_pls = ext_st, ext_sc, list(ext_st.placements)

    return best_pls
