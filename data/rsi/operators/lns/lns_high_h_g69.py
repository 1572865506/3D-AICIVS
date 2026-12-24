"""GP 进化生成的候选 LNS 算子（由 rsi/gp_blocks.py 自动生成，勿手改）。"""
from backend.solver_v2.engine.construct import greedy_rollout
from backend.solver_v2.engine.lns import gap_fill_state, rebuild_state_from_placements


def evolved_lns_step(placements, container, sku_map, init_rem, rng, weights):
    state = rebuild_state_from_placements(container, sku_map, init_rem, placements)
    state = rebuild_state_from_placements(container, sku_map, init_rem, [p for p in state.placements if not sku_map[p.sku_id].quantity.is_elastic])
    greedy_rollout(state, ems_strategy="dbl", rank_mode="volume", strict_tipping=True, max_steps=123)
    _cut = float(container.Lx) * 0.5800
    state = rebuild_state_from_placements(container, sku_map, init_rem, [p for p in state.placements if p.min_x < _cut - 1e-9])
    greedy_rollout(state, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps=70)
    state = rebuild_state_from_placements(container, sku_map, init_rem, [p for p in state.placements if not sku_map[p.sku_id].quantity.is_elastic])
    greedy_rollout(state, ems_strategy="dbl", rank_mode="volume", strict_tipping=True, max_steps=95)
    return list(state.placements)
