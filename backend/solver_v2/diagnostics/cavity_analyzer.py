"""
第一性原理通用 3D 空腔识别、碎片聚类与可解性真值判定引擎（Cavity Solvability Analyzer）。

用途：沿连续浮点放置边界分解互斥 3D 空腔，基于物理/规则硬约束核查及局部碎片集群聚合，输出五类可解性判定。
输入/输出：`analyze_cavities(container, placements, cargo_skus, *, options=None, state=None)` -> `{"cavities", "summary"}`
被谁调用：`solver_dispatch.py`、`facade.py`、`lns.py`、`geometry_qa.py`
"""
from bisect import bisect_left, bisect_right
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, Orientation3D, Placement, ZoneType
from backend.solver_v2.engine.blocks import get_legal_orientations
from backend.solver_v2.engine.construct import PlacementState, _lifo_ok
from backend.solver_v2.engine.ems import EMS

_EPS = 1e-4
_MIN_DIAG_VOL = 0.002


def _merge_coords(raw: Sequence[float], tol: float = 0.003) -> List[float]:
    vals = sorted(raw)
    out = [vals[0]] if vals else []
    for v in vals[1:]:
        if v - out[-1] >= tol: out.append(v)
        else: out[-1] = max(out[-1], v)
    return out


def _largest_rect_hist(free: List[List[bool]], ys: List[float], zs: List[float]) -> Tuple[float, Optional[Tuple[int, int, int, int]]]:
    ny, nz = len(ys) - 1, len(zs) - 1
    heights, best_area, best_rect = [0.0] * nz, 0.0, None
    for iy in range(ny):
        dy, row = ys[iy + 1] - ys[iy], free[iy]
        for iz in range(nz):
            heights[iz] = (heights[iz] + dy) if row[iz] else 0.0
        stack: List[Tuple[int, float]] = []
        for iz in range(nz + 1):
            cur_h = heights[iz] if iz < nz else 0.0
            left_idx = iz
            while stack and stack[-1][1] > cur_h:
                prev_idx, ph = stack.pop()
                left_idx = prev_idx
                area = ph * (zs[iz] - zs[prev_idx])
                if area > best_area:
                    y0, acc = iy, ys[iy + 1] - ys[iy]
                    while y0 > 0 and acc < ph - 1e-6:
                        y0 -= 1; acc += ys[y0 + 1] - ys[y0]
                    best_area, best_rect = area, (y0, prev_idx, iy + 1, iz)
            if cur_h > 0.0 and (not stack or cur_h > stack[-1][1]):
                stack.append((left_idx, cur_h))
    return best_area, best_rect


def _extract_disjoint_free_boxes(
    container: ContainerSpec,
    placements: Sequence[Placement],
    eff_lz: float,
    cut_tol: float = 0.015,
) -> Tuple[List[Tuple[Tuple[float, float, float, float, float, float], float]], float]:
    """沿放置箱体真实连续 X 切片与压缩 YZ 坐标提取互斥自由空腔及微碎片体积。"""
    if not placements:
        return [], 0.0
    max_x = max(p.max_x for p in placements)
    cuts = _merge_coords([0.0, round(max_x, 4)] + [round(p.min_x, 4) for p in placements] + [round(p.max_x, 4) for p in placements], tol=cut_tol)
    if cuts and cuts[-1] < max_x - _EPS:
        cuts[-1] = round(max_x, 4)

    p_tuples = [(p.min_x, p.max_x, p.min_y, p.max_y, p.min_z, p.max_z) for p in placements]
    runs: Dict[Tuple[float, float, float, float], List[List[float]]] = {}
    micro_vol = 0.0
    for si in range(len(cuts) - 1):
        x_lo, x_hi = cuts[si], cuts[si + 1]
        dx = x_hi - x_lo
        if dx < 0.01:
            continue
        slab = [t for t in p_tuples if t[1] > x_lo + 1e-5 and t[0] < x_hi - 1e-5]
        ys = _merge_coords([0.0, container.Ly] + [t[2] for t in slab] + [t[3] for t in slab])
        zs = _merge_coords([0.0, eff_lz] + [t[4] for t in slab] + [t[5] for t in slab])
        ny, nz = len(ys) - 1, len(zs) - 1
        if ny <= 0 or nz <= 0:
            continue
        free = [[True] * nz for _ in range(ny)]
        for _, _, py0, py1, pz0, pz1 in slab:
            iy0, iy1 = max(0, bisect_right(ys, py0 + 1e-5) - 1), min(ny, bisect_left(ys, py1 - 1e-5))
            iz0, iz1 = max(0, bisect_right(zs, pz0 + 1e-5) - 1), min(nz, bisect_left(zs, pz1 - 1e-5))
            for iy in range(iy0, iy1):
                for iz in range(iz0, iz1):
                    free[iy][iz] = False
        for _ in range(8):
            best_area, best_rect = _largest_rect_hist(free, ys, zs)
            if best_rect is None or best_area * dx < 0.0008:
                break
            ry0, rz0, ry1, rz1 = best_rect
            for iy in range(ry0, ry1):
                for iz in range(rz0, rz1):
                    free[iy][iz] = False
            vol = best_area * dx
            if vol < _MIN_DIAG_VOL:
                micro_vol += vol; continue
            key = (round(ys[ry0], 3), round(zs[rz0], 3), round(ys[ry1], 3), round(zs[rz1], 3))
            rlist = runs.setdefault(key, [])
            if rlist and abs(rlist[-1][1] - x_lo) <= _EPS:
                rlist[-1][1] = x_hi; rlist[-1][2] += vol
            else:
                rlist.append([x_lo, x_hi, vol])
    out = []
    for (y0, z0, y1, z1), rlist in runs.items():
        for x_lo, x_hi, vol in rlist:
            if vol >= _MIN_DIAG_VOL:
                out.append(((round(x_lo, 4), round(y0, 4), round(z0, 4), round(x_hi, 4), round(y1, 4), round(z1, 4)), vol))
    return out, micro_vol


def _probe_placement_reason(state: PlacementState, ems: EMS, sku: CargoSKU, ori: Orientation3D) -> Tuple[bool, Optional[str]]:
    """零克隆复检单个 SKU 合法朝向在空腔内的可放性与精确物理/规则锁死原因。"""
    c, op, stk = state.container, sku.orientation_policy, sku.stacking_policy
    gp = sku.cargo_profile.geometry_policy if sku.cargo_profile else None
    hp = sku.cargo_profile.handling_policy if sku.cargo_profile else None
    zp = sku.cargo_profile.zone_policy if sku.cargo_profile else None
    b_half = max(0.0, float(gp.bulge_xy_m)) * 0.5 if gp is not None else 0.0
    if ori.dx + b_half * 2 > ems.dx + _EPS or ori.dy + b_half * 2 > ems.dy + _EPS or ori.dz > ems.dz + _EPS:
        return False, "GEOMETRY_TOO_SMALL"
    if op.allow_upright and not op.allow_flat and not op.allow_side and not ori.is_upright:
        return False, "ORIENTATION_FORBIDDEN"
    if ems.z0 > 1e-3 and (stk.must_be_on_floor or sku.target_zone == ZoneType.FLOOR_ONLY):
        return False, "FLOOR_ONLY_REQUIRED"
    if hp and hp.max_manual_lift_z_m is not None and ems.z0 > hp.max_manual_lift_z_m + _EPS:
        return False, "MANUAL_LIFT_Z_EXCEEDED"
    is_door = sku.target_zone == ZoneType.DOOR or any(getattr(r, "name", "") == "DOOR_SEAL" for r in sku.packing_roles)
    seg, inc, msep = (hp.segregation_tag, hp.incompatible_tags, hp.min_separation_m) if hp else (None, (), 0.0)
    s_c = int(sku.unload_stop) if sku.unload_stop is not None else None
    area = max(ori.dx * ori.dy, 1e-9)

    yp = (ems.y0 + b_half) if ems.y0 <= (c.Ly - ems.y1) + _EPS else (ems.y1 - ori.dy - b_half)
    ya = (ems.y1 - ori.dy - b_half) if ems.y0 <= (c.Ly - ems.y1) + _EPS else (ems.y0 + b_half)
    anchors = [(ems.x0 + b_half, yp)]
    if ems.dx - ori.dx > _EPS: anchors.append((ems.x1 - ori.dx - b_half, yp))
    if ems.dy - ori.dy > _EPS: anchors.append((ems.x0 + b_half, ya))
    last_reason = "SUPPORT_INSUFFICIENT"
    for bx0, by0 in anchors:
        x0, y0, z0, x1, y1, z1 = bx0, by0, ems.z0, bx0 + ori.dx, by0 + ori.dy, ems.z0 + ori.dz
        if x0 - b_half < -_EPS or y0 - b_half < -_EPS or x1 + b_half > c.Lx + _EPS or y1 + b_half > c.Ly + _EPS or z1 > state.eff_lz + _EPS:
            last_reason = "OUT_OF_BOUNDS"; continue
        if zp and ((ZoneType.DOOR in zp.forbidden and x1 > state.door_start + _EPS) or (ZoneType.REAR in zp.forbidden and x0 <= c.rear_zone_length_m + _EPS)):
            last_reason = "DOOR_ZONE_CONFINED"; continue
        if state.has_door_skus and x1 > state.door_start + _EPS and not is_door and (zp is None or (ZoneType.DOOR not in zp.allowed and ZoneType.DOOR not in zp.preferred)):
            last_reason = "DOOR_ZONE_CONFINED"; continue
        if state.door_seal_confine and state.has_door_skus and is_door and x0 < state.door_band_start - _EPS:
            last_reason = "DOOR_ZONE_CONFINED"; continue
        if state.has_multistop and s_c is not None and any(not _lifo_ok(x0, y0, z0, x1, y1, z1, s_c, state.metas[i]) for i in state.stop_indices):
            last_reason = "LIFO_BLOCKED"; continue
        sup_area, same_bl, fail_r, sups = 0.0, 0, None, []
        pad = max(max(msep, 0.05) if (seg or inc) else 0.0, b_half * 2.0)
        for idx in state._query(x0, x1, pad=pad):
            m = state.metas[idx]
            if x0 < m.x1 - _EPS and x1 > m.x0 + _EPS and y0 < m.y1 - _EPS and y1 > m.y0 + _EPS and z0 < m.z1 - _EPS and z1 > m.z0 + _EPS:
                fail_r = "COLLISION_OR_CLEARANCE"; break
            bg = b_half + m.bulge_half
            if bg > 1e-9 and min(z1, m.z1) - max(z0, m.z0) > 1e-3 and x0 < m.x1 + bg - _EPS and x1 > m.x0 - bg + _EPS and y0 < m.y1 + bg - _EPS and y1 > m.y0 - bg + _EPS:
                fail_r = "COLLISION_OR_CLEARANCE"; break
            if (seg and seg in m.incompat) or (m.seg_tag and m.seg_tag in inc):
                gx, gy, gz = max(0.0, m.x0 - x1, x0 - m.x1), max(0.0, m.y0 - y1, y0 - m.y1), max(0.0, m.z0 - z1, z0 - m.z1)
                if (gx * gx + gy * gy + gz * gz) ** 0.5 < max(msep, m.min_sep) - _EPS:
                    fail_r = "SEGREGATION_INCOMPATIBLE"; break
            if z0 > 1e-3 and abs(z0 - m.z1) <= 1e-3:
                ox, oy = min(x1, m.x1) - max(x0, m.x0), min(y1, m.y1) - max(y0, m.y0)
                if ox > _EPS and oy > _EPS:
                    if not m.allow_top or (m.forbid_above and sku.cargo_class in m.forbid_above) or (m.is_fragile and (sku.cargo_class == CargoClass.HEAVY or sku.weight_kg > m.weight * 1.4)) or (sku.weight_kg >= 12.0 and m.weight > 1e-6 and sku.weight_kg > m.weight * 1.4):
                        fail_r = "BEARING_OR_FRAGILE_LOCKED"; break
                    sup_area += ox * oy
                    if m.sku_id == sku.sku_id:
                        same_bl = max(same_bl, m.layer_idx)
                    sups.append((idx, ox * oy))
        if fail_r:
            last_reason = fail_r; continue
        if z0 > 1e-3:
            if sup_area / area < max(0.70, float(stk.min_support_ratio)) - _EPS:
                last_reason = "SUPPORT_INSUFFICIENT"; continue
            if stk.max_stack_layers is not None and (same_bl + 1) > stk.max_stack_layers:
                last_reason = "SAME_SKU_STACK_LAYERS_EXCEEDED"; continue
            over_b, stack, seen_d = False, [(r, sku.weight_kg * (ov / area)) for r, ov in sups if ov > 1e-9], {}
            while stack:
                cref, cw = stack.pop()
                cm = state.metas[cref]
                nl = cm.top_load + seen_d.get(cref, 0.0) + cw
                if (cm.max_bearing is not None and nl > cm.max_bearing + _EPS) or (cm.max_pressure is not None and nl / max((cm.x1 - cm.x0) * (cm.y1 - cm.y0), 1e-6) > cm.max_pressure + _EPS):
                    over_b = True; break
                seen_d[cref] = seen_d.get(cref, 0.0) + cw
                for p_idx, p_frac in cm.sup_edges:
                    if p_idx < len(state.metas):
                        stack.append((p_idx, cw * p_frac))
            if over_b:
                last_reason = "BEARING_OR_FRAGILE_LOCKED"; continue
        if (state.door_open_stability or x1 < c.Lx - 0.04 - _EPS) and 2.0 * ori.dx < 1.5 * ori.dz - _EPS:
            if not state._has_fwd_sup(x1, y0, y1, z0, z1, []):
                last_reason = "TIPPING_UNSTABLE"; continue
        return True, None
    return False, last_reason


def _zone_label(box: Tuple[float, float, float, float, float, float], container: ContainerSpec, door_start: float) -> str:
    x0, y0, z0, x1, y1, _ = box
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    xp = "车头区" if x1 <= container.rear_zone_length_m + 0.5 else ("靠门区" if x0 >= door_start - 0.1 else "中段")
    yp = "左侧壁" if y0 <= 0.05 else ("右侧壁" if y1 >= container.Ly - 0.05 else "内部夹缝")
    return f"{xp}({cx:.1f}m)·{yp}({cy:.1f}m)·{'贴地' if z0 <= 1e-3 else '高层/悬空'}"


def _promote_fragment_clusters(
    entries: List[Dict[str, Any]], rem_skus: List[CargoSKU], max_x: float, total_unplaced: int,
) -> List[Dict[str, Any]]:
    """聚合同区局部碎缝（限定 X 跨度 <= 2.2m），识别单缝受阻但邻域重排可解集群。"""
    cands = sorted([
        e for e in entries
        if e["solvability_status"] in ("UNSOLVABLE_GEOMETRY_IRREDUCIBLE", "UNSOLVABLE_CONSTRAINT_LOCKED", "UNSOLVABLE_SUPPLY_EXHAUSTED")
        and e.get("lock_reason") in (None, "GEOMETRY_TOO_SMALL", "SUPPORT_INSUFFICIENT", "TIPPING_UNSTABLE", "COLLISION_OR_CLEARANCE")
    ], key=lambda e: -e["volume"])
    used, clusters = set(), []
    for idx, seed in enumerate(cands):
        if idx in used:
            continue
        comp, queue = [seed], [seed]
        used.add(idx)
        ux0, uy0, uz0, ux1, uy1, uz1 = seed["box"]
        while queue:
            cx0, cy0, cz0, cx1, cy1, cz1 = queue.pop()["box"]
            for jdx, oth in enumerate(cands):
                if jdx in used:
                    continue
                ox0, oy0, oz0, ox1, oy1, oz1 = oth["box"]
                if max(0.0, ox0 - cx1, cx0 - ox1) <= 0.45 and max(0.0, oy0 - cy1, cy0 - oy1) <= 0.75 and max(0.0, oz0 - cz1, cz0 - oz1) <= 0.35:
                    nx0, nx1, nz0, nz1 = min(ux0, ox0), max(ux1, ox1), min(uz0, oz0), max(uz1, oz1)
                    if nx1 - nx0 <= 2.2 and nz1 - nz0 <= 2.0:
                        used.add(jdx); comp.append(oth); queue.append(oth)
                        ux0, uy0, uz0, ux1, uy1, uz1 = nx0, min(uy0, oy0), nz0, nx1, max(uy1, oy1), nz1
        if len(comp) < 2:
            continue
        tot_v = sum(m["volume"] for m in comp)
        ub, ub_dims = (ux0, uy0, uz0, ux1, uy1, uz1), (ux1 - ux0, uy1 - uy0, uz1 - uz0)
        fit_skus = [
            s.sku_id for s in rem_skus
            if s.box.volume <= tot_v + _EPS and min(s.box.x, s.box.y, s.box.z) <= max(ub_dims) + _EPS
            and sum(sorted((s.box.x, s.box.y, s.box.z))[:2]) <= sum(sorted(ub_dims)[:2]) + 0.15
        ] if total_unplaced > 0 else []
        compact_full = (total_unplaced == 0 and ux1 < max_x - 0.25 and tot_v >= 0.08)
        if not fit_skus and not compact_full:
            continue
        cid = f"cluster_{len(clusters) + 1:02d}"
        hint = f"邻域({ux0:.1f}~{ux1:.1f}m) {len(comp)} 处碎缝合计 {tot_v:.2f}m³，局部重组可释放" if fit_skus else f"满装内部({ux0:.1f}~{ux1:.1f}m) {len(comp)} 处碎缝合计 {tot_v:.2f}m³，局部紧实可缩包络"
        for m in comp:
            m.update({
                "solvable": True, "solvability_status": "SOLVABLE_NEIGHBORHOOD", "exclusion_category": "STRATEGY_ABANDONED",
                "cluster_id": cid, "cluster_count": len(comp), "cluster_volume_m3": round(tot_v, 4),
                "eligible_skus": list(dict.fromkeys(list(m.get("eligible_skus") or []) + fit_skus))[:8], "fix_hint": hint,
            })
        clusters.append({"cluster_id": cid, "box": list(ub), "fragment_count": len(comp), "total_volume_m3": round(tot_v, 4), "candidate_skus": fit_skus[:6], "hint": hint})
    clusters.sort(key=lambda c: -c["total_volume_m3"])
    return clusters


def analyze_cavities(
    container: ContainerSpec,
    placements: Sequence[Placement],
    cargo_skus: Sequence[CargoSKU],
    *,
    options: Optional[Dict[str, Any]] = None,
    state: Optional[PlacementState] = None,
    max_cavities: int = 30,
    fast: bool = False,
) -> Dict[str, Any]:
    """执行第一性原理 3D 空腔识别与可解性判定，返回全量 `cavities` 明细与结构化摘要。"""
    opts = options or {}
    dos, dsc = bool(opts.get("door_open_stability", False)), bool(opts.get("door_seal_confine", False))
    eff_lz = max(0.0, float(container.Lz) - float(container.top_forklift_clearance_m))
    if not placements:
        return {"cavities": [], "summary": {"total_count": 0, "solvable_count": 0, "solvable_volume_m3": 0.0, "fragment_clusters": []}}

    sku_map = {s.sku_id: s for s in cargo_skus}
    if state is None:
        from backend.solver_v2.engine.lns import rebuild_state_from_placements
        init_rem = {s.sku_id: int(s.quantity.required) for s in cargo_skus if s.quantity.required > 0}
        st = rebuild_state_from_placements(container, sku_map, init_rem, placements, door_open_stability=dos, door_seal_confine=dsc)
    else:
        st = state
    rem_skus = sorted([sku_map[sid] for sid, q in st.remaining.items() if q > 0 and sid in sku_map], key=lambda s: s.box.volume)
    total_unplaced, rem_payload = sum(st.remaining.values()), max(0.0, float(container.max_payload_kg) - st.weight)
    min_rem_wt, max_x = min((s.weight_kg for s in rem_skus), default=0.0), max(p.max_x for p in placements)
    raw_boxes, micro_vol = _extract_disjoint_free_boxes(container, placements, eff_lz, cut_tol=(0.03 if fast else 0.015))
    entries: List[Dict[str, Any]] = []
    for bx, vol in raw_boxes:
        ems = EMS(*bx)
        direct_skus, lock_reasons, geom_skus = [], {}, []
        if total_unplaced == 0 or (rem_skus and rem_payload < min_rem_wt - _EPS):
            status, ex_cat, lock_r = "UNSOLVABLE_SUPPLY_EXHAUSTED", "PHYSICALLY_UNAVAILABLE", ("LOAD_COMPLETE" if total_unplaced == 0 else "PAYLOAD_FULL")
        else:
            for s in rem_skus:
                if s.weight_kg > rem_payload + _EPS or s.box.volume > vol + 0.05: continue
                for ori, _ in get_legal_orientations(s, ems, container):
                    if ori.dx <= ems.dx + _EPS and ori.dy <= ems.dy + _EPS and ori.dz <= ems.dz + _EPS:
                        if s.sku_id not in geom_skus: geom_skus.append(s.sku_id)
                        ok, reason = _probe_placement_reason(st, ems, s, ori)
                        if ok:
                            if s.sku_id not in direct_skus: direct_skus.append(s.sku_id)
                            break
                        if reason: lock_reasons[reason] = lock_reasons.get(reason, 0) + 1
                if fast and (len(direct_skus) >= 2 or len(geom_skus) >= 4): break
            if direct_skus:
                status, ex_cat, lock_r = "SOLVABLE_DIRECT", "STRATEGY_ABANDONED", None
            elif geom_skus:
                status, ex_cat = "UNSOLVABLE_CONSTRAINT_LOCKED", "CONSTRAINT_EXCLUDED"
                lock_r = max(lock_reasons.items(), key=lambda kv: kv[1])[0] if lock_reasons else "CONSTRAINT_LOCKED"
            else:
                status, ex_cat, lock_r = "UNSOLVABLE_GEOMETRY_IRREDUCIBLE", "PHYSICALLY_UNAVAILABLE", "GEOMETRY_TOO_SMALL"
        entries.append({
            "box": bx, "volume": round(vol, 4), "eligible_skus": (direct_skus or geom_skus)[:8],
            "exclusion_category": ex_cat, "excluded_by_constraint": lock_r, "solvable": bool(direct_skus),
            "solvability_status": status, "lock_reason": lock_r, "zone_label": _zone_label(bx, container, st.door_start),
            "fix_hint": f"可直接填入 {', '.join(direct_skus[:3])}" if direct_skus else None, "resolution_m": 0.0,
        })

    clusters = _promote_fragment_clusters(entries, rem_skus, max_x, total_unplaced)
    entries.sort(key=lambda e: (0 if e["solvable"] else 1, -e["volume"]))
    out_list = [{"cavity_id": f"cavity_v2_{i:02d}", **it} for i, it in enumerate(entries[:max_cavities], 1)]
    agg_rest = sum(e["volume"] for e in entries[max_cavities:]) + micro_vol
    if agg_rest >= 0.005:
        out_list.append({
            "cavity_id": "cavity_v2_micro_agg", "box": None, "volume": round(agg_rest, 4), "eligible_skus": [],
            "exclusion_category": "PHYSICALLY_UNAVAILABLE", "excluded_by_constraint": "MICRO_FRAGMENT_AGGREGATED",
            "solvable": False, "solvability_status": "UNSOLVABLE_GEOMETRY_IRREDUCIBLE",
            "lock_reason": "MICRO_FRAGMENT_AGGREGATED", "aggregated_count": max(0, len(entries) - max_cavities), "resolution_m": 0.0,
        })
    direct_e = [e for e in entries if e["solvability_status"] == "SOLVABLE_DIRECT"]
    nbr_e = [e for e in entries if e["solvability_status"] == "SOLVABLE_NEIGHBORHOOD"]
    locked_e = [e for e in entries if e["solvability_status"] == "UNSOLVABLE_CONSTRAINT_LOCKED"]
    return {
        "cavities": out_list,
        "summary": {
            "total_count": len(entries), "total_volume_m3": round(sum(e["volume"] for e in entries) + micro_vol, 4),
            "solvable_count": len(direct_e) + len(nbr_e), "solvable_volume_m3": round(sum(e["volume"] for e in direct_e) + sum(e["volume"] for e in nbr_e), 4),
            "direct_solvable_count": len(direct_e), "direct_solvable_volume_m3": round(sum(e["volume"] for e in direct_e), 4),
            "neighborhood_solvable_count": len(nbr_e), "neighborhood_solvable_volume_m3": round(sum(e["volume"] for e in nbr_e), 4),
            "locked_count": len(locked_e), "locked_volume_m3": round(sum(e["volume"] for e in locked_e), 4),
            "unsolvable_volume_m3": round(sum(e["volume"] for e in entries if not e["solvable"]) + micro_vol, 4),
            "trailing_free_space_m3": round(max(0.0, container.Lx - max_x) * container.Ly * eff_lz, 4), "fragment_clusters": clusters,
        },
    }
