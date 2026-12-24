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
    has_fragile: bool = False; has_heavy: bool = False; min_unit_weight_kg: float = 0.0


def _is_floor_only_sku(sku: CargoSKU) -> bool:
    return bool(sku.stacking_policy.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY)


def _is_fragile_sku(sku: CargoSKU) -> bool:
    return bool(
        sku.cargo_class == CargoClass.FRAGILE
        or (sku.cargo_profile is not None and sku.cargo_profile.handling_policy.fragile)
        or CargoClass.HEAVY in sku.stacking_policy.forbidden_above_categories
    )


def _sku_bulge_xy(sku: CargoSKU) -> float:
    return max(0.0, float(sku.cargo_profile.geometry_policy.bulge_xy_m)) if sku.cargo_profile is not None else 0.0


def is_top_cap_sku(sku: CargoSKU) -> bool:
    """判定某 SKU 是否属于“宜置顶收顶、不宜过早铺底”的弱顶叠/易碎/单层货物。"""
    if _is_floor_only_sku(sku):
        return False
    stk = sku.stacking_policy
    if not stk.allow_stacking_on_top or _is_fragile_sku(sku):
        return True
    if stk.max_stack_layers is not None and int(stk.max_stack_layers) <= 1:
        return True
    return stk.max_bearing_kg is not None and sku.weight_kg > 1e-6 and stk.max_bearing_kg < sku.weight_kg * 1.5


def _defer_floor_cap(sku: CargoSKU, is_cap: bool) -> bool:
    """判定该 top_cap SKU 是否应延后铺底：重型可叠易碎件(>=12kg)若赶离地板会与重不压轻死锁。"""
    if not is_cap:
        return False
    stk = sku.stacking_policy
    if not stk.allow_stacking_on_top:
        return True
    if stk.max_stack_layers is not None and int(stk.max_stack_layers) <= 1:
        return True
    return sku.weight_kg < 12.0


_is_top_cap_sku = is_top_cap_sku  # 兼容 floor_first.py 等既有引用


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
    if not stk.allow_stacking_on_top: max_nz = 1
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
    bulge = _sku_bulge_xy(sku)
    sx, sy = dx + bulge, dy + bulge
    items = tuple(BlockItemSpec(sku.sku_id, ori, ix * sx, iy * sy, iz * dz, ctx) for iz in range(nz) for ix in range(nx) for iy in range(ny))
    cnt = nx * ny * nz
    bdx, bdy, bdz = nx * dx + max(0, nx - 1) * bulge, ny * dy + max(0, ny - 1) * bulge, nz * dz
    stk, rem_bear = sku.stacking_policy, None
    if not is_top_cap and not _is_floor_only_sku(sku):
        caps = []
        if stk.max_bearing_kg is not None: caps.append(max(0.0, float(stk.max_bearing_kg) - (nz - 1) * sku.weight_kg) * nx * ny)
        if stk.max_pressure_kg_m2 is not None: caps.append(max(0.0, float(stk.max_pressure_kg_m2) * dx * dy - (nz - 1) * sku.weight_kg) * nx * ny)
        rem_bear = min(caps) if caps else None
    item_vol = dx * dy * dz * cnt
    bbox_vol = max(bdx * bdy * bdz, 1e-9)
    fill_ratio = min(1.0, item_vol / bbox_vol) if bulge > 1e-9 else 1.0
    return CandidateBlock(
        bdx, bdy, bdz, items, ((sku.sku_id, cnt),), item_vol, fill_ratio,
        not sku.quantity.is_elastic, sku.weight_kg * cnt, False, (2.0 * dx >= 1.5 * dz - _EPS),
        is_top_cap, has_starved, int(sku.unload_stop) if sku.unload_stop is not None else 0,
        _is_floor_only_sku(sku), rem_bear, float(sku.weight_kg), ((0.0, 0.0, 0.0, bdx, bdy, bdz),),
        _is_fragile_sku(sku), sku.cargo_class == CargoClass.HEAVY, float(sku.weight_kg),
    )


def _merge_two_blocks(
    b1: CandidateBlock, b2: CandidateBlock, axis: str,
    remaining: Dict[str, int], rem_payload: float, ems: EMS,
    min_fill_xy: float = 0.85,
) -> Optional[CandidateBlock]:
    """约束内生复合块合并：严格保证同站 LIFO、同类别、底层支撑 >= 0.70、承重与重不压轻合法。"""
    if b1.stop_key != b2.stop_key or b1.total_weight + b2.total_weight > rem_payload + 1e-6:
        return None
    if axis == "z":
        if b1.is_top_cap or b1.is_floor_only or b2.is_floor_only: return None
        if b1.has_fragile and (b2.has_heavy or (b1.min_unit_weight_kg > 1e-6 and b2.unit_weight_kg > b1.min_unit_weight_kg * 1.4)): return None
        if b2.unit_weight_kg >= 12.0 and b1.unit_weight_kg > 1e-6 and b2.unit_weight_kg > b1.unit_weight_kg * 1.4: return None
        if b1.top_bearing_kg is not None and b2.total_weight > b1.top_bearing_kg + 1e-4: return None
        if (min(b1.dx, b2.dx) * min(b1.dy, b2.dy)) / max(b2.dx * b2.dy, 1e-9) < 0.70 - 1e-4: return None
        # 逐箱校验 b2 贴合顶面层的每个子箱在 b1 实顶面上的真实支撑比例 >= 70%，防局部边缘悬空
        top_rects = [
            (it.local_x, it.local_y, it.local_x + it.orientation.dx, it.local_y + it.orientation.dy)
            for it in b1.items
            if abs(it.local_z + it.orientation.dz - b1.dz) <= 1e-3
        ]
        if not top_rects:
            return None
        for it in b2.items:
            if it.local_z > 1e-3:
                continue
            ix0, iy0 = it.local_x, it.local_y
            ix1, iy1 = ix0 + it.orientation.dx, iy0 + it.orientation.dy
            sup_area = sum(
                max(0.0, min(ix1, tx1) - max(ix0, tx0)) * max(0.0, min(iy1, ty1) - max(iy0, ty0))
                for tx0, ty0, tx1, ty1 in top_rects
            )
            if sup_area / max(it.orientation.dx * it.orientation.dy, 1e-9) < 0.70 - 1e-4:
                return None
        cdx, cdy, cdz, ox, oy, oz, min_fill = max(b1.dx, b2.dx), max(b1.dy, b2.dy), b1.dz + b2.dz, 0.0, 0.0, b1.dz, max(0.85, min_fill_xy)
    else:
        if b1.is_top_cap != b2.is_top_cap or b1.is_floor_only != b2.is_floor_only: return None
        if abs(b1.dz - b2.dz) > max(0.06, 0.12 * max(b1.dz, b2.dz)): return None
        cdx, cdy, cdz, ox, oy, oz = (
            (max(b1.dx, b2.dx), b1.dy + b2.dy, max(b1.dz, b2.dz), 0.0, b1.dy, 0.0) if axis == "y"
            else (b1.dx + b2.dx, max(b1.dy, b2.dy), max(b1.dz, b2.dz), b1.dx, 0.0, 0.0)
        )
        min_fill = min_fill_xy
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
    min_w_vals = [w for w in (b1.min_unit_weight_kg or b1.unit_weight_kg, b2.min_unit_weight_kg or b2.unit_weight_kg) if w > 0.0]
    return CandidateBlock(
        cdx, cdy, cdz, merged, tuple(sorted(counts.items())), total_vol, total_vol / bbox_vol,
        b1.has_rigid or b2.has_rigid, b1.total_weight + b2.total_weight, True,
        b1.tipping_safe and b2.tipping_safe, b1.is_top_cap or b2.is_top_cap,
        b1.has_starved or b2.has_starved, b1.stop_key, b1.is_floor_only or b2.is_floor_only,
        None, max(b1.unit_weight_kg, b2.unit_weight_kg), sboxes,
        b1.has_fragile or b2.has_fragile, b1.has_heavy or b2.has_heavy,
        min(min_w_vals) if min_w_vals else 0.0,
    )


def _score_dims(
    bdx: float, bdy: float, bdz: float, vol: float, fill: float,
    has_rigid: bool, safe: bool, is_top_cap: bool, has_starved: bool, stop_key: int,
    ems: EMS, rigid_rem: bool, has_base_rem: bool, has_multistop: bool, mode: str,
    min_cap_dz: float = 0.0, min_rem_dim: float = 0.0,
) -> Tuple:
    rig = 1 if (rigid_rem and has_rigid) else 0
    stop_pri = stop_key if has_multistop else 0
    cap_pri = (0 if is_top_cap else 1) if (ems.z0 <= 1e-3 and has_base_rem) else (1 if (ems.z0 > 1e-3 and is_top_cap) else 0)
    cap_room = 1 if (ems.z0 <= 1e-3 and not is_top_cap and min_cap_dz > 1e-3 and (ems.dz - bdz) >= min_cap_dz - _EPS) else 0
    starve_pri = 1 if (has_starved and not (ems.z0 <= 1e-3 and is_top_cap and has_base_rem)) else 0
    rem_y = ems.dy - bdy
    seam_factor = (1.0 - 0.35 * (rem_y / max(ems.dy, 1e-9))) if (min_rem_dim > 1e-4 and 1e-4 < rem_y < min_rem_dim - _EPS) else 1.0
    y_cover = bdy / max(ems.dy, 1e-9)
    # 横向成墙防劈厢：宽敞空间内若块宽不到截面 70% 且沿 X 拉得比宽更深，显著降权（避免切出纵向长槽）
    long_split_pen = 0.65 if (ems.dy >= 1.0 and y_cover < 0.70 and bdx > bdy * 1.15) else 1.0
    yz_fit, fill_sq = ((bdy * bdz) / max(ems.dy * ems.dz, 1e-9)) * seam_factor, fill * fill
    eff_vol = fill_sq * vol * seam_factor * long_split_pen
    if mode == "wall":
        # 强化横向全宽贴合（y_cover）优先，驱动同类 SKU 沿 Y 铺满成整堵横墙再沿 X 推进
        wall_fit = yz_fit * (0.60 + 0.40 * y_cover) * long_split_pen
        main = round(wall_fit * fill_sq * (0.65 + 0.35 * min(1.0, vol / max(ems.volume, 1e-9))), 5)
        return (rig, stop_pri, 1 if safe else 0, cap_pri, cap_room, starve_pri, main, round(eff_vol, 5))
    return (rig, stop_pri, 1 if safe else 0, cap_pri, cap_room, starve_pri, round(eff_vol, 5), round(yz_fit * fill_sq * long_split_pen, 4))


def _gen_same_sku_mixed_blocks(
    sku: CargoSKU, avail: int, oris: List[Tuple[Orientation3D, PlacementContext]],
    ems: EMS, is_cap: bool, starved: bool, min_fill: float = 0.85,
    *, container_lx: float = 0.0, strict_tipping: bool = False, door_open_stability: bool = False,
) -> List[CandidateBlock]:
    """同 SKU 0°/90° 混宽 + 多排深度同步块生成，消除单一排布导致的 Y 向死缝。"""
    if avail < 2 or len(oris) < 2: return []
    out, seen_dims = [], set()
    sk = int(sku.unload_stop) if sku.unload_stop is not None else 0
    for i, (o1, ctx1) in enumerate(oris):
        s1 = (2.0 * o1.dx >= 1.5 * o1.dz - _EPS)
        d1 = (not door_open_stability) and container_lx > 0.0 and (ems.x0 + o1.dx) >= container_lx - 0.04 - _EPS
        if strict_tipping and not s1 and ems.x1 >= container_lx - _EPS and not d1:
            continue
        for o2, ctx2 in oris[i + 1:]:
            s2 = (2.0 * o2.dx >= 1.5 * o2.dz - _EPS)
            d2 = (not door_open_stability) and container_lx > 0.0 and (ems.x0 + o2.dx) >= container_lx - 0.04 - _EPS
            if strict_tipping and not s2 and ems.x1 >= container_lx - _EPS and not d2:
                continue
            if abs(o1.dz - o2.dz) > 1e-4 or abs(o1.dy - o2.dy) <= 1e-3: continue
            nz_max = min(_max_layers_for_sku(sku, ems, o1), _max_layers_for_sku(sku, ems, o2))
            if nz_max <= 0: continue
            for tx in {o1.dx, o2.dx, min(ems.dx, o1.dx + o2.dx), min(ems.dx, 2.0 * o1.dx), min(ems.dx, 2.0 * o2.dx)}:
                kx1, kx2 = max(1, int((tx + _EPS) // o1.dx)), max(1, int((tx + _EPS) // o2.dx))
                if kx1 * o1.dx > ems.dx + _EPS or kx2 * o2.dx > ems.dx + _EPS: continue
                for n1 in range(1, min(int((ems.dy + _EPS) // o1.dy), avail // max(1, kx1)) + 1):
                    n2 = int((ems.dy - n1 * o1.dy + _EPS) // o2.dy)
                    if n2 <= 0: continue
                    cdx, cdy, cdz = max(kx1 * o1.dx, kx2 * o2.dx), n1 * o1.dy + n2 * o2.dy, nz_max * o1.dz
                    cnt = (kx1 * n1 + kx2 * n2) * nz_max
                    if cnt > avail or cdy > ems.dy + _EPS: continue
                    vol = cnt * o1.dx * o1.dy * o1.dz
                    fill = vol / max(cdx * cdy * cdz, 1e-9)
                    dkey = (round(cdx, 3), round(cdy, 3), round(cdz, 3), cnt)
                    if fill < min_fill or dkey in seen_dims: continue
                    seen_dims.add(dkey)
                    items = tuple(
                        [BlockItemSpec(sku.sku_id, o1, ix * o1.dx, iy * o1.dy, iz * o1.dz, ctx1) for iz in range(nz_max) for ix in range(kx1) for iy in range(n1)]
                        + [BlockItemSpec(sku.sku_id, o2, ix * o2.dx, n1 * o1.dy + iy * o2.dy, iz * o2.dz, ctx2) for iz in range(nz_max) for ix in range(kx2) for iy in range(n2)]
                    )
                    sboxes = ((0.0, 0.0, 0.0, kx1 * o1.dx, n1 * o1.dy, cdz), (0.0, n1 * o1.dy, 0.0, kx2 * o2.dx, cdy, cdz))
                    out.append(CandidateBlock(
                        cdx, cdy, cdz, items, ((sku.sku_id, cnt),), vol, fill, not sku.quantity.is_elastic, sku.weight_kg * cnt, True,
                        (2.0 * o1.dx >= 1.5 * o1.dz - _EPS) and (2.0 * o2.dx >= 1.5 * o2.dz - _EPS), is_cap, starved, sk,
                        _is_floor_only_sku(sku), None, float(sku.weight_kg), sboxes, _is_fragile_sku(sku),
                        sku.cargo_class == CargoClass.HEAVY, float(sku.weight_kg),
                    ))
                    if len(out) >= 6: return out
    return out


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
    door_open_stability: bool = False, min_composite_fill: float = 0.85,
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

    has_base_rem = any((not sku_map[sid].quantity.is_elastic or not rigid_rem) and not is_top_cap_sku(sku_map[sid]) for sid in active)
    cap_dzs = [sku_map[sid].box.z for sid in active if is_top_cap_sku(sku_map[sid])]
    min_cap_dz = min(cap_dzs) if cap_dzs else 0.0
    min_rem_dim = min(min(sku_map[sid].box.x, sku_map[sid].box.y, sku_map[sid].box.z) for sid in active)
    has_multistop = len({int(sku_map[sid].unload_stop) for sid in active if sku_map[sid].unload_stop is not None}) >= 2
    active.sort(key=lambda sid: (0 if (rigid_rem and not sku_map[sid].quantity.is_elastic) else 1, -int(sku_map[sid].unload_stop or 0), -sku_map[sid].box.volume, sid))

    proto: List[Tuple[Tuple, CargoSKU, Orientation3D, PlacementContext, int, int, int, bool, bool]] = []
    mixed_same_sku: List[CandidateBlock] = []
    ems_max, low_hetero = max(ems.dx, ems.dy, ems.dz) + _EPS, len(active) <= 10
    for sid in active:
        sku = sku_map[sid]
        if min(sku.box.x, sku.box.y, sku.box.z) > ems_max or not _sku_allowed_in_ems(sku, ems, container): continue
        qty = items_remaining[sid]
        avail = min(qty, int((rem_payload + 1e-6) // sku.weight_kg)) if sku.weight_kg > 1e-6 else qty
        if avail <= 0: continue
        has_rig, is_cap = not sku.quantity.is_elastic, is_top_cap_sku(sku)
        defer_cap = _defer_floor_cap(sku, is_cap)
        starved = bool(has_rig and placed_counts is not None and placed_counts.get(sid, 0) == 0)
        sk = int(sku.unload_stop) if sku.unload_stop is not None else 0
        is_thin = min(sku.box.x, sku.box.y, sku.box.z) / max(sku.box.x, sku.box.y, sku.box.z, 1e-9) < 0.30
        legal_oris = [
            (ori, ctx) for ori, ctx in get_legal_orientations(sku, ems, container)
            if ori.dx <= ems.dx + _EPS and ori.dy <= ems.dy + _EPS and ori.dz <= ems.dz + _EPS
        ]
        bulge = _sku_bulge_xy(sku)
        if enable_composite and not single_box_only and bulge <= 1e-9 and ems.volume >= 0.02 * container.volume and len(mixed_same_sku) < 12:
            mixed_same_sku.extend(_gen_same_sku_mixed_blocks(
                sku, avail, legal_oris, ems, is_cap, starved, min_fill=min_composite_fill,
                container_lx=container.Lx, strict_tipping=strict_tipping, door_open_stability=door_open_stability,
            ))
        for ori, ctx in legal_oris:
            safe = (2.0 * ori.dx >= 1.5 * ori.dz - _EPS)
            has_front_wall = ems.x1 < container.Lx - _EPS
            door_exempt = (not door_open_stability) and (ems.x0 + ori.dx) >= container.Lx - 0.04 - _EPS
            if strict_tipping and not safe and not has_front_wall and not door_exempt:
                continue
            mx = int((ems.dx + _EPS) // (ori.dx + bulge)) if bulge > 1e-9 else int((ems.dx + _EPS) // ori.dx)
            my = int((ems.dy + _EPS) // (ori.dy + bulge)) if bulge > 1e-9 else int((ems.dy + _EPS) // ori.dy)
            mz = _max_layers_for_sku(sku, ems, ori)
            if mx <= 0 or my <= 0 or mz <= 0: continue
            shapes = {(1, 1, 1)} if single_box_only else set()
            if not single_box_only:
                wide_ems = (my >= 3 and ems.dy >= container.Ly * 0.45)
                ny_w = min(my, avail); nz_w = min(mz, max(1, avail // ny_w))
                # 优先生成横向整宽墙（1排/2排/多排整宽横段）；非满宽块在宽敞主空间内禁止沿 X 拉深劈厢
                shapes.add((1, ny_w, nz_w))
                if not wide_ems or ny_w >= max(1, my - 1):
                    nx_full = max(1, min(mx, avail // (ny_w * nz_w)))
                    shapes.update({(min(2, nx_full), ny_w, nz_w), (nx_full, ny_w, nz_w)})
                nz_c = min(mz, avail); ny_c = min(my, max(1, avail // nz_c))
                shapes.add((1, ny_c, nz_c))
                if not wide_ems or ny_c >= max(1, my - 1):
                    shapes.add((max(1, min(mx, avail // (ny_c * nz_c))), ny_c, nz_c))
                if my <= 2 or ems.dy < container.Ly * 0.45:
                    nx_s = min(mx, avail); shapes.add((nx_s, 1, min(mz, max(1, avail // nx_s))))
                elif mx >= 2:
                    nx_s = min(mx, 2, avail); shapes.add((nx_s, 1, min(mz, max(1, avail // nx_s))))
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
                    key = _score_dims(bdx, bdy, bdz, bdx * bdy * bdz, 1.0, has_rig, safe, defer_cap, starved, sk, ems, rigid_rem, has_base_rem, has_multistop, rank_mode, min_cap_dz, min_rem_dim)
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
                    cb = _merge_two_blocks(b1, b2, axis, items_remaining, rem_payload, ems, min_fill_xy=min_composite_fill)
                    if cb is not None: composites.append(cb)
        if ems.z0 <= 1e-3:
            bases = [b for b in base_pool if not b.is_top_cap and not b.is_floor_only][:4]
            tops = [b for b in base_pool if b.is_top_cap or b.dz < ems.dz * 0.65][:5]
            for b1 in bases:
                for b2 in tops:
                    cb = _merge_two_blocks(b1, b2, "z", items_remaining, rem_payload, ems, min_fill_xy=min_composite_fill)
                    if cb is not None: composites.append(cb)

    all_blocks = homo + composites + mixed_same_sku
    all_blocks.sort(key=lambda b: _score_dims(b.dx, b.dy, b.dz, b.volume, b.fill_ratio, b.has_rigid, b.tipping_safe, b.is_top_cap, b.has_starved, b.stop_key, ems, rigid_rem, has_base_rem, has_multistop, rank_mode, min_cap_dz, min_rem_dim), reverse=True)
    limit = max(1, max_blocks)
    return _select_diverse(all_blocks, limit) if diverse else all_blocks[:limit]
