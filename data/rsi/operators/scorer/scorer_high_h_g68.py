"""GP 进化生成的候选状态评分算子（由 rsi/gp_blocks.py 自动生成，勿手改）。"""
from backend.solver_v2.engine.objective import score_state
from backend.solver_v2.engine.router import is_top_cap_sku


def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):
    base = score_state(container, placements, remaining_counts, sku_map, ems_set, weights)
    signal = ((sum(p.volume for p in placements) / max(container.volume, 1e-9)) + min((0.9660), min((sum(sku_map[s].box.volume * q for s, q in remaining_counts.items() if q > 0 and s in sku_map and is_top_cap_sku(sku_map[s])) / max(container.volume, 1e-9)), (max([e.volume for e in ems_set.spaces] or [0.0]) / max(container.volume, 1e-9)))))
    return base + 200.0000 * signal
