"""
新通用 3D 装柜引擎货单特征提取与自适应策略路由器（P2）。

用途：
- 仅基于货单的通用几何与物理约束统计特征（SKU 异构度、薄件占比、禁顶叠/易碎占比、
  多站标志、门封需求、弹性件标志）自适应选择构造与 LNS 参数配置；
- 100% 通用化，严禁任何 SKU ID、特定尺寸常量或货单名硬编码。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], budget_s
- 输出：ManifestFeatures（货单特征向量）与 RoutePlan（自适应参数路由配置）

被谁调用：
- backend/solver_v2/engine/construct.py、adapter.py、lns.py、tests/test_p2_lns_router.py
"""
from dataclasses import dataclass
from typing import Sequence

from backend.solver_v2.domain.models import (
    CargoClass, CargoSKU, ContainerSpec, PackingRole, ZoneType,
)
from backend.solver_v2.engine.objective import ObjectiveWeights


@dataclass(frozen=True)
class ManifestFeatures:
    """货单通用统计特征（不可变、零硬编码）。"""

    sku_count: int
    total_units: int
    volume_ratio: float
    thin_item_ratio: float
    top_cap_ratio: float
    has_multistop: bool
    has_door_seal: bool
    has_elastic: bool


@dataclass(frozen=True)
class RoutePlan:
    """自适应求解路由配置（构造 + 束搜索 + LNS + 评分权重）。"""

    profile_name: str
    beam_width: int
    beam_depth: int
    branch_k: int
    rollout_max_steps: int
    lns_iters: int
    enable_composite: bool
    enable_gap_fill: bool
    primary_ems_strategy: str
    primary_rank_mode: str
    weights: ObjectiveWeights
    prefer_engine: str = "v2"


def is_top_cap_sku(sku: CargoSKU) -> bool:
    """判定某 SKU 是否属于“宜置顶收顶、不宜过早铺底”的弱顶叠/易碎货物。"""
    stk = sku.stacking_policy
    if stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY:
        return False
    if not stk.allow_stacking_on_top or sku.cargo_class == CargoClass.FRAGILE:
        return True
    if stk.max_bearing_kg is not None and sku.weight_kg > 1e-6:
        return stk.max_bearing_kg < sku.weight_kg * 1.5
    return False


def extract_manifest_features(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
) -> ManifestFeatures:
    """提取货单的通用几何与约束特征。"""
    active = [s for s in cargo_skus if int(s.quantity.required) > 0]
    if not active:
        return ManifestFeatures(0, 0, 0.0, 0.0, 0.0, False, False, False)

    c_vol = max(float(container.volume), 1e-9)
    total_units = sum(int(s.quantity.required) for s in active)
    total_vol = sum(float(s.box.volume) * int(s.quantity.required) for s in active)
    denom_vol = max(total_vol, 1e-9)

    thin_vol = top_cap_vol = 0.0
    stops = set()
    has_door = has_elastic = False

    for s in active:
        v = float(s.box.volume) * int(s.quantity.required)
        dims = (s.box.x, s.box.y, s.box.z)
        if min(dims) / max(max(dims), 1e-9) < 0.28:
            thin_vol += v
        if is_top_cap_sku(s):
            top_cap_vol += v
        if s.unload_stop is not None:
            stops.add(int(s.unload_stop))
        if s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles:
            has_door = True
        if s.quantity.is_elastic:
            has_elastic = True

    return ManifestFeatures(
        sku_count=len(active),
        total_units=total_units,
        volume_ratio=round(total_vol / c_vol, 4),
        thin_item_ratio=round(thin_vol / denom_vol, 4),
        top_cap_ratio=round(top_cap_vol / denom_vol, 4),
        has_multistop=len(stops) >= 2,
        has_door_seal=has_door,
        has_elastic=has_elastic,
    )


def route_solver_config(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    *,
    budget_s: float = 5.0,
) -> RoutePlan:
    """根据货单特征与时间预算，确定性地路由至最优构造与 LNS 策略配置。"""
    feat = extract_manifest_features(container, cargo_skus)
    tight = float(budget_s) <= 2.0

    if feat.has_multistop:
        return RoutePlan(
            "multistop", 2, 3, 3, 160, 3 if tight else 5, feat.sku_count <= 16, True,
            "xzy", "wall", ObjectiveWeights(top_cap_floor_penalty=14.0, wall_compactness_bonus=8.0),
        )
    if feat.top_cap_ratio >= 0.12 or feat.has_door_seal:
        return RoutePlan(
            "top_cap_mixed", 3, 4 if tight else 5, 4, 180, 4 if tight else 7, feat.sku_count <= 18, True,
            "xzy", "wall", ObjectiveWeights(top_cap_floor_penalty=22.0, top_cap_elevated_bonus=6.0, dead_cavity_penalty=20.0),
        )
    if feat.thin_item_ratio >= 0.35:
        return RoutePlan(
            "dense_thin", 3, 4, 4, 200, 4 if tight else 6, feat.sku_count <= 16, True,
            "xzy", "wall", ObjectiveWeights(dead_cavity_penalty=22.0, wall_compactness_bonus=8.0),
        )
    if feat.sku_count >= 18:
        return RoutePlan(
            "high_hetero", 2, 2, 3, 180, 2 if tight else 3, False, True,
            "xzy", "wall", ObjectiveWeights(),
        )
    return RoutePlan(
        "standard", 3, 4 if tight else 5, 4, 180, 4 if tight else 6, True, True,
        "xzy", "wall", ObjectiveWeights(),
    )
