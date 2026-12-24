"""弹性腾挪刚性回填+多切点 Z/X 重排进化 LNS 算子。"""
from typing import Dict, List, Optional

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, Placement
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.construct import greedy_rollout
from backend.solver_v2.engine.lns import gap_fill_state, rebuild_state_from_placements
from backend.solver_v2.engine.objective import ObjectiveWeights, score_state


def _dual_sweep(state, max_passes: int = 44) -> None:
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
                        sku_map=state.sku_map, max_blocks=16, used_weight=state.weight,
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
    orig_vol = sum(p.volume for p in best_placements)
    best_sc = score_state(container, st0.placements, st0.remaining, sku_map, st0.ems, weights)
    best_out: Optional[List[Placement]] = None
    max_x = max(p.max_x for p in best_placements)
    eff_lz = max(0.0, float(container.Lz) - float(container.top_forklift_clearance_m))

    def _accept(cand) -> None:
        nonlocal best_sc, best_out, orig_vol
        new_rigid = sum(1 for p in cand.placements if not sku_map[p.sku_id].quantity.is_elastic)
        new_vol = sum(p.volume for p in cand.placements)
        if new_rigid < orig_rigid or new_vol < orig_vol - 1e-6:
            return
        sc = score_state(container, cand.placements, cand.remaining, sku_map, cand.ems, weights)
        if new_vol > orig_vol + 1e-5 or sc > best_sc + 1e-5:
            orig_vol = new_vol
            best_sc = sc
            best_out = list(cand.placements)

    # 1. 弹性件腾挪 + 刚性补位 + 双原点扫缝
    rigid_only = [p for p in best_placements if not sku_map[p.sku_id].quantity.is_elastic]
    if 0 < len(rigid_only) < len(best_placements):
        cand_ev = rebuild_state_from_placements(container, sku_map, init_rem, rigid_only)
        greedy_rollout(
            cand_ev, ems_strategy="dbl", rank_mode="volume", strict_tipping=True,
            max_steps=260, max_ems_try=12, max_blocks=16, enable_composite=True,
        )
        _dual_sweep(cand_ev, max_passes=44)
        _accept(cand_ev)

    # 2. 低/高 Z 层切分重收顶（覆盖内置 0.45/0.60 之外的新高度层）
    for zf in (0.30, 0.72):
        kept_z = [p for p in best_placements if p.max_z <= eff_lz * zf + 1e-3]
        if len(kept_z) < len(best_placements):
            cand_z = rebuild_state_from_placements(container, sku_map, init_rem, kept_z)
            greedy_rollout(
                cand_z, ems_strategy="dbl", rank_mode="volume", strict_tipping=True,
                max_steps=240, max_ems_try=12, max_blocks=16, enable_composite=True,
            )
            _dual_sweep(cand_z, max_passes=36)
            _accept(cand_z)

    # 3. 高区 X 切分细修
    for xf in (0.72, 0.25):
        kept_x = [p for p in best_placements if p.max_x <= max_x * xf + 1e-3]
        cand_x = rebuild_state_from_placements(container, sku_map, init_rem, kept_x)
        greedy_rollout(
            cand_x, ems_strategy="dbl", rank_mode="wall", strict_tipping=True,
            max_steps=240, max_ems_try=12, max_blocks=16, enable_composite=True,
        )
        gap_fill_state(cand_x, strict_tipping=True, max_steps=140)
        _dual_sweep(cand_x, max_passes=28)
        _accept(cand_x)

    return best_out
