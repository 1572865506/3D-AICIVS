"""单调组合精修进化 LNS 算子：高立柱护底重排 + 低顶帽垫高重盖 + 双原点跨策略尾段扫缝。"""
from typing import Dict, List, Optional

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.construct import greedy_rollout
from backend.solver_v2.engine.lns import gap_fill_state, rebuild_state_from_placements
from backend.solver_v2.engine.objective import ObjectiveWeights, score_state
from backend.solver_v2.engine.router import is_top_cap_sku


def _tall_floor_blocks(
    items_remaining, ems, container, placed_items, *,
    sku_map=None, max_blocks=16, used_weight=0.0, rank_mode="wall",
    enable_composite=True, allow_elastic=False, placed_counts=None,
    diverse=False, single_box_only=False, strict_tipping=True,
):
    cands = gen_blocks(
        items_remaining, ems, container, placed_items,
        sku_map=sku_map, max_blocks=max(int(max_blocks) * 2, 24),
        used_weight=used_weight, rank_mode=rank_mode,
        enable_composite=enable_composite, allow_elastic=allow_elastic,
        placed_counts=placed_counts, diverse=True,
        single_box_only=single_box_only, strict_tipping=strict_tipping,
    )
    if len(cands) <= 1 or ems.z0 > 1e-3:
        return cands[: int(max_blocks)]
    lz = max(float(container.Lz), 1e-6)
    max_stop = max((b.stop_key for b in cands if b.has_rigid), default=0)

    def _key(pair):
        idx, blk = pair
        same_stop = 1 if (blk.has_rigid and blk.stop_key == max_stop) else 0
        tall_or_floor = 1 if (
            same_stop and (blk.is_floor_only or (not blk.is_top_cap and blk.dz >= 0.62 * lz and len(blk.items) <= 4))
        ) else 0
        return (1 if blk.has_rigid else 0, same_stop, tall_or_floor, -idx)

    return [b for _, b in sorted(enumerate(cands), key=_key, reverse=True)][: int(max_blocks)]


def _dual_origin_sweep(state, max_passes: int = 24) -> None:
    for _ in range(max_passes):
        allow_el = not state.has_rigid_remaining()
        md = state.min_rem_dim(rigid_only=not allow_el)
        if md <= 0.0 and not allow_el and state.has_elastic_remaining():
            allow_el = True
            md = state.min_rem_dim(rigid_only=False)
        if md <= 0.0:
            break
        placed = False
        for ems in state.ems.candidates(k=len(state.ems), min_dim=md, strategy="dbl"):
            for single in (False, True):
                blks = gen_blocks(
                    state.remaining, ems, state.container, state.placements,
                    sku_map=state.sku_map, max_blocks=10, used_weight=state.weight,
                    rank_mode="volume", enable_composite=False, allow_elastic=allow_el,
                    placed_counts=state.placed_counts, single_box_only=single, strict_tipping=True,
                )
                for b in blks:
                    if state.try_commit_block(ems, b, strict_tipping=True, exact_origin=True) or state.try_commit_block(ems, b, strict_tipping=True, exact_origin=False):
                        placed = True
                        break
                if placed:
                    break
            if placed:
                break
        if not placed:
            break


def evolved_lns_step(
    best_placements: List[Placement],
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    init_rem: Dict[str, int],
    rng,
    weights: ObjectiveWeights,
) -> Optional[List[Placement]]:
    if not best_placements:
        return None
    st0 = rebuild_state_from_placements(container, sku_map, init_rem, best_placements)
    if sum(st0.remaining.values()) <= 0:
        return None
    orig_rigid = sum(1 for p in best_placements if not sku_map[p.sku_id].quantity.is_elastic)
    best_sc = score_state(container, st0.placements, st0.remaining, sku_map, st0.ems, weights)
    best_out: Optional[List[Placement]] = None
    max_x = max(p.max_x for p in best_placements)
    eff_lz = max(0.0, container.Lz - float(container.top_forklift_clearance_m))

    def _accept_if_better(cand) -> None:
        nonlocal best_sc, best_out
        new_rigid = sum(1 for p in cand.placements if not sku_map[p.sku_id].quantity.is_elastic)
        if new_rigid < orig_rigid:
            return
        sc = score_state(container, cand.placements, cand.remaining, sku_map, cand.ems, weights)
        if sc > best_sc + 1e-5:
            best_sc = sc
            best_out = list(cand.placements)

    # 策略 1：多站/高立柱地板优先重排（从 0 与中段两个切点尝试）
    for frac in (0.0, 0.45):
        kept = [] if frac == 0.0 else [p for p in best_placements if p.max_x <= max_x * frac + 1e-3]
        cand = rebuild_state_from_placements(container, sku_map, init_rem, kept)
        greedy_rollout(
            cand, ems_strategy="xzy", rank_mode="wall", strict_tipping=True,
            max_steps=190, max_ems_try=10, max_blocks=14, enable_composite=True,
            block_generator_fn=_tall_floor_blocks,
        )
        gap_fill_state(cand, strict_tipping=True, max_steps=110)
        _accept_if_better(cand)

    # 策略 2：低矮顶帽揭顶垫高重盖（保留高处贴顶件）
    cap_keep = [p for p in best_placements if not (is_top_cap_sku(sku_map[p.sku_id]) and (eff_lz - p.max_z) >= 0.35)]
    if len(cap_keep) < len(best_placements):
        cand2 = rebuild_state_from_placements(container, sku_map, init_rem, cap_keep)
        cap_hs = [sku_map[sid].box.z for sid, q in cand2.remaining.items() if q > 0 and not sku_map[sid].quantity.is_elastic and is_top_cap_sku(sku_map[sid])]
        res_h = max(cap_hs) if cap_hs else 0.0
        non_cap = {sid: (q if not is_top_cap_sku(sku_map[sid]) and sku_map[sid].stacking_policy.allow_stacking_on_top and sku_map[sid].target_zone is None else 0) for sid, q in cand2.remaining.items()}
        if sum(non_cap.values()) > 0:
            for _ in range(45):
                placed = False
                for ems in cand2.ems.candidates(k=len(cand2.ems), min_dim=0.1, strategy="xzy"):
                    if res_h > 0 and ems.z0 > eff_lz - res_h - 0.05:
                        continue
                    for b in gen_blocks(non_cap, ems, container, cand2.placements, sku_map=sku_map, max_blocks=10, used_weight=cand2.weight, rank_mode="wall", enable_composite=False, allow_elastic=True, placed_counts=cand2.placed_counts, strict_tipping=True):
                        if res_h > 0 and ems.z0 + b.dz > eff_lz - res_h + 1e-3:
                            continue
                        if cand2.try_commit_block(ems, b, strict_tipping=True, exact_origin=True):
                            for sid, cnt in b.sku_counts:
                                non_cap[sid] -= cnt
                            placed = True
                            break
                    if placed:
                        break
                if not placed:
                    break
        greedy_rollout(cand2, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps=160, max_ems_try=8, max_blocks=14, enable_composite=True)
        gap_fill_state(cand2, strict_tipping=True, max_steps=110)
        _accept_if_better(cand2)

    # 策略 3：双原点单箱全空腔扫缝 + 尾段互补重排
    sweep_cur = st0.clone()
    _dual_origin_sweep(sweep_cur, max_passes=24)
    _accept_if_better(sweep_cur)
    if max_x > 0.5:
        for frac, strat in ((0.55, "dbl"), (0.72, "xzy")):
            kept3 = [p for p in best_placements if p.max_x <= max_x * frac + 1e-3]
            if len(kept3) < len(best_placements):
                cand3 = rebuild_state_from_placements(container, sku_map, init_rem, kept3)
                greedy_rollout(cand3, ems_strategy=strat, rank_mode="volume", strict_tipping=True, max_steps=170, max_ems_try=10, max_blocks=14, enable_composite=True)
                gap_fill_state(cand3, strict_tipping=True, max_steps=110)
                _dual_origin_sweep(cand3, max_passes=16)
                _accept_if_better(cand3)
    return best_out
