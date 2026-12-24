"""
新通用 3D 装柜引擎货单特征提取与自适应策略路由器（R2/R3/R4）。

用途：
- 仅基于货单的通用几何与物理约束统计特征（SKU 异构度、薄件占比、禁顶叠/易碎占比、
  必须落地占比、重货底座占比、多站标志、门封需求、弹性件标志）自适应选择构造、
  迭代加宽束搜索（ID-Beam）、地板优先 2D 分解与 LNS 参数配置；
- 100% 通用化，严禁任何 SKU ID、特定尺寸常量或货单名硬编码。

输入/输出：
- 输入：ContainerSpec, Sequence[CargoSKU], budget_s
- 输出：ManifestFeatures（货单特征向量）与 RoutePlan（自适应参数路由配置）

被谁调用：
- backend/solver_v2/engine/construct.py、id_beam.py、adapter.py、lns.py、tests/
"""
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import (
    CargoClass, CargoSKU, ContainerSpec, PackingRole, ZoneType,
)
from backend.solver_v2.engine.blocks import is_top_cap_sku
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
    floor_only_ratio: float = 0.0
    heavy_base_ratio: float = 0.0


@dataclass(frozen=True)
class RoutePlan:
    """自适应求解路由配置（构造 + 迭代加宽束搜索 + 地板优先分解 + LNS + 评分权重）。"""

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
    beam_widths: Tuple[int, ...] = (1, 2, 4)
    enable_floor_first: bool = True
    door_open_stability: bool = False
    door_seal_confine: bool = False


def extract_manifest_features(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
) -> ManifestFeatures:
    """提取货单的通用几何与约束特征。"""
    active = [s for s in cargo_skus if int(s.quantity.required) > 0]
    if not active:
        return ManifestFeatures(0, 0, 0.0, 0.0, 0.0, False, False, False, 0.0, 0.0)

    c_vol = max(float(container.volume), 1e-9)
    total_units = sum(int(s.quantity.required) for s in active)
    total_vol = sum(float(s.box.volume) * int(s.quantity.required) for s in active)
    denom_vol = max(total_vol, 1e-9)

    thin_vol = top_cap_vol = floor_vol = heavy_base_vol = 0.0
    stops = set()
    has_door = has_elastic = False

    for s in active:
        v = float(s.box.volume) * int(s.quantity.required)
        dims = (s.box.x, s.box.y, s.box.z)
        if min(dims) / max(max(dims), 1e-9) < 0.28:
            thin_vol += v
        if is_top_cap_sku(s):
            top_cap_vol += v
        if s.stacking_policy.must_be_on_floor or s.target_zone == ZoneType.FLOOR_ONLY:
            floor_vol += v
        if s.cargo_class == CargoClass.HEAVY and s.stacking_policy.allow_stacking_on_top:
            heavy_base_vol += v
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
        floor_only_ratio=round(floor_vol / denom_vol, 4),
        heavy_base_ratio=round(heavy_base_vol / denom_vol, 4),
    )


def route_solver_config(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    *,
    budget_s: float = 5.0,
    door_open_stability: bool = False,
    door_seal_confine: bool = False,
    options: Optional[Dict[str, Any]] = None,
) -> RoutePlan:
    """根据货单特征与时间预算，确定性地路由至最优构造、ID-Beam、地板分解与 LNS 配置。"""
    opts = options or {}
    dos = bool(door_open_stability or opts.get("door_open_stability", False))
    dsc = bool(door_seal_confine or opts.get("door_seal_confine", False))
    feat = extract_manifest_features(container, cargo_skus)
    tight = float(budget_s) <= 2.6
    huge = feat.total_units >= 1000
    heavy_load = feat.total_units >= 700 or feat.sku_count >= 18
    low_sku = feat.sku_count <= 5 and feat.total_units <= 600
    widths_std: Tuple[int, ...] = (1, 2) if (tight or heavy_load) else (1, 2, 4)

    if feat.has_multistop:
        return RoutePlan(
            "multistop", 4 if not tight else 2, 2 if (tight and heavy_load) else 3, 2 if (tight and heavy_load) else 3,
            180, 3 if (tight and heavy_load) else max(4, 4 if tight else 8),
            True, True, "xzy", "wall",
            ObjectiveWeights(top_cap_floor_penalty=14.0, wall_compactness_bonus=8.0),
            beam_widths=widths_std, enable_floor_first=True,
            door_open_stability=dos, door_seal_confine=dsc,
        )
    if feat.top_cap_ratio >= 0.10 or feat.floor_only_ratio >= 0.08 or feat.has_door_seal or dsc:
        return RoutePlan(
            "top_cap_mixed", 4 if not tight else 2, 2 if (tight and heavy_load) else (3 if heavy_load else 4),
            2 if (tight and heavy_load) else (3 if heavy_load else 4),
            165 if (tight and heavy_load) else (180 if heavy_load else 210),
            3 if (tight and heavy_load) else max(4, 5 if (tight or heavy_load) else 9),
            True, True, "xzy", "wall",
            ObjectiveWeights(top_cap_floor_penalty=28.0, top_cap_elevated_bonus=55.0, dead_cavity_penalty=16.0),
            beam_widths=widths_std, enable_floor_first=True,
            door_open_stability=dos, door_seal_confine=dsc,
        )
    if feat.thin_item_ratio >= 0.30:
        return RoutePlan(
            "dense_thin", 4 if not tight else 2, 2 if (tight and heavy_load) else 3, 2 if (tight and heavy_load) else 3,
            190, 3 if (tight and heavy_load) else max(4, 5 if (tight or heavy_load) else 8),
            True, True, "xzy", "wall",
            ObjectiveWeights(dead_cavity_penalty=22.0, wall_compactness_bonus=8.0),
            beam_widths=widths_std, enable_floor_first=False,
            door_open_stability=dos, door_seal_confine=dsc,
        )
    if feat.sku_count >= 18:
        return RoutePlan(
            "high_hetero", 2, 1 if huge else 2, 2, 140 if huge else 175, 4,
            False, True, "xzy", "wall",
            ObjectiveWeights(),
            beam_widths=(1,) if huge else (1, 2), enable_floor_first=False,
            door_open_stability=dos, door_seal_confine=dsc,
        )
    return RoutePlan(
        "standard", 4 if not tight else 2, 2 if huge else (5 if low_sku and not tight else (3 if (tight or heavy_load) else 4)),
        2 if huge else (4 if low_sku else (3 if heavy_load else 4)),
        170 if huge else (220 if low_sku else 200),
        max(4, 4 if huge else (10 if low_sku and not tight else (5 if (tight or heavy_load) else 8))),
        True, True, "xzy", "wall",
        ObjectiveWeights(),
        beam_widths=widths_std, enable_floor_first=True,
        door_open_stability=dos, door_seal_confine=dsc,
    )
