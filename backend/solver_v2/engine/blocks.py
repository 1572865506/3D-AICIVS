"""
通用 3D 约束内生复合块生成器（R3：硬约束内生 + 异构 XY/Z 复合块 + 自适应块池）。

用途：
- 在块生成阶段直接内置硬约束：同 unload_stop（LIFO）、同 Top-Cap/Floor-Only 类别、
  承重/压强/层数不超限、底层支撑率 >= 0.70、显示器竖放、重不压轻、抗倾覆安全因子，
  不合格的朝向与候选块根本不入池，彻底杜绝事后过滤导致搜索空间塌缩；
- 生成高填充同质块、异构 Y/X 拼接块与 Z 轴底座+顶帽垂直复合块，携带 sub_boxes，
  块池上限按活跃 SKU 数自适应调节，零硬编码。

输入/输出：
- 输入：items_remaining, ems, container, placed_items, sku_map, max_blocks 等
- 输出：按硬性优先级与有效填充体积排序的 List[CandidateBlock]

被谁调用：
- backend/solver_v2/engine/construct.py、id_beam.py、floor_first.py、lns.py 及测试套件
"""
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple
from backend.solver_v2.domain.models import (
    CargoClass, CargoSKU, ContainerSpec, Orientation3D, Placement, PlacementContext, ZoneType,
)
from backend.solver_v2.engine.ems import EMS

_EPS = 1e-5
_Box6 = Tuple[float, float, float, float, float, float]


class BlockItemSpec(NamedTuple):
    """候选块内单个箱体的相对落位规格。"""

    sku_id: str; orientation: Orientation3D
    local_x: float; local_y: float; local_z: float; context: PlacementContext


class CandidateBlock(NamedTuple):
    """3D 约束内生规整候选块（同质块或异构复合块）。"""

    dx: float; dy: float; dz: float
    items: Tuple[BlockItemSpec, ...]; sku_counts: Tuple[Tuple[str, int], ...]
    volume: float; fill_ratio: float; has_rigid: bool; total_weight: float
    is_composite: bool = False; tipping_safe: bool = True
    is_top_cap: bool = False; has_starved: bool = False; stop_key: int = 0
    is_floor_only: bool = False; top_bearing_kg: Optional[float] = None
    unit_weight_kg: float = 0.0; sub_boxes: Tuple[_Box6, ...] = ()


def _is_floor_only_sku(sku: CargoSKU) -> bool:
    return bool(sku.stacking_policy.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY)


def _is_top_cap_sku(sku: CargoSKU) -> bool:
    stk = sku.stacking_policy
    if _is_floor_only_sku(sku): return False
    if not stk.allow_stacking_on_top or sku.cargo_class == CargoClass.FRAGILE: return True
    return stk.max_bearing_kg is not None and sku.weight_kg > 1e-6 and stk.max_bearing_kg < sku.weight_kg * 1.5


def get_legal_orientations(sku: CargoSKU, ems: EMS, container: ContainerSpec) -> List[Tuple[Orientation3D, PlacementContext]]:
    """严格依据 OrientationPolicy 返回当前 EMS 下合法的 (朝向, 上下文) 列表（内生竖放约束）。"""
    results: List[Tuple[Orientation3D, PlacementContext]] = []
    seen, op = set(), sku.orientation_policy
    strict_up = bool(op.allow_upright and not op.allow_flat and not op.allow_side)
    if sku.cargo_profile is not None and sku.cargo_profile.handling_policy.keep_upright and not op.allow_flat and not op.allow_side:
        strict_up = True

    def _collect(ctx: PlacementContext) -> None:
        for ori in op.get_legal_orientations(sku.box, ctx):
            if (strict_up and not ori.is_upright) or (ori.is_flat and op.flat_only_on_top and ems.z0 <= 1e-3):
                continue
            key = (round(ori.dx, 4), round(ori.dy, 4), round(ori.dz, 4), ori.is_upright)
            if key not in seen:
                seen.add(key); results.append((ori, ctx))

    _collect(PlacementContext.MAIN_WALL)
    if ems.z0 > 1e-3 and op.allow_flat: _collect(PlacementContext.TOP_FILL)
    if ems.x0 >= container.Lx - container.door_zone_length_m - 1e-3: _collect(PlacementContext.DOOR_SEAL)
    results.sort(key=lambda pair: (0 if (2.0 * pair[0].dx >= 1.5 * pair[0].dz - _EPS) else 1, -pair[0].dx))
    return results


def _sku_allowed_in_ems(sku: CargoSKU, ems: EMS, container: ContainerSpec) -> bool:
    if ems.z0 > 1e-3 and _is_floor_only_sku(sku): return False
    if sku.cargo_profile is not None:
        max_lift = sku.cargo_profile.handling_policy.max_manual_lift_z_m
        if max_lift is not None and ems.z0 > max_lift + 1e-4: return False
        if ZoneType.DOOR in sku.cargo_profile.zone_policy.forbidden and ems.x0 >= container.Lx - container.door_zone_length_m - 1e-3:
            return False
    return not (sku.target_zone == ZoneType.REAR and ems.x0 > container.Lx * 0.55)


def _max_layers_for_sku(sku: CargoSKU, ems: EMS, ori: Orientation3D) -> int:
    """内生计算某 SKU 在当前 EMS 内严格合法的最大堆叠层数（含承重/压强/层数/举高）。"""
    dz = ori.dz
    max_nz = int((ems.dz + _EPS) // dz)
    if max_nz <= 0: return 0
    stk = sku.stacking_policy
    if _is_floor_only_sku(sku): return 1 if ems.z0 <= 1e-3 else 0
    if not stk.allow_stacking_on_top or sku.cargo_class == CargoClass.FRAGILE: max_nz = 1
    if stk.max_stack_layers is not None: max_nz = min(max_nz, max(1, int(stk.max_stack_layers)))
    if stk.max_bearing_kg is not None and sku.weight_kg > 1e-6:
        max_nz = min(max_nz, 1 + int((stk.max_bearing_kg + 1e-6) // sku.weight_kg))
    if stk.max_pressure_kg_m2 is not None and sku.weight_kg > 1e-6:
        max_nz = min(max_nz, 1 + int((stk.max_pressure_kg_m2 * max(ori.dx * ori.dy, 1e-6) + 1e-6) // sku.weight_kg))
    if sku.cargo_profile is not None and sku.cargo_profile.handling_policy.max_manual_lift_z_m is not None:
        max_nz = min(max_nz, max(0, int((sku.cargo_profile.handling_policy.max_manual_lift_z_m - ems.z0 + 1e-4) // dz) + 1))
    return max_nz


def _materialize_homo(
    sku: CargoSKU, ori: Orientation3D, ctx: PlacementContext,
    nx: int, ny: int, nz: int, is_top_cap: bool, has_starved: bool,
) -> CandidateBlock:
    dx, dy, dz = ori.dx, ori.dy, ori.dz
    items = tuple(BlockItemSpec(sku.sku_id, ori, ix * dx, iy * dy, iz * dz, ctx) for iz in range(nz) for ix in range(nx) for iy in range(ny))
    cnt, bdx, bdy, bdz = nx * ny * nz, nx * dx, ny * dy, nz * dz
    stk, rem_bear = sku.stacking_policy, None
    if not is_top_cap and not _is_floor_only_sku(sku):
        caps = []
        if stk.max_bearing_kg is not None: caps.append(max(0.0, float(stk.max_bearing_kg) - (nz - 1) * sku.weight_kg) * nx * ny)
        if stk.max_pressure_kg_m2 is not None: caps.append(max(0.0, float(stk.max_pressure_kg_m2) * dx * dy - (nz - 1) * sku.weight_kg) * nx * ny)
        rem_bear = min(caps) if caps else None
    return CandidateBlock(
        bdx, bdy, bdz, items, ((sku.sku_id, cnt),), bdx * bdy * bdz, 1.0,
        not sku.quantity.is_elastic, sku.weight_kg * cnt, False, (2.0 * dx >= 1.5 * dz - _EPS),
        is_top_cap, has_starved, int(sku.unload_stop) if sku.unload_stop is not None else 0,
        _is_floor_only_sku(sku), rem_bear, float(sku.weight_kg), ((0.0, 0.0, 0.0, bdx, bdy, bdz),),
    )


def _merge_two_blocks(
    b1: CandidateBlock, b2: CandidateBlock, axis: str,
    remaining: Dict[str, int], rem_payload: float, ems: EMS,
) -> Optional[CandidateBlock]:
    """约束内生复合块合并：严格保证同站 LIFO、同类别、底层支撑 >= 0.70、承重与重不压轻合法。"""
    if b1.stop_key != b2.stop_key or b1.total_weight + b2.total_weight > rem_payload + 1e-6:
        return None
    if axis == "z":
        if b1.is_top_cap or b1.is_floor_only or b2.is_floor_only: return None
        if b2.unit_weight_kg >= 12.0 and b1.unit_weight_kg > 1e-6 and b2.unit_weight_kg > b1.unit_weight_kg * 1.4: return None
        if b1.top_bearing_kg is not None and b2.total_weight > b1.top_bearing_kg + 1e-4: return None
        if (min(b1.dx, b2.dx) * min(b1.dy, b2.dy)) / max(b2.dx * b2.dy, 1e-9) < 0.70 - 1e-4: return None
        cdx, cdy, cdz, ox, oy, oz, min_fill = max(b1.dx, b2.dx), max(b1.dy, b2.dy), b1.dz + b2.dz, 0.0, 0.0, b1.dz, 0.86
    else:
        if b1.is_top_cap != b2.is_top_cap or b1.is_floor_only != b2.is_floor_only: return None
        if abs(b1.dz - b2.dz) > max(0.06, 0.12 * max(b1.dz, b2.dz)): return None
        cdx, cdy, cdz, ox, oy, oz = (
            (max(b1.dx, b2.dx), b1.dy + b2.dy, max(b1.dz, b2.dz), 0.0, b1.dy, 0.0) if axis == "y"
            else (b1.dx + b2.dx, max(b1.dy, b2.dy), max(b1.dz, b2.dz), b1.dx, 0.0, 0.0)
        )
        min_fill = 0.88
    if cdx > ems.dx + _EPS or cdy > ems.dy + _EPS or cdz > ems.dz + _EPS: return None
    counts: Dict[str, int] = dict(b1.sku_counts)
    for sid, c in b2.sku_counts:
        counts[sid] = counts.get(sid, 0) + c
        if counts[sid] > remaining.get(sid, 0): return None
    bbox_vol, total_vol = cdx * cdy * cdz, b1.volume + b2.volume
    if bbox_vol <= 1e-9 or (total_vol / bbox_vol) < min_fill: return None
    shifted = tuple(BlockItemSpec(it.sku_id, it.orientation, it.local_x + ox, it.local_y + oy, it.local_z + oz, it.context) for it in b2.items)
    merged = tuple(sorted(b1.items + shifted, key=lambda it: (round(it.local_z, 4), round(it.local_x, 4), round(it.local_y, 4))))
    sboxes = ((0.0, 0.0, 0.0, b1.dx, b1.dy, b1.dz), (ox, oy, oz, ox + b2.dx, oy + b2.dy, oz + b2.dz))
    return CandidateBlock(
        cdx, cdy, cdz, merged, tuple(sorted(counts.items())), total_vol, total_vol / bbox_vol,
        b1.has_rigid or b2.has_rigid, b1.total_weight + b2.total_weight, True,
        b1.tipping_safe and b2.tipping_safe, b1.is_top_cap or b2.is_top_cap,
        b1.has_starved or b2.has_starved, b1.stop_key, b1.is_floor_only or b2.is_floor_only,
        None, max(b1.unit_weight_kg, b2.unit_weight_kg), sboxes,
    )


def _score_dims(
    bdx: float, bdy: float, bdz: float, vol: float, fill: float,
    has_rigid: bool, safe: bool, is_top_cap: bool, has_starved: bool, stop_key: int,
    ems: EMS, rigid_rem: bool, has_base_rem: bool, has_multistop: bool, mode: str,
    min_cap_dz: float = 0.0,
) -> Tuple:
    rig = 1 if (rigid_rem and has_rigid) else 0
    stop_pri = stop_key if has_multistop else 0
    cap_pri = (0 if is_top_cap else 1) if (ems.z0 <= 1e-3 and has_base_rem) else (1 if (ems.z0 > 1e-3 and is_top_cap) else 0)
    cap_room = 1 if (ems.z0 <= 1e-3 and not is_top_cap and min_cap_dz > 1e-3 and (ems.dz - bdz) >= min_cap_dz - _EPS) else 0
    starve_pri = 1 if (has_starved and not (ems.z0 <= 1e-3 and is_top_cap and has_base_rem)) else 0
    yz_fit, fill_sq = (bdy * bdz) / max(ems.dy * ems.dz, 1e-9), fill * fill
    eff_vol = fill_sq * vol
    if mode == "wall":
        main = round(yz_fit * fill_sq * (0.65 + 0.35 * min(1.0, vol / max(ems.volume, 1e-9))), 5)
        return (rig, stop_pri, 1 if safe else 0, cap_pri, cap_room, starve_pri, main, round(eff_vol, 5))
    return (rig, stop_pri, 1 if safe else 0, cap_pri, cap_room, starve_pri, round(eff_vol, 5), round(yz_fit * fill_sq, 4))


def _select_diverse(blocks: List[CandidateBlock], limit: int) -> List[CandidateBlock]:
    if len(blocks) <= limit: return blocks
    chosen, seen, rest = [], set(), []
    for b in blocks:
        sig = (tuple(sid for sid, _ in b.sku_counts), round(b.dx, 2), round(b.dy, 2), round(b.dz, 2))
        if sig not in seen and len(chosen) < limit:
            seen.add(sig); chosen.append(b)
        else:
            rest.append(b)
    return chosen + rest[: max(0, limit - len(chosen))]


def gen_blocks(
    items_remaining: Dict[str, int], ems: EMS, container: ContainerSpec, placed_items: Sequence[Placement],
    sku_map: Optional[Dict[str, CargoSKU]] = None, max_blocks: int = 24, *,
    used_weight: Optional[float] = None, rank_mode: str = "volume", enable_composite: bool = True,
    allow_elastic: bool = True, placed_counts: Optional[Dict[str, int]] = None,
    single_box_only: bool = False, diverse: bool = False, strict_tipping: bool = False,
) -> List[CandidateBlock]:
    """通用 3D 约束内生块生成主入口（同质块 + 异构 XY/Z 复合块 + 自适应块池）。"""
    if not sku_map or not items_remaining: return []
    w_used = float(used_weight) if used_weight is not None else sum(p.weight_kg for p in placed_items)
    rem_payload = max(0.0, float(container.max_payload_kg) - w_used)
    if rem_payload <= 1e-6: return []
    active = [sid for sid, qty in items_remaining.items() if qty > 0 and sid in sku_map]
    if not active: return []
    rigid_rem = any(not sku_map[sid].quantity.is_elastic for sid in active)
    if rigid_rem and not allow_elastic:
        active = [sid for sid in active if not sku_map[sid].quantity.is_elastic]
        if not active: return []

    has_base_rem = any((not sku_map[sid].quantity.is_elastic or not rigid_rem) and not _is_top_cap_sku(sku_map[sid]) for sid in active)
    cap_dzs = [sku_map[sid].box.z for sid in active if _is_top_cap_sku(sku_map[sid])]
    min_cap_dz = min(cap_dzs) if cap_dzs else 0.0
    has_multistop = len({int(sku_map[sid].unload_stop) for sid in active if sku_map[sid].unload_stop is not None}) >= 2
    active.sort(key=lambda sid: (0 if (rigid_rem and not sku_map[sid].quantity.is_elastic) else 1, -int(sku_map[sid].unload_stop or 0), -sku_map[sid].box.volume, sid))

    proto: List[Tuple[Tuple, CargoSKU, Orientation3D, PlacementContext, int, int, int, bool, bool]] = []
    ems_max, low_hetero = max(ems.dx, ems.dy, ems.dz) + _EPS, len(active) <= 10
    for sid in active:
        sku = sku_map[sid]
        if min(sku.box.x, sku.box.y, sku.box.z) > ems_max or not _sku_allowed_in_ems(sku, ems, container): continue
        qty = items_remaining[sid]
        avail = min(qty, int((rem_payload + 1e-6) // sku.weight_kg)) if sku.weight_kg > 1e-6 else qty
        if avail <= 0: continue
        has_rig, is_cap = not sku.quantity.is_elastic, _is_top_cap_sku(sku)
        starved = bool(has_rig and placed_counts is not None and placed_counts.get(sid, 0) == 0)
        sk = int(sku.unload_stop) if sku.unload_stop is not None else 0
        is_thin = min(sku.box.x, sku.box.y, sku.box.z) / max(sku.box.x, sku.box.y, sku.box.z, 1e-9) < 0.30
        for ori, ctx in get_legal_orientations(sku, ems, container):
            if ori.dx > ems.dx + _EPS or ori.dy > ems.dy + _EPS or ori.dz > ems.dz + _EPS: continue
            safe = (2.0 * ori.dx >= 1.5 * ori.dz - _EPS)
            if strict_tipping and not safe and (ems.x0 + ori.dx) < container.Lx - 0.04 - _EPS:
                continue
            mx, my, mz = int((ems.dx + _EPS) // ori.dx), int((ems.dy + _EPS) // ori.dy), _max_layers_for_sku(sku, ems, ori)
            if mx <= 0 or my <= 0 or mz <= 0: continue
            shapes = {(1, 1, 1)} if single_box_only else set()
            if not single_box_only:
                ny_w = min(my, avail); nz_w = min(mz, max(1, avail // ny_w))
                shapes.update({(1, ny_w, nz_w), (max(1, min(mx, avail // (ny_w * nz_w))), ny_w, nz_w)})
                nz_c = min(mz, avail); ny_c = min(my, max(1, avail // nz_c))
                shapes.update({(1, ny_c, nz_c), (max(1, min(mx, avail // (ny_c * nz_c))), ny_c, nz_c)})
                nx_s = min(mx, avail); shapes.add((nx_s, 1, min(mz, max(1, avail // nx_s))))
                if is_thin and mx >= 2:
                    nx_t = min(mx, max(2, int(0.55 / max(ori.dx, 0.05)))); ny_t = min(my, max(1, avail // nx_t))
                    shapes.add((nx_t, ny_t, min(mz, max(1, avail // (nx_t * ny_t)))))
                if low_hetero and ny_w >= 2: shapes.add((1, ny_w - 1, min(mz, max(1, avail // (ny_w - 1)))))
                if low_hetero and mz >= 2: shapes.add((1, min(my, max(1, avail // (mz - 1))), mz - 1))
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

    if not proto: return []
    proto.sort(key=lambda t: t[0], reverse=True)
    adapt_cap = max(max_blocks, min(26, 10 + len(active)))
    homo = [_materialize_homo(sku, ori, ctx, nx, ny, nz, is_cap, starved) for _, sku, ori, ctx, nx, ny, nz, is_cap, starved in proto[:adapt_cap]]

    composites: List[CandidateBlock] = []
    if enable_composite and not single_box_only and ems.volume >= 0.03 * container.volume:
        pool_n = min(len(homo), max(6, min(11, 13 - len(active) // 5)))
        base_pool = _select_diverse(homo, pool_n)
        for i, b1 in enumerate(base_pool):
            for b2 in base_pool[i:]:
                for axis in ("y", "x"):
                    cb = _merge_two_blocks(b1, b2, axis, items_remaining, rem_payload, ems)
                    if cb is not None: composites.append(cb)
        if ems.z0 <= 1e-3:
            bases = [b for b in base_pool if not b.is_top_cap and not b.is_floor_only][:4]
            tops = [b for b in base_pool if b.is_top_cap or b.dz < ems.dz * 0.65][:5]
            for b1 in bases:
                for b2 in tops:
                    cb = _merge_two_blocks(b1, b2, "z", items_remaining, rem_payload, ems)
                    if cb is not None: composites.append(cb)

    all_blocks = homo + composites
    all_blocks.sort(key=lambda b: _score_dims(b.dx, b.dy, b.dz, b.volume, b.fill_ratio, b.has_rigid, b.tipping_safe, b.is_top_cap, b.has_starved, b.stop_key, ems, rigid_rem, has_base_rem, has_multistop, rank_mode, min_cap_dz), reverse=True)
    limit = max(1, max_blocks)
    return _select_diverse(all_blocks, limit) if diverse else all_blocks[:limit]
