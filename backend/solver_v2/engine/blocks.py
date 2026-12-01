"""
通用 3D 规整块生成器（P2：硬性刚性优先 + 防饥饿 + 禁顶叠置顶 + 多站顺序 + 复合双块）。

用途：
- 给定当前剩余货物库存与候选极大空闲空间 EMS，生成严格遵守朝向与堆叠硬约束的
  3D 规整候选块（同质长方体块 + 高填充率同高度复合双块 + 单箱精填）；
- P2 通用增强：硬性过滤弹性件防倒挂、首件防饥饿优先、Top-Cap 底层降权与顶面置顶、
  多站 unload_stop 降序优先。

输入/输出：
- 输入：items_remaining, ems, container, placed_items, sku_map, max_blocks 等
- 输出：按硬性优先级与有效填充体积排序的 List[CandidateBlock]

被谁调用：
- backend/solver_v2/engine/construct.py、lns.py、tests/test_p1_v2_engine.py、tests/test_p2_lns_router.py
"""
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import (
    CargoClass, CargoSKU, ContainerSpec, Orientation3D, Placement, PlacementContext, ZoneType,
)
from backend.solver_v2.engine.ems import EMS

_EPS = 1e-5


class BlockItemSpec(NamedTuple):
    """候选块内单个箱体的相对落位规格。"""

    sku_id: str; orientation: Orientation3D
    local_x: float; local_y: float; local_z: float; context: PlacementContext


class CandidateBlock(NamedTuple):
    """3D 规整候选块（同质块或复合双块）。"""

    dx: float; dy: float; dz: float
    items: Tuple[BlockItemSpec, ...]; sku_counts: Tuple[Tuple[str, int], ...]
    volume: float; fill_ratio: float; has_rigid: bool; total_weight: float
    is_composite: bool = False; tipping_safe: bool = True
    is_top_cap: bool = False; has_starved: bool = False; stop_key: int = 0


def _is_top_cap_sku(sku: CargoSKU) -> bool:
    """判定货物是否为不宜过早铺底的禁顶叠/易碎/低承重件。"""
    stk = sku.stacking_policy
    if stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY:
        return False
    if not stk.allow_stacking_on_top or sku.cargo_class == CargoClass.FRAGILE:
        return True
    return stk.max_bearing_kg is not None and sku.weight_kg > 1e-6 and stk.max_bearing_kg < sku.weight_kg * 1.5


def get_legal_orientations(sku: CargoSKU, ems: EMS, container: ContainerSpec) -> List[Tuple[Orientation3D, PlacementContext]]:
    """严格依据 OrientationPolicy 返回当前 EMS 下合法的 (朝向, 上下文) 列表。"""
    results: List[Tuple[Orientation3D, PlacementContext]] = []
    seen, op = set(), sku.orientation_policy

    def _collect(ctx: PlacementContext) -> None:
        for ori in op.get_legal_orientations(sku.box, ctx):
            if ori.is_flat and op.flat_only_on_top and ems.z0 <= 1e-3:
                continue
            key = (round(ori.dx, 4), round(ori.dy, 4), round(ori.dz, 4), ori.is_upright)
            if key not in seen:
                seen.add(key); results.append((ori, ctx))

    _collect(PlacementContext.MAIN_WALL)
    if ems.z0 > 1e-3 and op.allow_flat:
        _collect(PlacementContext.TOP_FILL)
    if ems.x0 >= container.Lx - container.door_zone_length_m - 1e-3:
        _collect(PlacementContext.DOOR_SEAL)
    results.sort(key=lambda pair: (0 if (2.0 * pair[0].dx >= 1.5 * pair[0].dz - _EPS) else 1, -pair[0].dx))
    return results


def _sku_allowed_in_ems(sku: CargoSKU, ems: EMS, container: ContainerSpec) -> bool:
    """快速前置过滤：落地约束、人工举高上限与分区约束。"""
    if ems.z0 > 1e-3 and (sku.stacking_policy.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY):
        return False
    if sku.cargo_profile is not None:
        max_lift = sku.cargo_profile.handling_policy.max_manual_lift_z_m
        if max_lift is not None and ems.z0 > max_lift + 1e-4:
            return False
        if ZoneType.DOOR in sku.cargo_profile.zone_policy.forbidden and ems.x0 >= container.Lx - container.door_zone_length_m - 1e-3:
            return False
    return not (sku.target_zone == ZoneType.REAR and ems.x0 > container.Lx * 0.55)


def _max_layers_for_sku(sku: CargoSKU, ems: EMS, dz: float) -> int:
    """计算某 SKU 在当前 EMS 内允许的最大堆叠层数。"""
    max_nz = int((ems.dz + _EPS) // dz)
    if max_nz <= 0:
        return 0
    stk = sku.stacking_policy
    if stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY:
        return 1 if ems.z0 <= 1e-3 else 0
    if not stk.allow_stacking_on_top or sku.cargo_class == CargoClass.FRAGILE:
        max_nz = 1
    if stk.max_stack_layers is not None:
        max_nz = min(max_nz, max(1, int(stk.max_stack_layers)))
    if stk.max_bearing_kg is not None and sku.weight_kg > 1e-6:
        max_nz = min(max_nz, 1 + int((stk.max_bearing_kg + 1e-6) // sku.weight_kg))
    if sku.cargo_profile is not None and sku.cargo_profile.handling_policy.max_manual_lift_z_m is not None:
        max_nz = min(max_nz, max(0, int((sku.cargo_profile.handling_policy.max_manual_lift_z_m - ems.z0 + 1e-4) // dz) + 1))
    return max_nz


def _materialize_homo(
    sku: CargoSKU, ori: Orientation3D, ctx: PlacementContext,
    nx: int, ny: int, nz: int, is_top_cap: bool, has_starved: bool,
) -> CandidateBlock:
    """延迟展开同质 3D 规整块的箱体列表（按自底向上、由内向外顺序）。"""
    dx, dy, dz = ori.dx, ori.dy, ori.dz
    items = tuple(BlockItemSpec(sku.sku_id, ori, ix * dx, iy * dy, iz * dz, ctx) for iz in range(nz) for ix in range(nx) for iy in range(ny))
    cnt = nx * ny * nz
    bdx, bdy, bdz = nx * dx, ny * dy, nz * dz
    return CandidateBlock(
        bdx, bdy, bdz, items, ((sku.sku_id, cnt),), bdx * bdy * bdz, 1.0,
        not sku.quantity.is_elastic, sku.weight_kg * cnt, False, (2.0 * dx >= 1.5 * dz - _EPS),
        is_top_cap, has_starved, int(sku.unload_stop) if sku.unload_stop is not None else 0,
    )


def _merge_two_blocks(b1: CandidateBlock, b2: CandidateBlock, axis: str, remaining: Dict[str, int], rem_payload: float) -> Optional[CandidateBlock]:
    """沿 Y 或 X 方向拼接两个同高度规整块，要求组合填充率 >= 0.85 且站号一致。"""
    if b1.stop_key != b2.stop_key or b1.total_weight + b2.total_weight > rem_payload + 1e-6:
        return None
    counts: Dict[str, int] = dict(b1.sku_counts)
    for sid, c in b2.sku_counts:
        counts[sid] = counts.get(sid, 0) + c
        if counts[sid] > remaining.get(sid, 0):
            return None
    if axis == "y":
        cdx, cdy, cdz, ox, oy = max(b1.dx, b2.dx), b1.dy + b2.dy, max(b1.dz, b2.dz), 0.0, b1.dy
    else:
        cdx, cdy, cdz, ox, oy = b1.dx + b2.dx, max(b1.dy, b2.dy), max(b1.dz, b2.dz), b1.dx, 0.0
    bbox_vol, total_vol = cdx * cdy * cdz, b1.volume + b2.volume
    if bbox_vol <= 1e-9 or (total_vol / bbox_vol) < 0.85:
        return None
    shifted = tuple(BlockItemSpec(it.sku_id, it.orientation, it.local_x + ox, it.local_y + oy, it.local_z, it.context) for it in b2.items)
    merged = tuple(sorted(b1.items + shifted, key=lambda it: (round(it.local_z, 4), round(it.local_x, 4), round(it.local_y, 4))))
    return CandidateBlock(
        cdx, cdy, cdz, merged, tuple(sorted(counts.items())), total_vol, total_vol / bbox_vol,
        b1.has_rigid or b2.has_rigid, b1.total_weight + b2.total_weight, True,
        b1.tipping_safe and b2.tipping_safe, b1.is_top_cap or b2.is_top_cap,
        b1.has_starved or b2.has_starved, b1.stop_key,
    )


def _score_dims(
    bdx: float, bdy: float, bdz: float, vol: float, fill: float,
    has_rigid: bool, safe: bool, is_top_cap: bool, has_starved: bool, stop_key: int,
    ems: EMS, rigid_rem: bool, has_base_rem: bool, has_multistop: bool, mode: str,
    min_cap_dz: float = 0.0,
) -> Tuple:
    """通用块评分键：刚性优先 → 多站降序 → 顶帽置顶与预留顶空 → 防饥饿 → 空间贴合与体积。"""
    rig = 1 if (rigid_rem and has_rigid) else 0
    stop_pri = stop_key if has_multistop else 0
    cap_pri = (0 if is_top_cap else 1) if (ems.z0 <= 1e-3 and has_base_rem) else (1 if (ems.z0 > 1e-3 and is_top_cap) else 0)
    # 底层有顶帽件待置顶时，若底座块能为顶帽留出足够净空，优先保留顶帽收顶通道
    cap_room = 1 if (ems.z0 <= 1e-3 and not is_top_cap and min_cap_dz > 1e-3 and (ems.dz - bdz) >= min_cap_dz - _EPS) else 0
    starve_pri = 1 if (has_starved and not (ems.z0 <= 1e-3 and is_top_cap and has_base_rem)) else 0
    yz_fit, eff_vol = (bdy * bdz) / max(ems.dy * ems.dz, 1e-9), fill * vol
    if mode == "wall":
        main = round(yz_fit * fill * (0.6 + 0.4 * min(1.0, vol / max(ems.volume, 1e-9))), 5)
        return (rig, stop_pri, cap_pri, cap_room, starve_pri, main, round(eff_vol, 5), 1 if safe else 0)
    return (rig, stop_pri, cap_pri, cap_room, starve_pri, round(eff_vol, 5), round(yz_fit, 4), 1 if safe else 0)


def gen_blocks(
    items_remaining: Dict[str, int], ems: EMS, container: ContainerSpec, placed_items: Sequence[Placement],
    sku_map: Optional[Dict[str, CargoSKU]] = None, max_blocks: int = 24, *,
    used_weight: Optional[float] = None, rank_mode: str = "volume", enable_composite: bool = True,
    allow_elastic: bool = True, placed_counts: Optional[Dict[str, int]] = None, single_box_only: bool = False,
) -> List[CandidateBlock]:
    """通用 3D 规整块生成主入口（同质块 + 同高度复合双块 + 单箱精填）。"""
    if not sku_map or not items_remaining:
        return []
    w_used = float(used_weight) if used_weight is not None else sum(p.weight_kg for p in placed_items)
    rem_payload = max(0.0, float(container.max_payload_kg) - w_used)
    if rem_payload <= 1e-6:
        return []

    active = [sid for sid, qty in items_remaining.items() if qty > 0 and sid in sku_map]
    if not active:
        return []
    rigid_rem = any(not sku_map[sid].quantity.is_elastic for sid in active)
    if rigid_rem and not allow_elastic:
        active = [sid for sid in active if not sku_map[sid].quantity.is_elastic]
        if not active:
            return []

    has_base_rem = any((not sku_map[sid].quantity.is_elastic or not rigid_rem) and not _is_top_cap_sku(sku_map[sid]) for sid in active)
    cap_dzs = [sku_map[sid].box.z for sid in active if _is_top_cap_sku(sku_map[sid])]
    min_cap_dz = min(cap_dzs) if cap_dzs else 0.0
    has_multistop = len({int(sku_map[sid].unload_stop) for sid in active if sku_map[sid].unload_stop is not None}) >= 2
    active.sort(key=lambda sid: (0 if (rigid_rem and not sku_map[sid].quantity.is_elastic) else 1, -int(sku_map[sid].unload_stop or 0), -sku_map[sid].box.volume, sid))

    proto: List[Tuple[Tuple, CargoSKU, Orientation3D, PlacementContext, int, int, int, bool, bool]] = []
    ems_max = max(ems.dx, ems.dy, ems.dz) + _EPS
    for sid in active:
        sku = sku_map[sid]
        if min(sku.box.x, sku.box.y, sku.box.z) > ems_max or not _sku_allowed_in_ems(sku, ems, container):
            continue
        qty = items_remaining[sid]
        avail = min(qty, int((rem_payload + 1e-6) // sku.weight_kg)) if sku.weight_kg > 1e-6 else qty
        if avail <= 0:
            continue
        has_rig, is_cap = not sku.quantity.is_elastic, _is_top_cap_sku(sku)
        starved = bool(has_rig and placed_counts is not None and placed_counts.get(sid, 0) == 0)
        sk = int(sku.unload_stop) if sku.unload_stop is not None else 0
        for ori, ctx in get_legal_orientations(sku, ems, container):
            if ori.dx > ems.dx + _EPS or ori.dy > ems.dy + _EPS or ori.dz > ems.dz + _EPS:
                continue
            mx, my, mz = int((ems.dx + _EPS) // ori.dx), int((ems.dy + _EPS) // ori.dy), _max_layers_for_sku(sku, ems, ori.dz)
            if mx <= 0 or my <= 0 or mz <= 0:
                continue
            safe = (2.0 * ori.dx >= 1.5 * ori.dz - _EPS)
            shapes = {(1, 1, 1)} if single_box_only else set()
            if not single_box_only:
                ny_w = min(my, avail); nz_w = min(mz, max(1, avail // ny_w))
                shapes.update({(1, ny_w, nz_w), (max(1, min(mx, avail // (ny_w * nz_w))), ny_w, nz_w)})
                nz_c = min(mz, avail); ny_c = min(my, max(1, avail // nz_c))
                shapes.update({(1, ny_c, nz_c), (max(1, min(mx, avail // (ny_c * nz_c))), ny_c, nz_c)})
                nx_s = min(mx, avail)
                shapes.add((nx_s, 1, min(mz, max(1, avail // nx_s))))
                if ems.z0 <= 1e-3 and min_cap_dz > 1e-3 and not is_cap and mz >= 2:
                    nz_fit = int((ems.dz - min_cap_dz + _EPS) // ori.dz)
                    for nz_r in {mz - 1, max(1, nz_fit)}:
                        if 1 <= nz_r < mz:
                            ny_r = min(my, max(1, avail // nz_r))
                            shapes.update({(1, ny_r, nz_r), (max(1, min(mx, avail // (ny_r * nz_r))), ny_r, nz_r)})
            for nx, ny, nz in shapes:
                if nx > 0 and ny > 0 and nz > 0 and nx * ny * nz <= avail:
                    bdx, bdy, bdz = nx * ori.dx, ny * ori.dy, nz * ori.dz
                    key = _score_dims(bdx, bdy, bdz, bdx * bdy * bdz, 1.0, has_rig, safe, is_cap, starved, sk, ems, rigid_rem, has_base_rem, has_multistop, rank_mode, min_cap_dz)
                    proto.append((key, sku, ori, ctx, nx, ny, nz, is_cap, starved))

    if not proto:
        return []
    proto.sort(key=lambda t: t[0], reverse=True)
    homo = [_materialize_homo(sku, ori, ctx, nx, ny, nz, is_cap, starved) for _, sku, ori, ctx, nx, ny, nz, is_cap, starved in proto[: max(max_blocks, 10)]]

    composites: List[CandidateBlock] = []
    if enable_composite and not single_box_only and ems.volume >= 0.04 * container.volume:
        base_pool = homo[: min(7, len(homo))]
        for i, b1 in enumerate(base_pool):
            rem_dy, rem_dx = ems.dy - b1.dy, ems.dx - b1.dx
            for b2 in base_pool[i:]:
                if abs(b1.dz - b2.dz) > max(0.08, 0.15 * max(b1.dz, b2.dz)):
                    continue
                if rem_dy >= b2.dy - _EPS and b2.dx <= ems.dx + _EPS:
                    cb = _merge_two_blocks(b1, b2, "y", items_remaining, rem_payload)
                    if cb is not None and cb.dx <= ems.dx + _EPS and cb.dy <= ems.dy + _EPS:
                        composites.append(cb)
                if rem_dx >= b2.dx - _EPS and b2.dy <= ems.dy + _EPS:
                    cb = _merge_two_blocks(b1, b2, "x", items_remaining, rem_payload)
                    if cb is not None and cb.dx <= ems.dx + _EPS and cb.dy <= ems.dy + _EPS:
                        composites.append(cb)

    all_blocks = homo + composites
    all_blocks.sort(key=lambda b: _score_dims(b.dx, b.dy, b.dz, b.volume, b.fill_ratio, b.has_rigid, b.tipping_safe, b.is_top_cap, b.has_starved, b.stop_key, ems, rigid_rem, has_base_rem, has_multistop, rank_mode, min_cap_dz), reverse=True)
    return all_blocks[: max(1, max_blocks)]
