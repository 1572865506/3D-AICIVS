"""GP 进化生成的候选 LNS 算子（由 rsi/gp_blocks.py 自动生成，勿手改）。"""
from backend.solver_v2.engine.construct import greedy_rollout
from backend.solver_v2.engine.lns import gap_fill_state, rebuild_state_from_placements


def evolved_lns_step(placements, container, sku_map, init_rem, rng, weights):
    state = rebuild_state_from_placements(container, sku_map, init_rem, placements)
    _snap = list(state.placements)
    greedy_rollout(state, ems_strategy="xzy", rank_mode="volume", strict_tipping=True, max_steps=139)
    _alt = rebuild_state_from_placements(container, sku_map, init_rem, _snap)
    greedy_rollout(_alt, ems_strategy="dbl", rank_mode="wall", strict_tipping=True, max_steps=139)
    if sum(p.volume for p in _alt.placements) > sum(p.volume for p in state.placements):
        state = _alt
    _cut = float(container.Lz) * 0.6070
    state = rebuild_state_from_placements(container, sku_map, init_rem, [p for p in state.placements if p.min_z < _cut - 1e-9])
    greedy_rollout(state, ems_strategy="xzy", rank_mode="volume", strict_tipping=True, max_steps=72)
    state = rebuild_state_from_placements(container, sku_map, init_rem, [p for p in state.placements if not sku_map[p.sku_id].quantity.is_elastic])
    greedy_rollout(state, ems_strategy="dbl", rank_mode="volume", strict_tipping=True, max_steps=146)
    return list(state.placements)
