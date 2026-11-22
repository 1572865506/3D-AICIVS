"""2–3 SKU 混合堆叠模板枚举。

只做几何/堆叠规则合法性；最终仍由 UnifiedSolver 门禁/独立验证器裁决。
"""

from __future__ import annotations

import hashlib
from typing import Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoClass, CargoSKU

from .models import LayerSpec, StackTemplate, TemplateLimits
from .orientations import LayerOrientation, permitted_orientations


def _template_id(parts: Tuple) -> str:
    return "stk_" + hashlib.sha1(repr(parts).encode("utf-8")).hexdigest()[:12]


def _zone_phase(sku: CargoSKU) -> Tuple[str, str]:
    if sku.target_zone is not None and sku.target_zone.name == "DOOR":
        return "DOOR", "DOOR_LAST"
    if sku.target_zone is not None and sku.target_zone.name == "REAR":
        return "REAR", "FIRST"
    return "ANY", "MAIN"


def _layer_ok(
    lower: Optional[LayerSpec],
    lower_sku: Optional[CargoSKU],
    upper_sku: CargoSKU,
    upper_ori: LayerOrientation,
    layers_above_weight: float,
    counts: Dict[str, int],
) -> bool:
    """检查上层是否允许放在当前顶层之上。"""
    if lower is None:
        return True
    if lower.is_flat and getattr(lower_sku.orientation_policy, "flat_only_on_top", False):
        return False
    if upper_sku.stacking_policy.must_be_on_floor:
        return False
    sp = lower_sku.stacking_policy
    if not sp.allow_stacking_on_top:
        return False
    if sp.forbidden_above_categories and upper_sku.cargo_class in sp.forbidden_above_categories:
        return False
    if sp.allowed_above_categories and upper_sku.cargo_class not in sp.allowed_above_categories:
        return False
    if sp.max_bearing_kg is not None and layers_above_weight > sp.max_bearing_kg + 1e-6:
        return False
    if sp.max_pressure_kg_m2 is not None:
        area = max(1e-9, upper_ori.dx * upper_ori.dy)
        if layers_above_weight / area > sp.max_pressure_kg_m2 + 1e-6:
            return False
    # 逐层 footprint 不得大于直接下层
    if upper_ori.dx > lower.dx + 1e-4 or upper_ori.dy > lower.dy + 1e-4:
        return False
    # 同 SKU 最大层数（按层计数）
    max_layers = upper_sku.stacking_policy.max_stack_layers
    if max_layers is not None and counts.get(upper_sku.sku_id, 0) + 1 > max_layers:
        return False
    return True


def enumerate_templates(
    sku_by_id: Dict[str, CargoSKU],
    base_sku_id: str,
    window_ids: Sequence[str],
    remaining: Dict[str, int],
    container_height: float,
    limits: Optional[TemplateLimits] = None,
) -> List[StackTemplate]:
    """枚举以 base_sku 的一个朝向为底、来自窗口 SKU 的混合堆叠模板。"""
    limits = limits or TemplateLimits()
    base = sku_by_id[base_sku_id]
    window = [sku_by_id[s] for s in window_ids if s in sku_by_id and remaining.get(s, 0) > 0]
    if not window:
        return []
    zone, phase = _zone_phase(base)
    out: List[StackTemplate] = []
    seen = set()
    branches = 0

    for base_ori in permitted_orientations(base):
        if base_ori.dz > container_height + 1e-4:
            continue
        base_layer = LayerSpec(
            sku_id=base.sku_id, name=base.name, orientation=base_ori.name,
            dx=base_ori.dx, dy=base_ori.dy, dz=base_ori.dz,
            weight_kg=base.weight_kg, is_flat=base_ori.is_flat,
            is_side=base_ori.is_side, zone=zone, phase=phase,
        )
        counts = {base.sku_id: 1}
        layers = [base_layer]
        # 递归：只在直接下层 footprint 内继续叠
        def dfs(current_layers: List[LayerSpec], current_counts: Dict[str, int], current_h: float,
                current_sku: CargoSKU, current_ori: LayerOrientation,
                current_class: CargoClass):
            nonlocal branches
            if branches >= limits.max_branches:
                return
            branches += 1
            # 记录当前前缀（含单层）
            total_vol = sum(l.volume_m3 for l in current_layers)
            rigid = sum(1 for l in current_layers if not sku_by_id[l.sku_id].quantity.is_elastic)
            elastic = len(current_layers) - rigid
            top_ratio = (current_ori.dx * current_ori.dy) / max(1e-9, base_layer.dx * base_layer.dy)
            stability = round(100.0 - max(0, len(current_layers) - 3) * 6.0 - (1.0 - min(1.0, top_ratio)) * 8.0, 2)
            sig = tuple((l.sku_id, l.orientation, round(l.dx, 4), round(l.dy, 4), round(l.dz, 4)) for l in current_layers)
            if sig not in seen:
                seen.add(sig)
                out.append(StackTemplate(
                    template_id=_template_id((base_sku_id, sig)),
                    base_sku_id=base_sku_id,
                    base_footprint=(base_layer.dx, base_layer.dy),
                    layers=tuple(current_layers),
                    total_height=round(current_h, 4),
                    total_volume_m3=round(total_vol, 6),
                    rigid_count=rigid,
                    elastic_count=elastic,
                    counts=dict(current_counts),
                    zone=zone,
                    phase=phase,
                    stability_score=stability,
                    residual_shape="TAPERED" if top_ratio < 0.9 else "FLAT",
                    provenance="window:" + ",".join(window_ids),
                ))
            if len(current_layers) >= limits.max_layers:
                return
            # 计算当前层以上已经承受的重量；新层的 weight 会加到所有下层
            above_weight = sum(l.weight_kg for l in current_layers[1:]) if len(current_layers) > 1 else 0.0
            for cand in window:
                # 不能超过剩余数量
                if current_counts.get(cand.sku_id, 0) + 1 > remaining.get(cand.sku_id, 0):
                    continue
                # 第一阶段/门封阶段不得混入不同阶段
                if _zone_phase(cand) != (zone, phase):
                    continue
                for ori in permitted_orientations(cand):
                    if current_h + ori.dz > container_height + 1e-4:
                        continue
                    # 检查“当前顶层的 SKU”是否允许 cand 压上来
                    if not _layer_ok(
                        current_layers[-1], current_sku, cand, ori,
                        above_weight + cand.weight_kg, current_counts,
                    ):
                        continue
                    # 新层的最大层数/承重/压力也按整个堆叠校验
                    if cand.stacking_policy.max_stack_layers is not None:
                        if current_counts.get(cand.sku_id, 0) + 1 > cand.stacking_policy.max_stack_layers:
                            continue
                    new_layer = LayerSpec(
                        sku_id=cand.sku_id, name=cand.name, orientation=ori.name,
                        dx=ori.dx, dy=ori.dy, dz=ori.dz, weight_kg=cand.weight_kg,
                        is_flat=ori.is_flat, is_side=ori.is_side, zone=zone, phase=phase,
                    )
                    dfs(
                        current_layers + [new_layer],
                        {**current_counts, cand.sku_id: current_counts.get(cand.sku_id, 0) + 1},
                        current_h + ori.dz, cand, ori, cand.cargo_class,
                    )
        dfs(layers, counts, base_ori.dz, base, base_ori, base.cargo_class)

    # 评分：刚性/体积/稳定性；去重后截断
    def score(t: StackTemplate) -> float:
        return round(t.rigid_count * 120.0 + t.total_volume_m3 * 40.0 + t.stability_score
                     - max(0, t.layer_count - 6) * 3.0, 4)
    out.sort(key=score, reverse=True)
    return out[:limits.max_templates]


def enumerate_all_templates(
    sku_by_id: Dict[str, CargoSKU],
    window_ids: Sequence[str],
    remaining: Dict[str, int],
    container_height: float,
    limits: Optional[TemplateLimits] = None,
) -> List[StackTemplate]:
    """对窗口内每个 SKU 都尝试作为柱底，合并去重后返回。

    门封组必须这样做：SKU-02 的 footprint 小于 SKU-03/04，
    以 SKU-02 为底无法生成“03 在下、02 在上”的混合模板。
    """
    limits = limits or TemplateLimits()
    out: List[StackTemplate] = []
    seen = set()
    for base in window_ids:
        if remaining.get(base, 0) <= 0 or base not in sku_by_id:
            continue
        for t in enumerate_templates(sku_by_id, base, window_ids, remaining,
                                     container_height, limits):
            if t.signature() in seen:
                continue
            seen.add(t.signature())
            out.append(t)
    out.sort(key=lambda t: (t.rigid_count * 120.0 + t.total_volume_m3 * 40.0
                            + t.stability_score - max(0, t.layer_count - 6) * 3.0),
             reverse=True)
    return out[:max(1, limits.max_templates)]
