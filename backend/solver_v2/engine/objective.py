"""
新通用 3D 装柜引擎统一评分函数（P1）。

用途：
- 提供单一、可配置、零硬编码的状态评估函数 score_state，用于束搜索与多策略择优；
- 权重全部收敛于不可变数据类 ObjectiveWeights，严禁任何特定 SKU 或尺寸常量分支。

输入/输出：
- 输入：ContainerSpec, placements, remaining_counts, sku_map, ems_set, weights
- 输出：标量综合评分 float（越大越优）

被谁调用：
- backend/solver_v2/engine/construct.py、tests/test_p1_v2_engine.py
"""
from dataclasses import dataclass
from typing import Dict, Sequence

from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, Placement, ZoneType
from backend.solver_v2.engine.ems import EMSSet


@dataclass(frozen=True)
class ObjectiveWeights:
    """统一评分函数可配置权重集合（零硬编码）。"""

    volume_weight: float = 125.0
    rigid_volume_bonus: float = 60.0
    elastic_inversion_penalty: float = 0.0
    dead_cavity_penalty: float = 14.0
    height_variance_penalty: float = 2.5
    sku_clustering_bonus: float = 2.0
    support_contact_bonus: float = 4.0
    wall_compactness_bonus: float = 6.0
    top_cap_floor_penalty: float = 16.0
    top_cap_elevated_bonus: float = 12.0
    starvation_penalty: float = 25.0


def _is_top_cap(sku: CargoSKU) -> bool:
    """判断货物是否为不宜过早铺底的禁顶叠/易碎/低承重件。"""
    stk = sku.stacking_policy
    if stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY:
        return False
    if not stk.allow_stacking_on_top or sku.cargo_class == CargoClass.FRAGILE:
        return True
    if stk.max_bearing_kg is not None and sku.weight_kg > 1e-6:
        return stk.max_bearing_kg < sku.weight_kg * 1.5
    return False


def _min_remaining_dim(
    remaining_counts: Dict[str, int],
    sku_map: Dict[str, CargoSKU],
) -> float:
    """计算所有剩余货物中的最小单边尺寸，用于判定封闭/不可用小空腔。"""
    min_d = float("inf")
    for sid, qty in remaining_counts.items():
        if qty <= 0:
            continue
        sku = sku_map.get(sid)
        if sku is None:
            continue
        d = min(sku.box.x, sku.box.y, sku.box.z)
        if d < min_d:
            min_d = d
    return 0.0 if min_d == float("inf") else min_d


def score_state(
    container: ContainerSpec,
    placements: Sequence[Placement],
    remaining_counts: Dict[str, int],
    sku_map: Dict[str, CargoSKU],
    ems_set: EMSSet,
    weights: ObjectiveWeights = ObjectiveWeights(),
) -> float:
    """
    计算当前装柜状态的统一综合评分（越大越优）。

    组成项：
    1. 装载总体积占比（主目标）；
    2. 刚性件优先权奖励，以及刚性未装完时弹性件抢占的严格倒挂罚分；
    3. 不可用小空腔体积罚分（EMS 最小边小于剩余货物最小边）；
    4. 规整度指标：顶面高度方差罚分、同 SKU 聚集奖励、靠地/靠壁支撑接触奖励、
       纵向推进紧致度奖励。
    """
    c_vol = max(container.volume, 1e-9)
    if not placements:
        return 0.0

    placed_vol = 0.0
    rigid_vol = 0.0
    elastic_vol = 0.0
    max_x = 0.0
    ground_or_wall_vol = 0.0
    top_cap_wasted_col_vol = 0.0
    top_cap_elevated_vol = 0.0
    top_zs = []
    sku_spans: Dict[str, list] = {}
    placed_skus = set()

    for p in placements:
        v = p.volume
        placed_vol += v
        placed_skus.add(p.sku_id)
        if p.max_x > max_x:
            max_x = p.max_x
        top_zs.append(p.max_z)

        sku = sku_map.get(p.sku_id)
        if sku is not None and sku.quantity.is_elastic:
            elastic_vol += v
        else:
            rigid_vol += v

        if sku is not None and _is_top_cap(sku):
            if p.min_z <= 1e-3:
                headroom = max(0.0, container.Lz - p.max_z)
                if headroom > 0.25:
                    top_cap_wasted_col_vol += (p.max_x - p.min_x) * (p.max_y - p.min_y) * headroom
            else:
                top_cap_elevated_vol += v

        # 靠地或靠侧壁/内壁接触奖励（隐式提升稳定性与紧致度）
        touches = 0
        if p.min_z <= 1e-3:
            touches += 1
        if p.min_x <= 1e-3:
            touches += 1
        if p.min_y <= 1e-3 or p.max_y >= container.Ly - 1e-3:
            touches += 1
        if touches > 0:
            ground_or_wall_vol += v * (touches / 3.0)

        span = sku_spans.get(p.sku_id)
        if span is None:
            sku_spans[p.sku_id] = [p.min_x, p.max_x]
        else:
            if p.min_x < span[0]:
                span[0] = p.min_x
            if p.max_x > span[1]:
                span[1] = p.max_x

    # 1. 主目标：总体积利用率
    vol_ratio = placed_vol / c_vol
    score = weights.volume_weight * vol_ratio

    # 2. 刚性优先权 & 弹性倒挂惩罚
    rigid_rem_vol = sum(
        sku_map[sid].box.volume * qty
        for sid, qty in remaining_counts.items()
        if qty > 0 and sid in sku_map and not sku_map[sid].quantity.is_elastic
    )
    score += weights.rigid_volume_bonus * (rigid_vol / c_vol)
    if weights.elastic_inversion_penalty > 1e-6 and rigid_rem_vol > 1e-6 and elastic_vol > 1e-6:
        score -= weights.elastic_inversion_penalty * (elastic_vol / c_vol)

    # 3. 封闭/不可用小空腔罚分
    min_dim = _min_remaining_dim(remaining_counts, sku_map)
    if min_dim > 0.0:
        dead_vol = ems_set.dead_volume(min_dim)
        score -= weights.dead_cavity_penalty * min(1.0, dead_vol / c_vol)

    # 4. 顶面高度方差罚分（鼓励平整层/平整墙）
    n = len(top_zs)
    if n >= 2:
        mean_z = sum(top_zs) / n
        var_z = sum((z - mean_z) ** 2 for z in top_zs) / n
        norm_var = var_z / max(container.Lz * container.Lz, 1e-6)
        score -= weights.height_variance_penalty * norm_var

    # 5. 同 SKU 聚集度奖励（同一 SKU 纵向跨度越小越集中）
    if sku_spans and container.Lx > 1e-6:
        avg_compact = sum(
            max(0.0, 1.0 - (hi - lo) / container.Lx) for lo, hi in sku_spans.values()
        ) / len(sku_spans)
        score += weights.sku_clustering_bonus * avg_compact

    # 6. 支撑与边界接触奖励
    score += weights.support_contact_bonus * (ground_or_wall_vol / c_vol)

    # 7. 纵向推进紧致度（已占长度包络内的真实填充密度）
    if max_x > 1e-4:
        envelope_vol = max_x * container.Ly * container.Lz
        score += weights.wall_compactness_bonus * min(1.0, placed_vol / envelope_vol)

    # 8. 禁顶叠/易碎件置顶启发：底层锁死立柱惩罚 + 中高 z 收顶奖励
    has_base_rem = any(
        qty > 0 and sid in sku_map and not sku_map[sid].quantity.is_elastic and not _is_top_cap(sku_map[sid])
        for sid, qty in remaining_counts.items()
    )
    if top_cap_wasted_col_vol > 1e-6 and (has_base_rem or rigid_rem_vol > 1e-6):
        score -= weights.top_cap_floor_penalty * min(1.0, top_cap_wasted_col_vol / c_vol)
    if top_cap_elevated_vol > 1e-6:
        score += weights.top_cap_elevated_bonus * min(1.0, top_cap_elevated_vol / c_vol)

    # 9. 刚性 SKU 防饥饿惩罚（仍有未放且放置数为 0 的刚性 SKU）
    starved_rigid = sum(
        1 for sid, qty in remaining_counts.items()
        if qty > 0 and sid in sku_map and not sku_map[sid].quantity.is_elastic and sid not in placed_skus
    )
    if starved_rigid > 0:
        total_rigid_skus = max(
            1,
            sum(1 for s in sku_map.values() if not s.quantity.is_elastic and s.quantity.required > 0),
        )
        score -= weights.starvation_penalty * (starved_rigid / total_rigid_skus)

    return score
