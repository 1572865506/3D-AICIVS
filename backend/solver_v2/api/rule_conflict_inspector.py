"""
货单与 SKU 装柜规则冲突只读预检器（Rule Conflict Inspector）。

对原始货单字典（raw_items）或规范化 CargoSKU 列表执行只读 6 类规则冲突诊断：
ERR_ORI_CONFLICT、WARN_DEAD_FLAT_PARAM、WARN_COLUMN_LOCK、
WARN_FORBIDDEN_LAYERS、WARN_FRAGILE_UNPROTECTED、WARN_ZONE_STOP_CONFLICT。
"""
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.api.adapter import InputNormalizer
from backend.solver_v2.domain.models import CargoClass, CargoSKU, ZoneType

DEFAULT_CONTAINER_LZ = 2.698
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


def _resolve_container_height(container: Any) -> float:
    """解析容器内高 Lz（米），缺失或非法时回退至默认 2.698m。"""
    if container is None:
        return DEFAULT_CONTAINER_LZ
    lz = getattr(container, "Lz", None)
    if lz is None and getattr(container, "inner_dim", None) is not None:
        lz = getattr(container.inner_dim, "z", None)
    if lz is None and isinstance(container, dict):
        usable, inner = container.get("usable"), container.get("inner")
        if isinstance(usable, dict) and usable.get("H") is not None:
            lz = usable["H"]
        elif isinstance(inner, dict) and inner.get("z") is not None:
            lz = inner["z"]
        else:
            lz = _pick(container, "Lz", "H", "z", "height")
    val = _to_num(lz, float)
    return val if (val is not None and val > 0) else DEFAULT_CONTAINER_LZ


def _extract_raw_height(merged: Dict[str, Any]) -> Optional[float]:
    dims = merged.get("dimensions")
    raw_h = dims.get("height") if isinstance(dims, dict) else None
    h = _to_num(raw_h if raw_h is not None else _pick(merged, "h", "z", "height"), float)
    return h if (h is not None and h > 0) else None


def _inspect_facts(
    sku_id: str, name: str, box_h: Optional[float], container_lz: float, *,
    allowed_ori: str, allow_upright: bool, allow_flat: bool, keep_upright: bool,
    flat_only_on_top: bool, max_flat_layers: Optional[int], must_be_on_floor: bool,
    top_perm: str, allow_top: bool, max_stack_layers: Optional[int],
    is_fragile: bool, has_bearing_limit: bool, unload_stop: Optional[int], is_rear_zone: bool,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """对单个 SKU 的归一化规则事实执行 6 类冲突检测。"""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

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

    return errors, warnings


def inspect_manifest_rule_conflicts(
    raw_items: Optional[Sequence[Dict[str, Any]]],
    container: Any = None,
) -> Dict[str, Any]:
    """对原始前端/API 货单列表执行 6 类只读规则冲突诊断。"""
    container_lz = _resolve_container_height(container)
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

        errs, warns = _inspect_facts(
            sku_id, name, _extract_raw_height(merged), container_lz,
            allowed_ori=allowed_ori,
            allow_upright=(allowed_ori != "flat_only") if raw_up is None else bool(raw_up),
            allow_flat=(allowed_ori in ("allow_flat", "flat_only", "any")) if raw_flat is None else bool(raw_flat),
            keep_upright=bool(raw_keep),
            flat_only_on_top=bool(_pick(merged, "flatOnlyOnTop", "flat_only_on_top") or p_ori.get("flatOnlyOnTop")),
            max_flat_layers=_to_num(_pick(merged, "maxFlatLayers", "max_flat_layers", "max_flat_stack_layers") or p_ori.get("maxFlatLayers"), int),
            must_be_on_floor=must_floor, top_perm=top_perm, allow_top=allow_top,
            max_stack_layers=max_layers if max_layers is not None else parsed_stk.max_stack_layers,
            is_fragile=bool(_pick(merged, "fragile") or p_hnd.get("fragile") or _FRAGILE_RE.search(f"{name} {req_text}")),
            has_bearing_limit=(_to_num(raw_bear, float) is not None) or (_to_num(raw_pres, float) is not None),
            unload_stop=_to_num(_pick(merged, "unloadStop", "unload_stop"), int),
            is_rear_zone=("REAR" in z_tokens) or (parsed_zone == ZoneType.REAR),
        )
        errors.extend(errs)
        warnings.extend(warns)

    return _build_report(errors, warnings)


def inspect_cargo_rule_conflicts(
    cargo_skus: Optional[Sequence[CargoSKU]],
    container: Any = None,
) -> Dict[str, Any]:
    """对规范化后的 CargoSKU 对象列表执行 6 类只读规则冲突诊断。"""
    container_lz = _resolve_container_height(container)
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
            sku.sku_id, sku.name, float(sku.box.z), container_lz,
            allowed_ori=allowed_ori, allow_upright=ori.allow_upright, allow_flat=ori.allow_flat,
            keep_upright=keep_up, flat_only_on_top=ori.flat_only_on_top, max_flat_layers=ori.max_flat_stack_layers,
            must_be_on_floor=stk.must_be_on_floor, top_perm=top_perm, allow_top=stk.allow_stacking_on_top,
            max_stack_layers=stk.max_stack_layers,
            is_fragile=(sku.cargo_class == CargoClass.FRAGILE or (hp is not None and hp.fragile) or bool(_FRAGILE_RE.search(f"{sku.name} {sku.source_requirement_text}"))),
            has_bearing_limit=(stk.max_bearing_kg is not None or stk.max_pressure_kg_m2 is not None),
            unload_stop=sku.unload_stop, is_rear_zone=(ZoneType.REAR in zones),
        )
        errors.extend(errs)
        warnings.extend(warns)

    return _build_report(errors, warnings)
