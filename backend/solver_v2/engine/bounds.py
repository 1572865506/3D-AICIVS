"""
实例级物理紧上界计算器（R1）。

用途：
- 为单柜装柜实例计算纯函数、100% 确定性的四维物理松弛紧上界：
  1. orient_ub_pct：过滤掉所有合法朝向均无法放入容器（含 top_forklift_clearance_m）
     的不可装 SKU 后的总体积占柜容积比（上限 100%）；
  2. volume_ub_pct：可行货物总体积 / 柜容积（上限 100%）；
  3. weight_ub_pct：按单位体积密度（weight_kg / volume）升序求解连续背包 LP，
     计算载重上限 max_payload_kg 下的最大可达体积占比；
  4. floor_ub_pct：计算既 must_be_on_floor 又 !allow_stacking_on_top 的立柱锁定件
     最小合法底面积及上方不可用垂直死空间，超底面积时按高度加权比例截断。
- 输出综合紧上界 ub_util_pct 与最紧瓶颈标签 binding（"volume"|"weight"|"floor"|"orient"）。

输入/输出：
- 输入：ContainerSpec + Sequence[CargoSKU]
- 输出：不可变 Bounds 数据类

被谁调用：
- bench/run_bench.py、tests/test_r1_bounds_and_frozen_v2.py 及引擎评估模块
"""
from dataclasses import dataclass
from typing import List, Literal, Sequence, Tuple

from backend.solver_v2.domain.models import (
    CargoSKU,
    ContainerSpec,
    Orientation3D,
    PlacementContext,
)

BindingType = Literal["volume", "weight", "floor", "orient"]

_EPS = 1e-6
_ALL_CONTEXTS: Tuple[PlacementContext, ...] = (
    PlacementContext.MAIN_WALL,
    PlacementContext.TOP_FILL,
    PlacementContext.GAP_FILL,
    PlacementContext.DOOR_SEAL,
)


@dataclass(frozen=True)
class Bounds:
    """不可变实例级物理紧上界摘要。"""

    ub_util_pct: float
    binding: BindingType
    volume_ub_pct: float
    weight_ub_pct: float
    floor_ub_pct: float
    orient_ub_pct: float
    feasible_cargo_volume: float
    container_volume: float


def _collect_fit_orientations(
    sku: CargoSKU, lx: float, ly: float, eff_lz: float
) -> List[Orientation3D]:
    """收集 SKU 在所有合法业务上下文中可放入有效容器包络内的去重朝向。"""
    seen = set()
    fit: List[Orientation3D] = []
    for ctx in _ALL_CONTEXTS:
        for ori in sku.orientation_policy.get_legal_orientations(sku.box, ctx):
            key = (round(ori.dx, 6), round(ori.dy, 6), round(ori.dz, 6))
            if key in seen:
                continue
            seen.add(key)
            if ori.dx <= lx + _EPS and ori.dy <= ly + _EPS and ori.dz <= eff_lz + _EPS:
                fit.append(ori)
    return fit


def _compute_weight_ub_pct(
    feasible_entries: Sequence[Tuple[CargoSKU, List[Orientation3D]]],
    max_payload_kg: float,
    container_volume: float,
) -> float:
    """按单位体积密度升序做连续背包 LP，求载重限制下的最大可达体积占比。"""
    if container_volume <= _EPS or not feasible_entries:
        return 0.0
    rem_weight = max(0.0, float(max_payload_kg))
    ordered = sorted(
        feasible_entries,
        key=lambda p: (p[0].weight_kg / max(p[0].box.volume, 1e-12), p[0].sku_id),
    )
    loaded_vol = 0.0
    for sku, _ in ordered:
        qty = int(sku.quantity.required)
        total_vol = float(sku.box.volume) * qty
        total_wt = float(sku.weight_kg) * qty
        if sku.weight_kg <= _EPS:
            loaded_vol += total_vol
            continue
        if rem_weight <= _EPS:
            break
        if rem_weight >= total_wt - _EPS:
            loaded_vol += total_vol
            rem_weight = max(0.0, rem_weight - total_wt)
        else:
            loaded_vol += total_vol * (rem_weight / total_wt)
            break
    return min(100.0, 100.0 * loaded_vol / container_volume)


def _compute_floor_ub_pct(
    feasible_entries: Sequence[Tuple[CargoSKU, List[Orientation3D]]],
    floor_area: float,
    container_lz: float,
    container_volume: float,
) -> float:
    """计算立柱锁定件（must_be_on_floor 且 !allow_stacking_on_top）的真实可达地板上界。"""
    if container_volume <= _EPS or floor_area <= _EPS:
        return 0.0
    columns: List[Tuple[float, float, str]] = []
    for sku, fit_oris in feasible_entries:
        stk = sku.stacking_policy
        if not (stk.must_be_on_floor and not stk.allow_stacking_on_top):
            continue
        best_ori = min(fit_oris, key=lambda o: (o.dx * o.dy, -o.dz))
        unit_area = float(best_ori.dx * best_ori.dy)
        height = min(float(best_ori.dz), container_lz)
        columns.append((height, unit_area * int(sku.quantity.required), sku.sku_id))

    if not columns:
        return 100.0

    total_col_area = sum(c[1] for c in columns)
    if total_col_area <= floor_area + _EPS:
        dead_vol = sum(area * max(0.0, container_lz - h) for h, area, _ in columns)
        return min(100.0, 100.0 * max(0.0, container_volume - dead_vol) / container_volume)

    # 超出柜底面积：按高度从高到低截断至 floor_area，扣减对应上方垂直死空间
    columns.sort(key=lambda c: (-c[0], c[2]))
    rem_area = floor_area
    dead_vol = 0.0
    for height, area, _ in columns:
        if rem_area <= _EPS:
            break
        used_area = min(area, rem_area)
        dead_vol += used_area * max(0.0, container_lz - height)
        rem_area -= used_area
    return min(100.0, 100.0 * max(0.0, container_volume - dead_vol) / container_volume)


def _select_binding(
    ub_util_pct: float,
    volume_ub_pct: float,
    weight_ub_pct: float,
    floor_ub_pct: float,
    orient_ub_pct: float,
    raw_volume_ub_pct: float,
    has_infeasible_orient: bool,
    total_cargo_volume: float,
    feasible_cargo_volume: float,
) -> BindingType:
    """根据四维上界与截断关系确定最紧瓶颈标签。"""
    if total_cargo_volume > _EPS and feasible_cargo_volume <= _EPS:
        return "orient"
    if weight_ub_pct <= ub_util_pct + _EPS and weight_ub_pct < volume_ub_pct - _EPS:
        return "weight"
    if floor_ub_pct <= ub_util_pct + _EPS and floor_ub_pct < volume_ub_pct - _EPS:
        return "floor"
    if (
        has_infeasible_orient
        and orient_ub_pct <= ub_util_pct + _EPS
        and orient_ub_pct < raw_volume_ub_pct - _EPS
    ):
        return "orient"
    return "volume"


def compute_bounds(
    container_spec: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
) -> Bounds:
    """计算单柜装柜实例的四维物理松弛紧上界（纯函数、确定性、无副作用）。"""
    lx, ly, lz = float(container_spec.Lx), float(container_spec.Ly), float(container_spec.Lz)
    container_volume = lx * ly * lz
    floor_area = lx * ly
    eff_lz = max(0.0, lz - max(0.0, float(container_spec.top_forklift_clearance_m)))
    if container_volume <= _EPS:
        return Bounds(0.0, "volume", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    total_cargo_volume = 0.0
    feasible_cargo_volume = 0.0
    has_infeasible_orient = False
    feasible_entries: List[Tuple[CargoSKU, List[Orientation3D]]] = []

    for sku in cargo_skus:
        qty = int(sku.quantity.required)
        if qty <= 0:
            continue
        sku_vol = float(sku.box.volume) * qty
        total_cargo_volume += sku_vol
        fit_oris = _collect_fit_orientations(sku, lx, ly, eff_lz)
        if fit_oris:
            feasible_cargo_volume += sku_vol
            feasible_entries.append((sku, fit_oris))
        else:
            has_infeasible_orient = True

    raw_volume_ub_pct = min(100.0, 100.0 * total_cargo_volume / container_volume)
    orient_ub_pct = min(100.0, 100.0 * feasible_cargo_volume / container_volume)
    volume_ub_pct = orient_ub_pct
    weight_ub_pct = _compute_weight_ub_pct(
        feasible_entries, float(container_spec.max_payload_kg), container_volume
    )
    floor_ub_pct = _compute_floor_ub_pct(
        feasible_entries, floor_area, lz, container_volume
    )
    ub_util_pct = min(100.0, volume_ub_pct, weight_ub_pct, floor_ub_pct, orient_ub_pct)
    binding = _select_binding(
        ub_util_pct, volume_ub_pct, weight_ub_pct, floor_ub_pct, orient_ub_pct,
        raw_volume_ub_pct, has_infeasible_orient, total_cargo_volume, feasible_cargo_volume,
    )
    return Bounds(
        ub_util_pct=round(ub_util_pct, 4),
        binding=binding,
        volume_ub_pct=round(volume_ub_pct, 4),
        weight_ub_pct=round(weight_ub_pct, 4),
        floor_ub_pct=round(floor_ub_pct, 4),
        orient_ub_pct=round(orient_ub_pct, 4),
        feasible_cargo_volume=round(feasible_cargo_volume, 6),
        container_volume=round(container_volume, 6),
    )
