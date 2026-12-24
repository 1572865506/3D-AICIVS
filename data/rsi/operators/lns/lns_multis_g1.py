"""多站点 LIFO 场景进化 LNS 算子：按站边界重排 + Y 轴满宽配对消窄缝 + 双原点扫填。"""
from typing import Dict, List, Optional

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.construct import greedy_rollout
from backend.solver_v2.engine.lns import gap_fill_state, rebuild_state_from_placements
from backend.solver_v2.engine.objective import ObjectiveWeights, score_state


def _multistop_yfit_blocks(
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
    if len(cands) <= 1:
        return cands[: int(max_blocks)]

    max_stop = max((b.stop_key for b in cands if b.has_rigid), default=0)
    lz = max(float(container.Lz), 1e-6)
    ems_dy = max(float(ems.dy), 1e-6)

    def _key(pair):
        idx, b = pair
        same_stop = 1 if (b.has_rigid and b.stop_key == max_stop) else 0
        y_frac = b.dy / ems_dy
        y_clean = 1 if (y_frac >= 0.88 or (ems_dy - b.dy) <= 0.14) else 0
        floor_pillar = 1 if (ems.z0 <= 1e-3 and (b.is_floor_only or b.dz >= 0.58 * lz)) else 0
        return (
            1 if b.has_rigid else 0,
            same_stop,
            y_clean,
            floor_pillar,
            round(y_frac * b.fill_ratio, 3),
            round(b.volume * b.fill_ratio, 4),
            -idx,
        )

    return [b for _, b in sorted(enumerate(cands), key=_key, reverse=True)][: int(max_blocks)]


def _dual_origin_sweep(state, max_passes: int = 32) -> None:
    for _ in range(max_passes):
        allow_el = not state.has_rigid_remaining()
        md = state.min_rem_dim(rigid_only=not allow_el)
        if md <= 0.0 and not allow_el and state.has_elastic_remaining():
            allow_el = True
            md = state.min_rem_dim(rigid_only=False)
        if md <= 0.0:
            break
        placed = False
        for strat in ("dbl", "xzy"):
            for ems in state.ems.candidates(k=len(state.ems), min_dim=md, strategy=strat):
                for single in (False, True):
                    blks = gen_blocks(
                        state.remaining, ems, state.container, state.placements,
                        sku_map=state.sku_map, max_blocks=12, used_weight=state.weight,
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

    def _accept(cand) -> None:
        nonlocal best_sc, best_out
        new_rigid = sum(1 for p in cand.placements if not sku_map[p.sku_id].quantity.is_elastic)
        if new_rigid < orig_rigid:
            return
        sc = score_state(container, cand.placements, cand.remaining, sku_map, cand.ems, weights)
        if sc > best_sc + 1e-5:
            best_sc = sc
            best_out = list(cand.placements)

    # 策略 1：双向双原点残余窄缝扫填（立刻消化沿 X 方向的窄地板/顶缝）
    c_sweep = st0.clone()
    _dual_origin_sweep(c_sweep, max_passes=36)
    _accept(c_sweep)

    # 策略 2：识别站点 X 边界与全重排切点，应用 Y 轴满宽消窄缝算子
    cut_xs = [0.0, max_x * 0.42]
    stop_min_x: Dict[int, float] = {}
    for p in best_placements:
        sk = sku_map[p.sku_id].unload_stop
        if sk is not None:
            si = int(sk)
            if si not in stop_min_x or p.min_x < stop_min_x[si]:
                stop_min_x[si] = p.min_x
    for sx in sorted(stop_min_x.values()):
        if 0.25 < sx < max_x - 0.25:
            cut_xs.append(max(0.0, sx - 0.05))
            break

    for cut_x in cut_xs[:3]:
        kept = [] if cut_x <= 1e-3 else [p for p in best_placements if p.max_x <= cut_x + 1e-3]
        for strat, rmode in (("xzy", "wall"), ("dbl", "volume")):
            cand = rebuild_state_from_placements(container, sku_map, init_rem, kept)
            greedy_rollout(
                cand, ems_strategy=strat, rank_mode=rmode, strict_tipping=True,
                max_steps=260, max_ems_try=12, max_blocks=16, enable_composite=True,
                block_generator_fn=_multistop_yfit_blocks,
            )
            gap_fill_state(cand, strict_tipping=True, max_steps=140, block_generator_fn=_multistop_yfit_blocks)
            _dual_origin_sweep(cand, max_passes=24)
            _accept(cand)

    return best_out
