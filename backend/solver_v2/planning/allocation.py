"""订单规划的分配工具：数量拆分、下界、多站统计、放置结果归一化。

用途：
    为 OrderPlanner 提供纯函数工具，避免编排主流程里散落数量/体积计算。
    所有函数只读 CargoSKU 与 solution，不修改求解器状态。

输入 / 输出：
    - 输入：CargoSKU 列表、剩余数量映射、ContainerOption、solution；
    - 输出：新的 CargoSKU 子清单、数量映射、下界、体积/重量、放置统计。

被谁调用：
    backend/solver_v2/planning/order_planner.py、tests/test_order_planner.py。
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, QuantityPlan


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """兼容 dataclass / dict 两种放置结果。"""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _placement_dim(placement: Any, axis: str) -> float:
    direct = _get(placement, axis)
    if direct is not None:
        try:
            return float(direct)
        except (TypeError, ValueError):
            pass
    orientation = _get(placement, "orientation")
    value = _get(orientation, axis, 0.0) if orientation is not None else 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def quantity_map(cargo_list: Sequence[CargoSKU]) -> Dict[str, int]:
    """货单 -> {sku_id: required}。"""
    return {c.sku_id: max(0, int(c.quantity.required)) for c in cargo_list}


def clone_with_quantity(sku: CargoSKU, qty: int) -> CargoSKU:
    """克隆 SKU 并把 required 收缩到 qty，保留朝向/承重/多站等全部约束。"""
    qty = max(0, int(qty))
    quantity = QuantityPlan(
        required=qty,
        min_quantity=0,
        max_quantity=qty,
        is_elastic=bool(sku.quantity.is_elastic),
    )
    return replace(sku, quantity=quantity)


def get_kit_binding(sku: CargoSKU) -> Tuple[Optional[str], int]:
    """读取 SKU 的齐套绑定配置 (kit_group_id, kit_unit_qty)；未配置时返回 (None, 1)。"""
    profile = getattr(sku, "cargo_profile", None)
    placement_policy = getattr(profile, "placement_policy", None) if profile is not None else None
    if placement_policy is None:
        return None, 1
    gid = getattr(placement_policy, "kit_group_id", None)
    if gid is None or not str(gid).strip():
        return None, 1
    raw_unit = getattr(placement_policy, "kit_unit_qty", 1)
    unit_qty = max(1, int(raw_unit)) if raw_unit is not None else 1
    return str(gid).strip(), unit_qty


def align_kit_quantities(
    cargo_list: Sequence[CargoSKU],
    quantities: Mapping[str, int],
) -> Tuple[Dict[str, int], Dict[str, int], List[str]]:
    """按齐套绑定比例协同对齐各 SKU 目标配额，绝不拆出半套废货。

    规则：
        对同一 kit_group_id 的成员，按最小可成套倍数
        K = min(avail_i // kit_unit_qty_i) 计算目标配额 target_i = K * kit_unit_qty_i；
        未成套余量 leftover_i = avail_i - target_i 显式返回至 unplaced，并生成中文建议。
    返回：
        (aligned_quantities, unplaced_leftovers, suggestions)
    """
    aligned: Dict[str, int] = {
        sku.sku_id: max(0, int(quantities.get(sku.sku_id, 0) or 0))
        for sku in cargo_list
    }
    groups: Dict[str, List[Tuple[CargoSKU, int]]] = {}
    for sku in cargo_list:
        gid, unit_qty = get_kit_binding(sku)
        if gid is not None:
            groups.setdefault(gid, []).append((sku, unit_qty))

    if not groups:
        return aligned, {}, []

    unplaced: Dict[str, int] = {}
    suggestions: List[str] = []
    for gid in sorted(groups.keys()):
        members = groups[gid]
        k_sets = min(
            max(0, int(quantities.get(sku.sku_id, 0) or 0)) // unit_qty
            for sku, unit_qty in members
        )
        leftover_parts: List[str] = []
        for sku, unit_qty in members:
            avail = max(0, int(quantities.get(sku.sku_id, 0) or 0))
            target = k_sets * unit_qty
            aligned[sku.sku_id] = target
            leftover = avail - target
            if leftover > 0:
                unplaced[sku.sku_id] = leftover
                leftover_parts.append(f"{sku.sku_id} 余 {leftover} 件（单套需 {unit_qty} 件）")
        if leftover_parts:
            ratio_desc = ":".join(f"{sku.sku_id}×{u}" for sku, u in members)
            suggestions.append(
                f"齐套组 {gid}（比例 {ratio_desc}）按最大整套数对齐为 {k_sets} 套，"
                f"未成套余量暂不装柜以避免半套废货：{'、'.join(leftover_parts)}；"
                f"建议补齐缺口件数或单独发运。"
            )
    return aligned, unplaced, suggestions


def align_kit_manifest(
    cargo_list: Sequence[CargoSKU],
) -> Tuple[List[CargoSKU], Dict[str, int], List[str]]:
    """对单柜/多柜货单执行齐套比例对齐，返回对齐后的 CargoSKU 列表、未成套余量与中文建议。"""
    qmap = quantity_map(cargo_list)
    aligned, unplaced, suggestions = align_kit_quantities(cargo_list, qmap)
    if not unplaced:
        return list(cargo_list), {}, []
    out: List[CargoSKU] = []
    for sku in cargo_list:
        target = int(aligned.get(sku.sku_id, 0) or 0)
        if target != int(sku.quantity.required):
            out.append(clone_with_quantity(sku, target))
        else:
            out.append(sku)
    return out, unplaced, suggestions


def manifest_for_quantities(
    cargo_list: Sequence[CargoSKU],
    quantities: Mapping[str, int],
    prioritize_rigid: bool = True,
    align_kits: bool = True,
) -> List[CargoSKU]:
    """把数量映射还原成 CargoSKU 子清单；默认刚性件排在弹性件之前，启用齐套时按整套对齐。"""
    effective_quantities: Mapping[str, int] = quantities
    if align_kits:
        effective_quantities, _, _ = align_kit_quantities(cargo_list, quantities)
    out: List[CargoSKU] = []
    for sku in cargo_list:
        qty = int(effective_quantities.get(sku.sku_id, 0) or 0)
        if qty > 0:
            out.append(clone_with_quantity(sku, qty))
    if prioritize_rigid:
        out.sort(key=lambda c: (bool(c.quantity.is_elastic), c.sku_id))
    return out


def count_placements(solution: Any) -> Dict[str, int]:
    """统计 solution 中每个 SKU 的实际放置件数。"""
    counts: Dict[str, int] = {}
    for placement in getattr(solution, "placements", None) or []:
        sku_id = _get(placement, "sku_id") or _get(placement, "sku")
        if sku_id is None:
            continue
        sid = str(sku_id)
        counts[sid] = counts.get(sid, 0) + 1
    return counts


def placement_volume(solution: Any) -> float:
    """已放置箱体的总体积（m³）。"""
    total = 0.0
    for placement in getattr(solution, "placements", None) or []:
        total += (
            _placement_dim(placement, "dx")
            * _placement_dim(placement, "dy")
            * _placement_dim(placement, "dz")
        )
    return total


def subtract_quantities(remaining: Dict[str, int], placed: Mapping[str, int]) -> None:
    """从剩余数量中扣减实际放置数（原地修改）。"""
    for sku_id, qty in placed.items():
        if sku_id in remaining:
            remaining[sku_id] = max(0, int(remaining[sku_id]) - int(qty))


def has_remaining(
    remaining: Mapping[str, int],
    cargo_by_id: Mapping[str, CargoSKU],
    include_elastic: bool = True,
) -> bool:
    """是否还有需要装入的货物（可按需排除弹性件）。"""
    for sku_id, qty in remaining.items():
        if int(qty) <= 0:
            continue
        sku = cargo_by_id.get(sku_id)
        if sku is None:
            continue
        if include_elastic or not bool(sku.quantity.is_elastic):
            return True
    return False


def placed_totals(containers: Sequence[Any]) -> Dict[str, int]:
    """汇总多个柜的实际放置数。"""
    totals: Dict[str, int] = {}
    for plan in containers:
        for sku_id, qty in (getattr(plan, "placed", None) or {}).items():
            totals[sku_id] = totals.get(sku_id, 0) + int(qty)
    return totals


def unplaced_quantities(
    cargo_list: Sequence[CargoSKU],
    placed: Mapping[str, int],
) -> Dict[str, int]:
    """按 required 计算未装数量（含弹性件）。"""
    out: Dict[str, int] = {}
    for sku in cargo_list:
        remaining = int(sku.quantity.required) - int(placed.get(sku.sku_id, 0))
        if remaining > 0:
            out[sku.sku_id] = remaining
    return out


def rigid_unplaced_quantities(
    cargo_list: Sequence[CargoSKU],
    placed: Mapping[str, int],
) -> Dict[str, int]:
    """只统计未装刚性件（弹性件不参与履约硬指标）。"""
    out: Dict[str, int] = {}
    for sku in cargo_list:
        if bool(sku.quantity.is_elastic):
            continue
        remaining = int(sku.quantity.required) - int(placed.get(sku.sku_id, 0))
        if remaining > 0:
            out[sku.sku_id] = remaining
    return out


def total_volume(cargo_list: Sequence[CargoSKU], quantities: Optional[Mapping[str, int]] = None) -> float:
    quantities = quantities or quantity_map(cargo_list)
    return float(sum(c.box.volume * int(quantities.get(c.sku_id, 0) or 0) for c in cargo_list))


def total_weight(cargo_list: Sequence[CargoSKU], quantities: Optional[Mapping[str, int]] = None) -> float:
    quantities = quantities or quantity_map(cargo_list)
    return float(sum(c.weight_kg * int(quantities.get(c.sku_id, 0) or 0) for c in cargo_list))


def volume_for_quantities(
    cargo_list: Iterable[CargoSKU],
    quantities: Mapping[str, int],
) -> float:
    return float(sum(c.box.volume * int(quantities.get(c.sku_id, 0) or 0) for c in cargo_list))


def stop_count(cargo_list: Sequence[CargoSKU]) -> int:
    return len({int(c.unload_stop) for c in cargo_list if getattr(c, "unload_stop", None) is not None})


def stop_volume_breakdown(
    cargo_list: Sequence[CargoSKU],
    quantities: Mapping[str, int],
) -> Dict[int, float]:
    """按卸货站汇总体积，用于多站区段估算。"""
    out: Dict[int, float] = {}
    for sku in cargo_list:
        qty = int(quantities.get(sku.sku_id, 0) or 0)
        stop = getattr(sku, "unload_stop", None)
        if qty <= 0 or stop is None:
            continue
        key = int(stop)
        out[key] = out.get(key, 0.0) + sku.box.volume * qty
    return out


def box_fits(dims: Sequence[float], spec: Any) -> bool:
    """轴对齐的必要条件：三个方向排序后逐项不超过柜内尺寸。"""
    try:
        item = sorted((float(d) for d in dims), reverse=True)
        box = sorted((float(spec.Lx), float(spec.Ly), float(spec.Lz)), reverse=True)
    except (TypeError, ValueError):
        return True
    return all(a <= b + 1e-9 for a, b in zip(item, box))


def largest_remaining_box(
    cargo_list: Iterable[CargoSKU],
    remaining: Mapping[str, int],
) -> Optional[Tuple[float, float, float]]:
    """剩余货物中体积最大的单件尺寸，用于过滤放不进的柜型。"""
    best: Optional[Tuple[float, float, float]] = None
    best_volume = -1.0
    for sku in cargo_list:
        if int(remaining.get(sku.sku_id, 0) or 0) <= 0:
            continue
        volume = float(sku.box.volume)
        if volume > best_volume:
            best_volume = volume
            best = (float(sku.box.x), float(sku.box.y), float(sku.box.z))
    return best


def lower_bounds(
    cargo_list: Sequence[CargoSKU],
    options: Sequence[Any],
    multi_stop: bool = True,
) -> Dict[str, float]:
    """体积/重量下界 + 多站开销估算。

    k_lb 是真实下界（不乘装载率）；k_est 只用于初始估算与建议，
    多站时按每多一站约 6% 区段开销折算，最低保留 55% 有效容积。
    """
    volume = total_volume(cargo_list)
    weight = total_weight(cargo_list)
    max_volume = max((float(o.volume) for o in options), default=0.0)
    max_payload = max((float(o.spec.max_payload_kg) for o in options), default=0.0)

    k_vol = int(math.ceil(volume / max_volume)) if max_volume > 1e-9 else 0
    k_weight = int(math.ceil(weight / max_payload)) if max_payload > 1e-9 else 0
    k_lb = max(1, k_vol, k_weight)

    stops = stop_count(cargo_list)
    efficiency = 1.0
    if multi_stop and stops > 1:
        efficiency = max(0.55, 1.0 - 0.06 * (stops - 1))
    k_est = k_lb
    if max_volume > 1e-9:
        k_est = max(k_lb, int(math.ceil(volume / (max_volume * efficiency))))

    return {
        "k_lb": float(k_lb),
        "k_est": float(k_est),
        "total_volume_m3": round(volume, 4),
        "total_weight_kg": round(weight, 3),
        "stop_count": float(stops),
        "multi_stop_efficiency": round(efficiency, 4),
    }
