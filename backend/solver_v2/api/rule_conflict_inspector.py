"""
货单与 SKU 装柜规则冲突只读预检器（Rule Conflict Inspector）。

对原始货单字典（raw_items）或规范化 CargoSKU 列表执行只读 8 类规则冲突诊断：
ERR_ORI_CONFLICT、ERR_DIM_OVERSIZE、WARN_DEAD_FLAT_PARAM、WARN_COLUMN_LOCK、
WARN_FORBIDDEN_LAYERS、WARN_FRAGILE_UNPROTECTED、WARN_BEARING_LT_WEIGHT、
WARN_ZONE_STOP_CONFLICT。
"""
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.api.adapter import InputNormalizer
from backend.solver_v2.domain.models import CargoClass, CargoSKU, ZoneType

DEFAULT_CONTAINER_LX = 12.032
DEFAULT_CONTAINER_LY = 2.352
DEFAULT_CONTAINER_LZ = 2.698
DEFAULT_CONTAINER_DIMS = (DEFAULT_CONTAINER_LX, DEFAULT_CONTAINER_LY, DEFAULT_CONTAINER_LZ)
_COLUMN_LOCK_RATIO = 0.75
_FRAGILE_RE = re.compile(r"易碎|玻璃|fragile|glass", re.IGNORECASE)


def _issue(code: str, severity: str, sku_id: str, message: str, suggestion: str) -> Dict[str, str]:
    """构造单条结构化冲突记录。"""
    return {"code": code, "severity": severity, "sku_id": sku_id, "message": message, "suggestion": suggestion}


def _build_report(errors: List[Dict[str, str]], warnings: List[Dict[str, str]]) -> Dict[str, Any]:
    """封装标准只读预检报告。"""
    return {
        "has_errors": bool(errors),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def _pick(mapping: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _to_num(value: Any, cast):
    if value is None or value == "":
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def _resolve_container_dims(container: Any) -> Tuple[float, float, float]:
    """解析容器内尺寸 (Lx, Ly, Lz)（米），缺失或非法时回退至默认 40HQ 内尺寸。"""
    if container is None:
        return DEFAULT_CONTAINER_DIMS
    lx = getattr(container, "Lx", None)
    ly = getattr(container, "Ly", None)
    lz = getattr(container, "Lz", None)
    inner_dim = getattr(container, "inner_dim", None)
    if inner_dim is not None:
        lx = lx if lx is not None else getattr(inner_dim, "x", None)
        ly = ly if ly is not None else getattr(inner_dim, "y", None)
        lz = lz if lz is not None else getattr(inner_dim, "z", None)
    if isinstance(container, dict):
        usable, inner = container.get("usable"), container.get("inner")
        if isinstance(usable, dict):
            lx = lx if lx is not None else usable.get("L")
            ly = ly if ly is not None else usable.get("W")
            lz = lz if lz is not None else usable.get("H")
        if isinstance(inner, dict):
            lx = lx if lx is not None else inner.get("x")
            ly = ly if ly is not None else inner.get("y")
            lz = lz if lz is not None else inner.get("z")
        lx = lx if lx is not None else _pick(container, "Lx", "L", "intL", "x", "length")
        ly = ly if ly is not None else _pick(container, "Ly", "W", "intW", "y", "width")
        lz = lz if lz is not None else _pick(container, "Lz", "H", "intH", "z", "height")
    vx = _to_num(lx, float)
    vy = _to_num(ly, float)
    vz = _to_num(lz, float)
    return (
        vx if (vx is not None and vx > 0) else DEFAULT_CONTAINER_LX,
        vy if (vy is not None and vy > 0) else DEFAULT_CONTAINER_LY,
        vz if (vz is not None and vz > 0) else DEFAULT_CONTAINER_LZ,
    )


def _resolve_container_height(container: Any) -> float:
    """解析容器内高 Lz（米），缺失或非法时回退至默认 2.698m。"""
    return _resolve_container_dims(container)[2]


def _extract_raw_dims(merged: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    dims = merged.get("dimensions") if isinstance(merged.get("dimensions"), dict) else {}
    bl = _to_num(dims.get("length") if dims.get("length") is not None else _pick(merged, "l", "length", "x", "w"), float)
    bw = _to_num(dims.get("width") if dims.get("width") is not None else _pick(merged, "d", "width", "y"), float)
    bh = _to_num(dims.get("height") if dims.get("height") is not None else _pick(merged, "h", "z", "height"), float)
    return (
        bl if (bl is not None and bl > 0) else None,
        bw if (bw is not None and bw > 0) else None,
        bh if (bh is not None and bh > 0) else None,
    )


def _extract_raw_height(merged: Dict[str, Any]) -> Optional[float]:
    return _extract_raw_dims(merged)[2]


def _extract_raw_weight(merged: Dict[str, Any]) -> Optional[float]:
    w = _to_num(_pick(merged, "weight", "weight_kg", "unit_weight", "kg"), float)
    return w if (w is not None and w > 0) else None


def _inspect_facts(
    sku_id: str, name: str, box_dims: Tuple[Optional[float], Optional[float], Optional[float]],
    container_dims: Tuple[float, float, float], *,
    allowed_ori: str, allow_upright: bool, allow_flat: bool, allow_side: bool, keep_upright: bool,
    flat_only_on_top: bool, max_flat_layers: Optional[int], must_be_on_floor: bool,
    top_perm: str, allow_top: bool, max_stack_layers: Optional[int],
    is_fragile: bool, max_bearing_kg: Optional[float], has_bearing_limit: bool,
    unit_weight_kg: Optional[float], unload_stop: Optional[int],
    is_rear_zone: bool, is_door_zone: bool,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """对单个 SKU 的归一化规则事实执行商业级 8 类冲突检测。"""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    box_l, box_w, box_h = box_dims
    cont_lx, cont_ly, container_lz = container_dims

    if box_l is not None and box_w is not None and box_h is not None:
        sb = sorted((box_l, box_w, box_h))
        sc = sorted((cont_lx, cont_ly, container_lz))
        if sb[0] > sc[0] + 1e-6 or sb[1] > sc[1] + 1e-6 or sb[2] > sc[2] + 1e-6:
            errors.append(_issue(
                "ERR_DIM_OVERSIZE", "ERROR", sku_id,
                f"{sku_id} 尺寸（{box_l:.2f}×{box_w:.2f}×{box_h:.2f}m）在任何朝向下均超出柜内可用尺寸（{cont_lx:.2f}×{cont_ly:.2f}×{container_lz:.2f}m）。",
                "请核对单箱尺寸单位（m）或切换更大柜型。",
            ))
        else:
            upright_locked = keep_upright or (allowed_ori == "upright") or (allow_upright and not allow_flat and not allow_side)
            if upright_locked and (
                box_h > container_lz + 1e-6
                or min(box_l, box_w) > min(cont_lx, cont_ly) + 1e-6
                or max(box_l, box_w) > max(cont_lx, cont_ly) + 1e-6
            ):
                errors.append(_issue(
                    "ERR_DIM_OVERSIZE", "ERROR", sku_id,
                    f"{sku_id} 锁定立放且外廓（{box_l:.2f}×{box_w:.2f}×{box_h:.2f}m）超出柜内尺寸（{cont_lx:.2f}×{cont_ly:.2f}×{container_lz:.2f}m）。",
                    "请取消严格立放（允许平放/侧放）或更换更高/更宽的柜型。",
                ))

    is_flat_only = (allowed_ori == "flat_only") or (not allow_upright and allow_flat)
    if is_flat_only and keep_upright:
        errors.append(_issue(
            "ERR_ORI_CONFLICT", "ERROR", sku_id,
            f"{sku_id} 同时启用了『仅平放』与『必须立放（keep_upright）』，朝向规则互斥。",
            "请取消 keepUpright 约束，或将朝向调整为 upright / allow_flat。",
        ))

    is_pure_upright = (allowed_ori == "upright" or keep_upright) and not allow_flat
    if is_pure_upright and (flat_only_on_top or (max_flat_layers is not None and max_flat_layers > 1)) and not (is_flat_only and keep_upright):
        warnings.append(_issue(
            "WARN_DEAD_FLAT_PARAM", "WARN", sku_id,
            f"{sku_id} 为纯立放模式（allow_flat=False），但填写了 flatOnlyOnTop 或 maxFlatLayers，平放参数不会生效。",
            "如需顶部平放请开启 allowFlat，否则请清空平放相关参数。",
        ))

    forbids_top = (top_perm == "FORBIDDEN") or (top_perm != "SELF_ONLY" and not allow_top)
    if must_be_on_floor and forbids_top and box_h is not None and box_h < _COLUMN_LOCK_RATIO * container_lz:
        pct = round((box_h / container_lz) * 100.0, 1)
        warnings.append(_issue(
            "WARN_COLUMN_LOCK", "WARN", sku_id,
            f"{sku_id} 同时要求『必须落地』与『禁止上压』，箱高仅 {box_h:.3f}m（柜高 {container_lz:.3f}m 的 {pct}%），将锁死整根垂直立柱造成上方空腔。",
            "若结构允许，建议放开同款自堆叠（SELF_ONLY）、设定承重上限或取消必须落地限制。",
        ))

    if forbids_top and max_stack_layers is not None and max_stack_layers > 1:
        warnings.append(_issue(
            "WARN_FORBIDDEN_LAYERS", "WARN", sku_id,
            f"{sku_id} 禁止顶面堆叠（FORBIDDEN / allow_stacking_on_top=False），但最大堆叠层数为 {max_stack_layers}，实际仅能放 1 层。",
            "如需同款自堆叠请设为 SELF_ONLY，否则请将 maxStackLayers 改为 1。",
        ))

    if (not forbids_top) and max_bearing_kg is not None and unit_weight_kg is not None and max_bearing_kg < unit_weight_kg:
        warnings.append(_issue(
            "WARN_BEARING_LT_WEIGHT", "WARN", sku_id,
            f"{sku_id} 顶面承重上限（{max_bearing_kg:.1f}kg）低于单件自重（{unit_weight_kg:.1f}kg），同款亦无法在上方堆叠。",
            "请核对单件重量与最大承重单位，或将顶面叠放策略明确设为 FORBIDDEN。",
        ))

    if is_fragile and allow_top and not has_bearing_limit:
        warnings.append(_issue(
            "WARN_FRAGILE_UNPROTECTED", "WARN", sku_id,
            f"{sku_id}（{name}）为易碎/玻璃品类且允许上方叠货，但未设 maxBearingKg 或 maxPressureKgM2 承重上限。",
            "建议设置 maxBearingKg / maxPressureKgM2 限制顶载，或将 topStackPermission 设为 FORBIDDEN / SELF_ONLY。",
        ))

    if unload_stop == 1 and is_rear_zone:
        warnings.append(_issue(
            "WARN_ZONE_STOP_CONFLICT", "WARN", sku_id,
            f"{sku_id} 为第 1 站卸货（需靠门）却同时指定了 REAR（放最里面），卸货站序与区域约束冲突。",
            "请将首站货物的区域调整为 DOOR / 不限，或核对 unloadStop 站序。",
        ))
    elif unload_stop is not None and unload_stop >= 2 and is_door_zone:
        warnings.append(_issue(
            "WARN_ZONE_STOP_CONFLICT", "WARN", sku_id,
            f"{sku_id} 为第 {unload_stop} 站后卸货物却同时指定了 DOOR（靠柜门封门），会堵住第 1 站先卸货物出口。",
            "请将后卸站货物的区域调整为 REAR / 不限，或核对 unloadStop 站序。",
        ))

    return errors, warnings


def inspect_manifest_rule_conflicts(
    raw_items: Optional[Sequence[Dict[str, Any]]],
    container: Any = None,
) -> Dict[str, Any]:
    """对原始前端/API 货单列表执行只读规则冲突诊断。"""
    container_dims = _resolve_container_dims(container)
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    for idx, item in enumerate(raw_items or ()):
        if not isinstance(item, dict):
            continue
        merged = {**(item["source"] if isinstance(item.get("source"), dict) else {}), **item}
        prof = merged.get("cargoProfile") if isinstance(merged.get("cargoProfile"), dict) else {}
        p_ori = prof.get("orientationPolicy") if isinstance(prof.get("orientationPolicy"), dict) else {}
        p_stk = prof.get("stackPolicy") if isinstance(prof.get("stackPolicy"), dict) else {}
        p_cmp = prof.get("compressionPolicy") if isinstance(prof.get("compressionPolicy"), dict) else {}
        p_zon = prof.get("zonePolicy") if isinstance(prof.get("zonePolicy"), dict) else {}
        p_hnd = prof.get("handlingPolicy") if isinstance(prof.get("handlingPolicy"), dict) else {}
        p_rul = merged.get("placement_rules") if isinstance(merged.get("placement_rules"), dict) else {}

        sku_id = str(_pick(merged, "sku", "sku_id", "id") or f"SKU-{idx + 1:02d}")
        name = str(_pick(merged, "name") or sku_id)
        req_text = str(_pick(merged, "requirement") or "")

        raw_ori = _pick(merged, "allowedOrientation", "allowed_orientation")
        allowed_ori = str(raw_ori).strip().lower() if raw_ori is not None else ""
        raw_keep = _pick(merged, "keepUpright", "keep_upright")
        if raw_keep is None:
            raw_keep = p_rul["upright_only"] if "upright_only" in p_rul else p_hnd.get("keepUpright")
        raw_up = _pick(merged, "allowUpright", "allow_upright")
        raw_flat = _pick(merged, "allowFlat", "allow_flat")
        raw_perm = _pick(merged, "topStackPermission", "top_stack_permission") or p_stk.get("topStackPermission")
        top_perm = str(raw_perm).strip().upper() if raw_perm is not None else ""

        stk_in = {**merged, "name": name, "requirement": req_text}
        for rk, mk in (("must_be_on_floor", "mustBeOnFloor"), ("allow_stacking_on_top", "allowStackingOnTop"), ("max_stack_layers", "maxStackLayers")):
            if rk in p_rul and mk not in stk_in:
                stk_in[mk] = p_rul[rk]
        parsed_stk = InputNormalizer.parse_stacking_policy(stk_in)
        raw_floor = _pick(merged, "mustBeOnFloor", "must_be_on_floor")
        must_floor = bool(raw_floor) if raw_floor is not None else (bool(p_stk["mustBeOnFloor"]) if "mustBeOnFloor" in p_stk else parsed_stk.must_be_on_floor)
        if top_perm in ("FORBIDDEN", "SELF_ONLY", "ALLOW_ALL"):
            allow_top = top_perm == "ALLOW_ALL"
        elif p_stk.get("allowStackingOnTop") is not None and _pick(merged, "allowStackingOnTop", "allow_stacking_on_top") is None:
            allow_top = bool(p_stk["allowStackingOnTop"])
        else:
            allow_top = parsed_stk.allow_stacking_on_top
        max_layers = _to_num(_pick(merged, "maxStackLayers", "max_stack_layers", "max_stack") or p_stk.get("maxStackLayers"), int)

        raw_bear = _pick(merged, "maxBearingKg", "max_bearing_kg", "maxStackWeight")
        raw_bear = raw_bear if raw_bear is not None else (_pick(p_cmp, "maxTopLoad") if _pick(p_cmp, "maxTopLoad") is not None else _pick(p_stk, "maxBearingKg"))
        raw_pres = _pick(merged, "maxPressureKgM2", "max_pressure_kg_m2")
        raw_pres = raw_pres if raw_pres is not None else (_pick(p_cmp, "maxPressureKgM2") or _pick(p_stk, "maxPressureKgM2"))

        raw_zone = _pick(merged, "targetZone", "target_zone", "zone") or p_rul.get("zone_preference")
        z_tokens = {str(raw_zone).strip().upper()} if raw_zone else set()
        for zl in (p_zon.get("required") or (), p_zon.get("preferred") or ()):
            z_tokens.update(str(v).strip().upper() for v in zl)
        parsed_zone, _ = InputNormalizer.parse_zone_and_roles(req_text)
        raw_side = _pick(merged, "allowSide", "allow_side")
        allow_side = (allowed_ori == "any") if raw_side is None else bool(raw_side)
        max_bearing_kg = _to_num(raw_bear, float)

        errs, warns = _inspect_facts(
            sku_id, name, _extract_raw_dims(merged), container_dims,
            allowed_ori=allowed_ori,
            allow_upright=(allowed_ori != "flat_only") if raw_up is None else bool(raw_up),
            allow_flat=(allowed_ori in ("allow_flat", "flat_only", "any")) if raw_flat is None else bool(raw_flat),
            allow_side=allow_side,
            keep_upright=bool(raw_keep),
            flat_only_on_top=bool(_pick(merged, "flatOnlyOnTop", "flat_only_on_top") or p_ori.get("flatOnlyOnTop")),
            max_flat_layers=_to_num(_pick(merged, "maxFlatLayers", "max_flat_layers", "max_flat_stack_layers") or p_ori.get("maxFlatLayers"), int),
            must_be_on_floor=must_floor, top_perm=top_perm, allow_top=allow_top,
            max_stack_layers=max_layers if max_layers is not None else parsed_stk.max_stack_layers,
            is_fragile=bool(_pick(merged, "fragile") or p_hnd.get("fragile") or _FRAGILE_RE.search(f"{name} {req_text}")),
            max_bearing_kg=max_bearing_kg,
            has_bearing_limit=(max_bearing_kg is not None) or (_to_num(raw_pres, float) is not None),
            unit_weight_kg=_extract_raw_weight(merged),
            unload_stop=_to_num(_pick(merged, "unloadStop", "unload_stop"), int),
            is_rear_zone=("REAR" in z_tokens) or (parsed_zone == ZoneType.REAR),
            is_door_zone=("DOOR" in z_tokens) or (parsed_zone == ZoneType.DOOR),
        )
        errors.extend(errs)
        warnings.extend(warns)

    return _build_report(errors, warnings)


def inspect_cargo_rule_conflicts(
    cargo_skus: Optional[Sequence[CargoSKU]],
    container: Any = None,
) -> Dict[str, Any]:
    """对规范化后的 CargoSKU 对象列表执行只读规则冲突诊断。"""
    container_dims = _resolve_container_dims(container)
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    for sku in cargo_skus or ():
        ori, stk, prof = sku.orientation_policy, sku.stacking_policy, sku.cargo_profile
        hp = prof.handling_policy if prof is not None else None
        keep_up = bool(hp.keep_upright) if hp is not None else (ori.allow_upright and not ori.allow_flat and not ori.allow_side)
        allowed_ori = "flat_only" if (not ori.allow_upright and ori.allow_flat) else ("upright" if (ori.allow_upright and not ori.allow_flat and not ori.allow_side) else "")
        top_perm = "SELF_ONLY" if (not stk.allow_stacking_on_top and stk.stack_on_self) else ("FORBIDDEN" if not stk.allow_stacking_on_top else "ALLOW_ALL")
        zones = {sku.target_zone} if sku.target_zone is not None else set()
        if prof is not None:
            zones.update(prof.zone_policy.required)
            zones.update(prof.zone_policy.preferred)

        errs, warns = _inspect_facts(
            sku.sku_id, sku.name, (float(sku.box.x), float(sku.box.y), float(sku.box.z)), container_dims,
            allowed_ori=allowed_ori, allow_upright=ori.allow_upright, allow_flat=ori.allow_flat,
            allow_side=ori.allow_side,
            keep_upright=keep_up, flat_only_on_top=ori.flat_only_on_top, max_flat_layers=ori.max_flat_stack_layers,
            must_be_on_floor=stk.must_be_on_floor, top_perm=top_perm, allow_top=stk.allow_stacking_on_top,
            max_stack_layers=stk.max_stack_layers,
            is_fragile=(sku.cargo_class == CargoClass.FRAGILE or (hp is not None and hp.fragile) or bool(_FRAGILE_RE.search(f"{sku.name} {sku.source_requirement_text}"))),
            max_bearing_kg=stk.max_bearing_kg,
            has_bearing_limit=(stk.max_bearing_kg is not None or stk.max_pressure_kg_m2 is not None),
            unit_weight_kg=float(sku.weight_kg) if sku.weight_kg > 0 else None,
            unload_stop=sku.unload_stop,
            is_rear_zone=(ZoneType.REAR in zones),
            is_door_zone=(ZoneType.DOOR in zones),
        )
        errors.extend(errs)
        warnings.extend(warns)

    return _build_report(errors, warnings)
