"""
参数化确定性泛化货单生成器（P0）。

用途：
- 按 seed 100% 可复现地合成多异构度、多柜型、工业混合约束与欠载刚性测试实例；
- 输出格式与生产 InputAdapter.parse_container / parse_cargo_list 完全兼容。

输入/输出：
- 输入：family（场景族）、seed（随机种子）、container_type（可选柜型覆盖）
- 输出：包含 case_id、family、seed、container、manifest、meta 的字典

被谁调用：
- bench/suites/build_suites.py、tests/test_p0_engine_contract.py
"""
import random
from typing import Any, Dict, List, Optional, Tuple

CONTAINER_SPECS: Dict[str, Dict[str, Any]] = {
    "20GP": {"code": "20GP", "inner": {"x": 5.898, "y": 2.352, "z": 2.393}, "maxPayloadKg": 21700.0},
    "40GP": {"code": "40GP", "inner": {"x": 12.032, "y": 2.352, "z": 2.393}, "maxPayloadKg": 26500.0},
    "40HQ": {"code": "40HQ", "inner": {"x": 12.032, "y": 2.352, "z": 2.698}, "maxPayloadKg": 26500.0},
    "45HQ": {"code": "45HQ", "inner": {"x": 13.556, "y": 2.352, "z": 2.698}, "maxPayloadKg": 27600.0},
}

BR_SKU_COUNTS: Dict[str, int] = {"br_low": 3, "br_mid": 8, "br_high": 20, "br_extreme": 50}

SUPPORTED_FAMILIES: Tuple[str, ...] = (
    "br_low",
    "br_mid",
    "br_high",
    "br_extreme",
    "industrial_mixed",
    "multistop_and_long",
    "underfilled_rigid",
)


def _container_volume(spec: Dict[str, Any]) -> float:
    inner = spec["inner"]
    return float(inner["x"]) * float(inner["y"]) * float(inner["z"])


def _rand_dim(rng: random.Random, lo: float, hi: float) -> float:
    return round(rng.uniform(lo, hi), 3)


def _build_item(
    idx: int,
    name: str,
    length: float,
    width: float,
    height: float,
    weight_kg: float,
    quantity: int,
    *,
    is_elastic: bool = False,
    requirement: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "sku": f"GEN-{idx:03d}",
        "name": name,
        "dimensions": {
            "length": round(max(length, width), 3),
            "width": round(min(length, width), 3),
            "height": round(height, 3),
        },
        "weightKg": round(max(0.5, weight_kg), 2),
        "quantity": max(1, int(quantity)),
        "isElastic": bool(is_elastic),
        "requirement": requirement,
    }
    if extra:
        item.update(extra)
    return item


def _scale_quantities_to_volume(
    rng: random.Random,
    templates: List[Dict[str, Any]],
    target_volume: float,
    max_payload_kg: float,
) -> List[Dict[str, Any]]:
    """按随机权重分配各 SKU 目标体积，确保总量稳定落在目标倍率且不超载重。"""
    weights = [rng.uniform(0.4, 1.8) for _ in templates]
    w_sum = sum(weights) or 1.0
    manifest: List[Dict[str, Any]] = []
    for idx, (tpl, w) in enumerate(zip(templates, weights), start=1):
        d = tpl["dimensions"]
        unit_vol = d["length"] * d["width"] * d["height"]
        qty = max(1, int(round(target_volume * (w / w_sum) / max(unit_vol, 1e-5))))
        item = dict(tpl)
        item["sku"] = f"GEN-{idx:03d}"
        item["quantity"] = qty
        manifest.append(item)

    total_w = sum(it["weightKg"] * it["quantity"] for it in manifest)
    cap_w = max_payload_kg * 0.88
    if total_w > cap_w and total_w > 0:
        ratio = cap_w / total_w
        for it in manifest:
            it["weightKg"] = round(max(0.5, it["weightKg"] * ratio), 2)
    return manifest


def _gen_br_family(rng: random.Random, family: str, container: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成对应 BR1-BR15 异构度分布的标准纸箱货单（总体积 1.15~1.35x 柜容积）。"""
    sku_count = BR_SKU_COUNTS[family]
    target_vol = _container_volume(container) * rng.uniform(1.15, 1.35)
    templates: List[Dict[str, Any]] = []
    for i in range(sku_count):
        l = _rand_dim(rng, 0.30, 1.15)
        w = _rand_dim(rng, 0.25, min(l, 0.85))
        h = _rand_dim(rng, 0.22, 0.90)
        wt = l * w * h * rng.uniform(120.0, 280.0)
        templates.append(_build_item(
            i + 1, f"标准纸箱-{i + 1:02d}", l, w, h, wt, 1,
            is_elastic=(i >= max(1, int(sku_count * 0.7))),
            extra={"allowFlat": bool(rng.random() < 0.35)},
        ))
    return _scale_quantities_to_volume(rng, templates, target_vol, container["maxPayloadKg"])


def _gen_industrial_mixed(rng: random.Random, container: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成重轻混装 + 易碎显示器 + 门封货单。"""
    target_vol = _container_volume(container) * rng.uniform(1.02, 1.18)
    fragile_extra = {"keepUpright": True, "allowFlat": False, "allowSide": False, "allowStackingOnTop": False}
    templates: List[Dict[str, Any]] = [
        _build_item(1, "重型电源模块", _rand_dim(rng, 0.55, 0.80), _rand_dim(rng, 0.40, 0.55),
                    _rand_dim(rng, 0.38, 0.52), rng.uniform(32.0, 48.0), 1,
                    extra={"mustBeOnFloor": False, "maxStackLayers": 4}),
        _build_item(2, "五金机电箱", _rand_dim(rng, 0.60, 0.90), _rand_dim(rng, 0.42, 0.58),
                    _rand_dim(rng, 0.40, 0.55), rng.uniform(28.0, 42.0), 1,
                    extra={"maxStackLayers": 4}),
        _build_item(3, "精密液晶显示器-27寸", _rand_dim(rng, 0.68, 0.78), _rand_dim(rng, 0.18, 0.24),
                    _rand_dim(rng, 0.48, 0.58), rng.uniform(7.5, 11.5), 1,
                    requirement="易碎品，必须竖放，顶部不可重压", extra=dict(fragile_extra)),
        _build_item(4, "精密液晶显示器-32寸", _rand_dim(rng, 0.80, 0.92), _rand_dim(rng, 0.20, 0.26),
                    _rand_dim(rng, 0.55, 0.65), rng.uniform(10.0, 15.0), 1,
                    requirement="易碎品，必须竖放，顶部不可重压", extra=dict(fragile_extra)),
        _build_item(5, "标准配件箱-A", _rand_dim(rng, 0.45, 0.65), _rand_dim(rng, 0.32, 0.45),
                    _rand_dim(rng, 0.30, 0.45), rng.uniform(8.0, 14.0), 1, extra={"allowFlat": True}),
        _build_item(6, "轻质塑料件-B", _rand_dim(rng, 0.50, 0.72), _rand_dim(rng, 0.35, 0.48),
                    _rand_dim(rng, 0.35, 0.50), rng.uniform(5.0, 9.5), 1,
                    is_elastic=True, extra={"allowFlat": True}),
        _build_item(7, "门区缓冲轻箱", _rand_dim(rng, 0.42, 0.58), _rand_dim(rng, 0.32, 0.42),
                    _rand_dim(rng, 0.30, 0.42), rng.uniform(6.0, 10.0), 1,
                    is_elastic=True, requirement="门区封门缓冲件",
                    extra={"allowDoorZone": True, "placement_rules": {"zone_preference": "DOOR", "is_door_stopper": True}}),
    ]
    return _scale_quantities_to_volume(rng, templates, target_vol, container["maxPayloadKg"])


def _gen_multistop_and_long(rng: random.Random, container: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成多站卸货（1~3 站）+ 超长/超高异形件货单。"""
    target_vol = _container_volume(container) * rng.uniform(0.95, 1.15)
    c_h = float(container["inner"]["z"])
    templates: List[Dict[str, Any]] = [
        _build_item(1, "超长型材箱", _rand_dim(rng, 1.85, 2.35), _rand_dim(rng, 0.38, 0.52),
                    _rand_dim(rng, 0.35, 0.48), rng.uniform(35.0, 52.0), 1,
                    extra={"unloadStop": 3, "keepUpright": True}),
        _build_item(2, "超高机柜箱", _rand_dim(rng, 0.85, 1.10), _rand_dim(rng, 0.65, 0.82),
                    _rand_dim(rng, min(1.75, c_h - 0.55), min(2.05, c_h - 0.30)), rng.uniform(55.0, 80.0), 1,
                    extra={"unloadStop": 3, "mustBeOnFloor": True, "keepUpright": True, "allowStackingOnTop": False}),
    ]
    for i in range(3, 9):
        stop = 1 if i >= 7 else (2 if i >= 5 else 3)
        l = _rand_dim(rng, 0.45, 0.85)
        w = _rand_dim(rng, 0.35, min(l, 0.62))
        h = _rand_dim(rng, 0.32, 0.65)
        wt = l * w * h * rng.uniform(130.0, 230.0)
        templates.append(_build_item(
            i, f"站点{stop}-标准件-{i:02d}", l, w, h, wt, 1,
            is_elastic=(i == 8), extra={"unloadStop": stop},
        ))
    return _scale_quantities_to_volume(rng, templates, target_vol, container["maxPayloadKg"])


def _gen_underfilled_rigid(rng: random.Random, container: Dict[str, Any]) -> List[Dict[str, Any]]:
    """生成欠载全刚性货单（总体积 0.70~0.90x 柜容积），考核 100% 装完率与规整度。"""
    target_vol = _container_volume(container) * rng.uniform(0.70, 0.90)
    sku_count = rng.randint(5, 10)
    templates: List[Dict[str, Any]] = []
    for i in range(sku_count):
        l = _rand_dim(rng, 0.42, 0.92)
        w = _rand_dim(rng, 0.32, min(l, 0.68))
        h = _rand_dim(rng, 0.30, 0.72)
        wt = l * w * h * rng.uniform(140.0, 240.0)
        templates.append(_build_item(i + 1, f"刚性订单箱-{i + 1:02d}", l, w, h, wt, 1, is_elastic=False))
    return _scale_quantities_to_volume(rng, templates, target_vol, container["maxPayloadKg"])


def generate_case(family: str, seed: int, container_type: Optional[str] = None) -> Dict[str, Any]:
    """按指定场景族与随机种子生成确定性测试实例（InputAdapter 直接兼容格式）。"""
    if family not in SUPPORTED_FAMILIES:
        raise ValueError(f"未知场景族: {family!r}，支持列表: {SUPPORTED_FAMILIES}")

    rng = random.Random(int(seed))
    if container_type is None:
        c_choices = ("20GP", "40GP", "40HQ", "45HQ")
        container_type = c_choices[int(seed) % len(c_choices)] if family == "industrial_mixed" else rng.choice(c_choices)
    if container_type not in CONTAINER_SPECS:
        raise ValueError(f"未知柜型: {container_type!r}")

    container = {
        "code": CONTAINER_SPECS[container_type]["code"],
        "inner": dict(CONTAINER_SPECS[container_type]["inner"]),
        "maxPayloadKg": CONTAINER_SPECS[container_type]["maxPayloadKg"],
    }
    if family in BR_SKU_COUNTS:
        manifest = _gen_br_family(rng, family, container)
    elif family == "industrial_mixed":
        manifest = _gen_industrial_mixed(rng, container)
    elif family == "multistop_and_long":
        manifest = _gen_multistop_and_long(rng, container)
    else:
        manifest = _gen_underfilled_rigid(rng, container)

    c_vol = _container_volume(container)
    cargo_vol = sum(
        m["dimensions"]["length"] * m["dimensions"]["width"] * m["dimensions"]["height"] * m["quantity"]
        for m in manifest
    )
    return {
        "case_id": f"{family}_{container_type.lower()}_s{int(seed)}",
        "family": family,
        "seed": int(seed),
        "container": container,
        "manifest": manifest,
        "meta": {
            "sku_count": len(manifest),
            "total_quantity": sum(int(m["quantity"]) for m in manifest),
            "container_volume_m3": round(c_vol, 4),
            "cargo_volume_m3": round(cargo_vol, 4),
            "volume_ratio": round(cargo_vol / max(c_vol, 1e-6), 4),
        },
    }
