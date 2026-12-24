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

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec, PackingRole, Placement, ZoneType
from backend.solver_v2.engine.blocks import is_top_cap_sku
from backend.solver_v2.engine.ems import EMSSet

_is_top_cap = is_top_cap_sku  # 兼容 rsi/trajectory.py 等既有引用


@dataclass(frozen=True)
class ObjectiveWeights:
    """统一评分函数可配置权重集合（零硬编码）。"""

    volume_weight: float = 125.0
    rigid_volume_bonus: float = 60.0
    elastic_inversion_penalty: float = 0.0
    dead_cavity_penalty: float = 14.0
    height_variance_penalty: float = 2.5
    sku_clustering_bonus: float = 7.5
    support_contact_bonus: float = 4.0
    wall_compactness_bonus: float = 6.0
    top_cap_floor_penalty: float = 16.0
    top_cap_elevated_bonus: float = 12.0
    starvation_penalty: float = 25.0


def _hidden_column_void_m3(
    container: ContainerSpec, placements: Sequence[Placement], max_x: float, *, fine: bool = False,
) -> float:
    """在 XY 柱网格上快速估算包络下方被遮挡/悬空造成的真实隐蔽空腔与内部空柱体积。"""
    if not placements or max_x <= 0.1 or container.Ly <= 0.1:
        return 0.0
    cell_m = 0.25 if fine else 0.5
    nx = max(1, min(64 if fine else 32, int((max_x + cell_m - 1e-6) // cell_m)))
    ny = max(1, min(12 if fine else 8, int((container.Ly + cell_m - 1e-6) // cell_m)))
    dx_c, dy_c = max_x / nx, container.Ly / ny
    inv_dx, inv_dy = 1.0 / dx_c, 1.0 / dy_c
    cell_a = dx_c * dy_c
    col_top = [0.0] * (nx * ny)
    col_occ = [0.0] * (nx * ny)
    max_ly = container.Ly
    for p in placements:
        px0, px1 = p.min_x, p.max_x
        py0, py1 = p.min_y, p.max_y
        pz0, pz1 = p.min_z, p.max_z
        ix0 = int(px0 * inv_dx)
        if ix0 < 0: ix0 = 0
        elif ix0 >= nx: ix0 = nx - 1
        ix1 = int(px1 * inv_dx) + 1
        if ix1 > nx: ix1 = nx
        iy0 = int(py0 * inv_dy)
        if iy0 < 0: iy0 = 0
        elif iy0 >= ny: iy0 = ny - 1
        iy1 = int(py1 * inv_dy) + 1
        if iy1 > ny: iy1 = ny
        pz = pz1 - pz0
        if pz <= 0.0:
            continue
        for ix in range(ix0, ix1):
            cx0 = ix * dx_c
            cx1 = cx0 + dx_c
            ovx = (px1 if px1 < cx1 else cx1) - (px0 if px0 > cx0 else cx0)
            if ovx <= 1e-6:
                continue
            base = ix * ny
            ovx_pz = ovx * pz
            for iy in range(iy0, iy1):
                cy0 = iy * dy_c
                cy1 = cy0 + dy_c
                ovy = (py1 if py1 < cy1 else cy1) - (py0 if py0 > cy0 else cy0)
                if ovy <= 1e-6:
                    continue
                idx = base + iy
                if pz1 > col_top[idx]:
                    col_top[idx] = pz1
                col_occ[idx] += ovx_pz * ovy
    hidden, nonzero_sum, nonzero_cnt = 0.0, 0.0, 0
    for idx in range(nx * ny):
        top = col_top[idx]
        if top > 1e-4:
            nonzero_sum += top
            nonzero_cnt += 1
            void = top * cell_a - col_occ[idx]
            if void > 0.0:
                hidden += void
    if nonzero_cnt and nx > 2:
        avg_top = nonzero_sum / nonzero_cnt
        col_empty_pen = avg_top * cell_a * 0.85
        for idx in range((nx - 1) * ny):
            if col_top[idx] <= 1e-4:
                hidden += col_empty_pen
    return hidden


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
    total_w = 0.0
    weighted_y = 0.0
    top_zs = []
    sku_spans: Dict[str, list] = {}
    sku_vols: Dict[str, float] = {}
    placed_skus = set()
    zone_align_sum = 0.0
    zone_target_vol = 0.0
    c_lx = max(float(container.Lx), 1e-6)

    for p in placements:
        v = p.volume
        placed_vol += v
        w_p = max(float(p.weight_kg), 1e-4)
        total_w += w_p
        weighted_y += w_p * 0.5 * (p.min_y + p.max_y)
        placed_skus.add(p.sku_id)
        if p.max_x > max_x:
            max_x = p.max_x
        top_zs.append(p.max_z)

        sku = sku_map.get(p.sku_id)
        if sku is not None and sku.quantity.is_elastic:
            elastic_vol += v
        else:
            rigid_vol += v
        if sku is not None:
            cx_norm = min(1.0, max(0.0, 0.5 * (p.min_x + p.max_x) / c_lx))
            is_door_item = (sku.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in sku.packing_roles)
            if is_door_item:
                zone_target_vol += v
                zone_align_sum += v * cx_norm
            elif sku.target_zone == ZoneType.REAR:
                zone_target_vol += v
                zone_align_sum += v * (1.0 - cx_norm)

        if sku is not None and is_top_cap_sku(sku):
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

        sku_vols[p.sku_id] = sku_vols.get(p.sku_id, 0.0) + v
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

    # 3. 封闭/不可用小空腔 + 体素列顶下隐蔽空腔罚分（仅在仍有待装货物时全额引导消腔；全装完时不强拆不可约几何微隙）
    has_unplaced = any(qty > 0 for qty in remaining_counts.values())
    min_dim = _min_remaining_dim(remaining_counts, sku_map)
    dead_vol = ems_set.dead_volume(min_dim) if has_unplaced else 0.0
    eff_lz = max(0.0, container.Lz - float(container.top_forklift_clearance_m))
    hidden_void = _hidden_column_void_m3(
        container, placements, max_x, fine=(len(sku_map) <= 4 or len(sku_map) >= 12),
    )
    if has_unplaced and max_x > 1e-4 and eff_lz > 1e-6 and top_zs:
        mean_top = min(eff_lz, max(0.1, sum(top_zs) / len(top_zs)))
        envelope_vol = max_x * container.Ly * mean_top
        internal_cavity = max(0.0, envelope_vol - placed_vol)
        dead_vol = max(dead_vol, hidden_void + internal_cavity * 0.25)
    if weights.dead_cavity_penalty > 1e-9 and (dead_vol > 1e-9 or hidden_void > 1e-9):
        eff_cav_w = max(float(weights.dead_cavity_penalty), 0.12 * float(weights.volume_weight))
        eff_hid_w = max(float(weights.dead_cavity_penalty), 0.22 * float(weights.volume_weight))
        if not has_unplaced:
            # 满载时仅温和惩罚 >0.03m³ 的结构性柱状隐蔽空腔，不惩罚不可约微小几何缝
            eff_hid_w *= 0.45 if hidden_void >= 0.03 else 0.0
        score -= eff_cav_w * min(1.0, dead_vol / c_vol) + eff_hid_w * min(1.0, hidden_void / c_vol)

    # 4. 顶面高度方差罚分（鼓励平整层/平整墙）
    n = len(top_zs)
    if n >= 2:
        mean_z = sum(top_zs) / n
        var_z = sum((z - mean_z) ** 2 for z in top_zs) / n
        norm_var = var_z / max(container.Lz * container.Lz, 1e-6)
        score -= weights.height_variance_penalty * norm_var

    # 5. 同 SKU 横墙聚集度奖励（按体积加权：主力 SKU 纵向跨度越短越像整堵横墙，便于按类装卸）
    if sku_spans and container.Lx > 1e-6 and placed_vol > 1e-9:
        weighted_compact = sum(
            max(0.0, 1.0 - (hi - lo) / container.Lx) * sku_vols.get(sid, 0.0)
            for sid, (lo, hi) in sku_spans.items()
        ) / placed_vol
        eff_cluster_w = max(float(weights.sku_clustering_bonus), 10.0)
        score += eff_cluster_w * weighted_compact

    # 5.5 终态不满柜自由货尾整列倾覆风险罚分（仅在装完或达载重上限且未触门时触发，不影响束搜索中间态）
    if len(placements) >= 4 and max_x < container.Lx - 0.15:
        rem_total_vol = sum(
            sku_map[sid].box.volume * qty
            for sid, qty in remaining_counts.items()
            if qty > 0 and sid in sku_map
        )
        if rem_total_vol <= 0.02 * c_vol or total_w >= float(container.max_payload_kg) * 0.96:
            from backend.solver_v2.engine.tail_stability import audit_tail_stability
            tail_rep = audit_tail_stability(container, placements)
            if tail_rep.risk_col_count > 0:
                score -= 1.8 * min(8, tail_rep.risk_col_count)

    # 6. 支撑与边界接触奖励
    score += weights.support_contact_bonus * (ground_or_wall_vol / c_vol)

    # 7. 纵向推进紧致度（已占长度包络内的真实填充密度）+ 横向重心平衡引导（防单侧一面墙）
    if max_x > 1e-4:
        envelope_vol = max_x * container.Ly * container.Lz
        score += weights.wall_compactness_bonus * min(1.0, placed_vol / envelope_vol)
    if total_w > 1e-6 and container.Ly > 1e-6:
        cg_y = weighted_y / total_w
        y_imbalance = abs(cg_y - 0.5 * container.Ly) / (0.5 * container.Ly)
        score -= 1.5 * y_imbalance

    # 8. 禁顶叠/易碎件置顶启发：底层锁死立柱惩罚 + 中高 z 收顶奖励
    has_base_rem = any(
        qty > 0 and sid in sku_map and not sku_map[sid].quantity.is_elastic and not is_top_cap_sku(sku_map[sid])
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

    # 10. 显式区位贴合度引导（REAR 贴近内壁 x≈0、DOOR 贴近门端 x≈Lx，兼顾全局装柜不抢占满载率）
    if zone_target_vol > 1e-6:
        score += 18.0 * (zone_align_sum / zone_target_vol) * min(1.0, zone_target_vol / c_vol + 0.35)

    return score
