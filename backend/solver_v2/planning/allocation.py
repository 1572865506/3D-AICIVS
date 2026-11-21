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


def manifest_for_quantities(
    cargo_list: Sequence[CargoSKU],
    quantities: Mapping[str, int],
    prioritize_rigid: bool = True,
) -> List[CargoSKU]:
    """把数量映射还原成 CargoSKU 子清单；默认刚性件排在弹性件之前。"""
    out: List[CargoSKU] = []
    for sku in cargo_list:
        qty = int(quantities.get(sku.sku_id, 0) or 0)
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
