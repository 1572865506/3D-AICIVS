"""
Stage 1 组托引擎（Box -> Pallet）：将原箱 SKU 组装为标准整托与虚拟托盘 SKU。

支持：自动适配最大托高（双层叠托/单层）、单品整托奇偶层 90° 交错、
重下轻上尾数混托、以及封装为标准虚拟 CargoSKU 零侵入接入 UnifiedSolver。
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import (
    BoxDim, CargoSKU, ContainerSpec, OrientationPolicy,
    PackingRole, QuantityPlan, StackingPolicy,
)
from backend.solver_v2.palletization.pallet_models import (
    BuiltPallet, LocalPalletPlacement, PalletSpec,
)

EPS = 1e-5
MIN_SUPPORT_RATIO = 0.70
Rect2D = Tuple[float, float, float, float]


def compute_effective_max_height(
    pallet_spec: PalletSpec, container_spec: Optional[ContainerSpec] = None, allow_double_stack: bool = True
) -> float:
    """计算单托有效最大毛高（含托盘底座高度）。"""
    max_h = pallet_spec.max_gross_height_m
    if container_spec is None:
        return round(max_h, 4)
    if allow_double_stack:
        double_cap = (container_spec.Lz - 0.10) / 2.0
        if double_cap > pallet_spec.base_height_m + 0.08:
            return round(min(max_h, double_cap), 4)
    return round(min(max_h, container_spec.Lz - 0.02), 4)


def _overlap_area(ax1: float, ay1: float, ax2: float, ay2: float, bx1: float, by1: float, bx2: float, by2: float) -> float:
    return max(0.0, min(ax2, bx2) - max(ax1, bx1)) * max(0.0, min(ay2, by2) - max(ay1, by1))


def _layer_support_ok(upper: Sequence[Rect2D], lower: Sequence[Rect2D]) -> bool:
    """校验上层所有矩形在下层矩形上的支撑面积占比均 >= MIN_SUPPORT_RATIO。"""
    for ux, uy, udx, udy in upper:
        area = udx * udy
        if area <= EPS:
            return False
        sup = sum(_overlap_area(ux, uy, ux + udx, uy + udy, lx, ly, lx + ldx, ly + ldy) for lx, ly, ldx, ldy in lower)
        if sup / area + 1e-6 < MIN_SUPPORT_RATIO:
            return False
    return True


def _grid_rects(nx: int, ny: int, dx: float, dy: float, eff_l: float, eff_w: float, centered: bool) -> List[Rect2D]:
    ox, oy = ((eff_l - nx * dx) * 0.5, (eff_w - ny * dy) * 0.5) if centered else (0.0, 0.0)
    return [(round(ox + ix * dx, 6), round(oy + iy * dy, 6), round(dx, 6), round(dy, 6)) for ix in range(nx) for iy in range(ny)]


def _choose_layer_plans(sku: CargoSKU, pallet_spec: PalletSpec) -> Tuple[List[Rect2D], Optional[List[Rect2D]], str, str]:
    """计算单品托偶数层与（可选的）90°交错奇数层平面排布。"""
    bx, by = sku.box.x, sku.box.y
    eff_l, eff_w = pallet_spec.effective_length_m, pallet_spec.effective_width_m
    nx0, ny0 = int(math.floor((eff_l + EPS) / bx)), int(math.floor((eff_w + EPS) / by))
    nx1, ny1 = int(math.floor((eff_l + EPS) / by)), int(math.floor((eff_w + EPS) / bx))
    if nx0 * ny0 == 0 and nx1 * ny1 == 0:
        return [], None, "UPRIGHT_NORMAL", "UPRIGHT_ROTATED"
    c0, c1 = (nx0, ny0, bx, by, "UPRIGHT_NORMAL"), (nx1, ny1, by, bx, "UPRIGHT_ROTATED")
    e_cfg, o_cfg = (c0, c1) if (nx0 * ny0 >= nx1 * ny1) else (c1, c0)
    even_rects = _grid_rects(e_cfg[0], e_cfg[1], e_cfg[2], e_cfg[3], eff_l, eff_w, False)
    odd_rects: Optional[List[Rect2D]] = None
    if abs(bx - by) > 1e-4 and o_cfg[0] * o_cfg[1] >= max(1, int(math.ceil(len(even_rects) * 0.75))):
        for centered in (False, True):
            ce = _grid_rects(e_cfg[0], e_cfg[1], e_cfg[2], e_cfg[3], eff_l, eff_w, centered)
            co = _grid_rects(o_cfg[0], o_cfg[1], o_cfg[2], o_cfg[3], eff_l, eff_w, centered)
            if _layer_support_ok(co, ce) and _layer_support_ok(ce, co):
                even_rects, odd_rects = ce, co
                break
    return even_rects, odd_rects, e_cfg[4], o_cfg[4]


def _finalize_pallet(
    pallet_id: str, pallet_spec: PalletSpec, locals_: List[LocalPalletPlacement],
    sku_map: Dict[str, CargoSKU], allow_double_stack: bool,
) -> BuiltPallet:
    """汇总整托包络、毛重、平整度与叠放能力，并封装为标准虚拟 CargoSKU。"""
    max_x = max((lp.local_x + lp.dx for lp in locals_), default=pallet_spec.length_m)
    max_y = max((lp.local_y + lp.dy for lp in locals_), default=pallet_spec.width_m)
    max_z = max((lp.local_z + lp.dz for lp in locals_), default=0.0)
    gross_l = round(max(pallet_spec.length_m, max_x), 4)
    gross_w = round(max(pallet_spec.width_m, max_y), 4)
    gross_h = round(pallet_spec.base_height_m + max_z, 4)
    gross_wt = round(pallet_spec.tare_weight_kg + sum(lp.weight_kg for lp in locals_), 3)

    top_items = [lp for lp in locals_ if abs((lp.local_z + lp.dz) - max_z) <= 0.015]
    top_cov = min(1.0, sum(lp.dx * lp.dy for lp in top_items) / max(gross_l * gross_w, EPS))
    top_stackable = all(sku_map[lp.sku_id].stacking_policy.allow_stacking_on_top for lp in top_items)
    unique_skus = {lp.sku_id for lp in locals_}
    zones = {sku_map[sid].target_zone for sid in unique_skus if sku_map[sid].target_zone is not None}
    target_zone = next(iter(zones)) if len(zones) == 1 else None
    roles = sku_map[next(iter(unique_skus))].packing_roles if len(unique_skus) == 1 else (PackingRole.MAIN_WALL,)
    can_stack = bool(allow_double_stack and top_stackable and top_cov >= 0.70)

    built = BuiltPallet(
        pallet_id=pallet_id, pallet_spec=pallet_spec, local_placements=locals_,
        gross_length_m=gross_l, gross_width_m=gross_w, gross_height_m=gross_h,
        gross_weight_kg=gross_wt, is_homogeneous=(len(unique_skus) == 1),
        stackable_on_top=bool(top_stackable and top_cov >= 0.70),
        top_coverage_ratio=round(top_cov, 4), target_zone=target_zone, packing_roles=roles,
    )
    built.virtual_sku = CargoSKU(
        sku_id=pallet_id, name=f"Pallet {pallet_id} ({pallet_spec.code})",
        box=BoxDim(gross_l, gross_w, gross_h), weight_kg=gross_wt,
        quantity=QuantityPlan(required=1, min_quantity=0, is_elastic=False),
        orientation_policy=OrientationPolicy(allow_upright=True, allow_flat=False, allow_side=False),
        stacking_policy=StackingPolicy(
            max_stack_layers=2 if allow_double_stack else 1,
            allow_stacking_on_top=can_stack, must_be_on_floor=not allow_double_stack,
            min_support_ratio=0.70,
        ),
        packing_roles=roles, target_zone=target_zone,
    )
    return built


def _build_homogeneous_pallets(
    sku: CargoSKU, qty: int, pallet_spec: PalletSpec, max_cargo_h: float,
    sku_map: Dict[str, CargoSKU], allow_double_stack: bool,
    allow_mixed_residual: bool, seq_start: int,
) -> Tuple[List[BuiltPallet], int, int]:
    """为单个 SKU 切出所有单品整托，返回 (整托列表, 剩余尾数, 更新后序号)。"""
    even_rects, odd_rects, even_name, odd_name = _choose_layer_plans(sku, pallet_spec)
    if not even_rects or sku.box.z > max_cargo_h + EPS or sku.weight_kg > pallet_spec.max_cargo_weight_kg + EPS:
        return [], qty, seq_start

    max_layers_h = int(math.floor((max_cargo_h + EPS) / sku.box.z))
    max_layers_sku = sku.stacking_policy.max_stack_layers or max_layers_h
    if not sku.stacking_policy.allow_stacking_on_top:
        max_layers_sku = 1
    if sku.stacking_policy.max_bearing_kg is not None and sku.weight_kg > EPS:
        max_layers_sku = min(max_layers_sku, 1 + int(math.floor(sku.stacking_policy.max_bearing_kg / sku.weight_kg)))
    max_layers = max(1, min(max_layers_h, max_layers_sku))

    layer_caps = [len(odd_rects) if (odd_rects is not None and i % 2 == 1) else len(even_rects)
                  for i in range(max_layers)]
    max_by_wt = int(math.floor((pallet_spec.max_cargo_weight_kg + EPS) / max(sku.weight_kg, EPS)))
    full_cap = min(sum(layer_caps), max_by_wt)
    if full_cap <= 0:
        return [], qty, seq_start

    pallets: List[BuiltPallet] = []
    rem, seq = qty, seq_start
    while rem >= full_cap or (rem >= 1 and not allow_mixed_residual):
        take, placed, locals_ = min(rem, full_cap), 0, []
        for l_idx in range(max_layers):
            if placed >= take:
                break
            use_odd = odd_rects is not None and l_idx % 2 == 1
            rects, ori_name = (odd_rects, odd_name) if use_odd else (even_rects, even_name)
            z_val = round(l_idx * sku.box.z, 6)
            for rx, ry, rdx, rdy in rects:
                if placed >= take:
                    break
                locals_.append(LocalPalletPlacement(
                    sku_id=sku.sku_id, local_x=rx, local_y=ry, local_z=z_val,
                    dx=rdx, dy=rdy, dz=round(sku.box.z, 6), weight_kg=sku.weight_kg,
                    layer_index=l_idx, orientation_name=ori_name,
                ))
                placed += 1
        seq += 1
        pallets.append(_finalize_pallet(f"PLT_{seq:03d}_{sku.sku_id}", pallet_spec, locals_, sku_map, allow_double_stack))
        rem -= placed
    return pallets, rem, seq


def _check_mix_support(
    px: float, py: float, dx: float, dy: float, wt: float,
    prev_layer: Sequence[Tuple[float, float, float, float, float, bool]],
) -> bool:
    """校核尾数混托上层箱体的支撑面积占比与防倒压条件。"""
    sup_area, sup_wt, sup_cnt = 0.0, 0.0, 0
    for lx, ly, ldx, ldy, lwt, lstack in prev_layer:
        ov = _overlap_area(px, py, px + dx, py + dy, lx, ly, lx + ldx, ly + ldy)
        if ov > EPS:
            if not lstack:
                return False
            sup_area += ov
            sup_wt += lwt
            sup_cnt += 1
    return sup_cnt > 0 and (sup_area / (dx * dy) + 1e-6 >= MIN_SUPPORT_RATIO) and (wt <= (sup_wt / sup_cnt) * 1.25 + EPS)


def _pack_mixed_residual_pallets(
    residuals: List[CargoSKU], pallet_spec: PalletSpec, max_cargo_h: float,
    sku_map: Dict[str, CargoSKU], allow_double_stack: bool, seq_start: int,
) -> Tuple[List[BuiltPallet], Dict[str, int]]:
    """将剩余尾数按重货在下、轻货在上规则打包为尾数混托。"""
    eff_l, eff_w = pallet_spec.effective_length_m, pallet_spec.effective_width_m
    unplaced: Dict[str, int] = {}
    pool: List[CargoSKU] = []
    for s in residuals:
        fits_xy = (s.box.x <= eff_l + EPS and s.box.y <= eff_w + EPS) or (s.box.y <= eff_l + EPS and s.box.x <= eff_w + EPS)
        if not fits_xy or s.box.z > max_cargo_h + EPS or s.weight_kg > pallet_spec.max_cargo_weight_kg + EPS:
            unplaced[s.sku_id] = unplaced.get(s.sku_id, 0) + 1
        else:
            pool.append(s)
    pool.sort(key=lambda s: (not s.stacking_policy.allow_stacking_on_top, -s.weight_kg, -(s.box.x * s.box.y)))
    pallets, seq = [], seq_start
    while pool:
        locals_: List[LocalPalletPlacement] = []
        used_wt, cur_z, layer_idx = 0.0, 0.0, 0
        prev_layer: List[Tuple[float, float, float, float, float, bool]] = []
        next_pool: List[CargoSKU] = []
        while pool and cur_z < max_cargo_h - EPS:
            layer_items, rem_layer = [], []
            cur_x, cur_y, shelf_dx, layer_h = 0.0, 0.0, 0.0, 0.0
            for s in pool:
                if (used_wt + s.weight_kg > pallet_spec.max_cargo_weight_kg + EPS
                        or cur_z + s.box.z > max_cargo_h + EPS or (layer_idx > 0 and s.stacking_policy.must_be_on_floor)):
                    rem_layer.append(s)
                    continue
                placed_ok = False
                for dx, dy, ori in ((s.box.x, s.box.y, "UPRIGHT_NORMAL"), (s.box.y, s.box.x, "UPRIGHT_ROTATED")):
                    if dx > eff_l + EPS or dy > eff_w + EPS:
                        continue
                    px, py = (cur_x + shelf_dx, 0.0) if (cur_y + dy > eff_w + EPS) else (cur_x, cur_y)
                    if px + dx > eff_l + EPS or py + dy > eff_w + EPS:
                        continue
                    if layer_idx > 0 and not _check_mix_support(px, py, dx, dy, s.weight_kg, prev_layer):
                        continue
                    locals_.append(LocalPalletPlacement(
                        sku_id=s.sku_id, local_x=round(px, 6), local_y=round(py, 6), local_z=round(cur_z, 6),
                        dx=round(dx, 6), dy=round(dy, 6), dz=round(s.box.z, 6),
                        weight_kg=s.weight_kg, layer_index=layer_idx, orientation_name=ori,
                    ))
                    used_wt += s.weight_kg
                    layer_items.append((px, py, dx, dy, s.weight_kg, s.stacking_policy.allow_stacking_on_top))
                    cur_x, shelf_dx = (px, dx) if abs(px - cur_x) > EPS else (cur_x, max(shelf_dx, dx))
                    cur_y, layer_h, placed_ok = py + dy, max(layer_h, s.box.z), True
                    break
                if not placed_ok:
                    rem_layer.append(s)
            pool = rem_layer
            if not layer_items:
                next_pool.extend(pool)
                pool = []
                break
            prev_layer, cur_z, layer_idx = layer_items, round(cur_z + layer_h, 6), layer_idx + 1
        next_pool.extend(pool)
        if not locals_:
            for s in next_pool:
                unplaced[s.sku_id] = unplaced.get(s.sku_id, 0) + 1
            break
        seq += 1
        pallets.append(_finalize_pallet(f"PLT_{seq:03d}_MIX", pallet_spec, locals_, sku_map, allow_double_stack))
        pool = next_pool
    return pallets, unplaced


def build_pallets(
    cargo_skus: Sequence[CargoSKU], pallet_spec: PalletSpec,
    container_spec: Optional[ContainerSpec] = None,
    allow_double_stack: bool = True, allow_mixed_residual: bool = True,
) -> Tuple[List[BuiltPallet], List[CargoSKU], Dict[str, int]]:
    """Stage 1 组托主入口，返回 (built_pallets, virtual_pallet_skus, unpalletized_sku_counts)。"""
    max_cargo_h = round(compute_effective_max_height(pallet_spec, container_spec, allow_double_stack) - pallet_spec.base_height_m, 6)
    sku_map = {s.sku_id: s for s in cargo_skus}
    built_pallets, residual_units, unpalletized, seq = [], [], {}, 0
    for sku in cargo_skus:
        if sku.quantity.required <= 0:
            continue
        homo, rem, seq = _build_homogeneous_pallets(
            sku, sku.quantity.required, pallet_spec, max_cargo_h, sku_map, allow_double_stack, allow_mixed_residual, seq
        )
        built_pallets.extend(homo)
        if rem > 0:
            if allow_mixed_residual:
                residual_units.extend([sku] * rem)
            else:
                unpalletized[sku.sku_id] = unpalletized.get(sku.sku_id, 0) + rem
    if residual_units and allow_mixed_residual:
        mix_pallets, mix_unplaced = _pack_mixed_residual_pallets(
            residual_units, pallet_spec, max_cargo_h, sku_map, allow_double_stack, seq
        )
        built_pallets.extend(mix_pallets)
        for sid, cnt in mix_unplaced.items():
            unpalletized[sid] = unpalletized.get(sid, 0) + cnt
    return built_pallets, [p.virtual_sku for p in built_pallets if p.virtual_sku is not None], unpalletized
