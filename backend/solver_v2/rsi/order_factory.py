"""
虚拟货单工厂（Virtual Order Factory）。

用途：
- 没有更多真实脱敏货单时，按**发货方（客户）视角**生成物理合理、100% 可复现的虚拟货单；
- 一张货单 = 一个发货方画像 + 一次混装（多货类混合），装柜率由商业逻辑决定；
- 补掉现有题库的覆盖盲区：现有 dev/val/frozen 共 80 题里，载重瓶颈 0 题、
  货量比只在 0.70~1.35、密度只在 121~256 kg/m³、没有一道 UB≤60% 的难题。

方法论红线（重要）：
- **不按 RSI 的 6 个场景阈值反向定制数据**。场景分布是生成结果被分类器判出来的，
  用来观察"我们以为的货类结构和真实订舱结构差多远"；如果模型适应不了，那是模型与
  考题设计的问题，不该靠把数据改得更容易来掩盖；
- 因此本模块不提供"指定生成某场景"的能力。需要按场景评估时，用 `score_case()`
  对已有货单做分层统计，而不是改变生成分布。

为什么不是"让大模型逐单编"：
- 大模型保证不了物理可行（箱子比柜大）、无法复现、也没有覆盖度承诺；
- 大模型适合**一次性**提出新的发货方画像与参数区间，由人评审后固化进 SHIPPER_PROFILES。

关键设计：
- `TRAIN_SEED_RANGE` 与 `BLIND_SEED_RANGE` 严格不相交；训练只准用前者，盲测只用后者；
- 每个货单都能被 `compute_bounds()` 打出紧上界，**不需要真实标签**就能算 gap，
  这是虚拟数据能用于进化的根本前提。

输入/输出：
- 输入：seed（或批量 count + seed_base）、可选 profile 强制指定发货方画像
- 输出：与 `InputAdapter.parse_container / parse_cargo_list` 兼容的货单字典

被谁调用：
- scripts/rsi_order_factory.py（覆盖度报告与落盘）、后续 RSI dev 题池扩容
"""
from __future__ import annotations

import os
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.rsi.order_spec import (
    ARCHETYPES,
    BLIND_SEED_RANGE,
    CONTAINERS,
    DOOR_BUFFER,
    REQUIREMENT_ZH,
    SHIPPER_PROFILES,
    TRAIN_SEED_RANGE,
)

PROFILE_NAMES: Tuple[str, ...] = tuple(SHIPPER_PROFILES)

# 单柜总件数量级上限。真实整柜装柜单的件数是有上限的（万件级只可能是整托集货，
# 不会是一颗颗散件），而求解器的步数预算按"件数 × 160"放大——件数失控会让单次
# 评测飙到两百万步，实测把单个周期拖到 62 分钟。
MAX_TOTAL_UNITS = int(os.environ.get("RSI_VOF_MAX_UNITS") or 2500)


def _pick_weighted(rng: random.Random, pairs: Sequence[Tuple[str, float]]) -> str:
    point = rng.random()
    acc = 0.0
    for name, weight in pairs:
        acc += weight
        if point <= acc:
            return name
    return pairs[-1][0]


def _rand_dim(rng: random.Random, lo: float, hi: float) -> float:
    return round(rng.uniform(lo, hi), 3)


def _make_item(rng: random.Random, idx: int, archetype: str,
               container_inner: Sequence[float], elastic_prob: float) -> Dict[str, Any]:
    """按原型逐轴采样单个 SKU，每轴都夹到柜内尺寸以内。"""
    spec = ARCHETYPES[archetype]
    dims = spec["dims"]
    length = _rand_dim(rng, dims["l"][0], min(dims["l"][1], float(container_inner[0])))
    width = _rand_dim(rng, dims["w"][0], min(dims["w"][1], float(container_inner[1])))
    height = _rand_dim(rng, dims["h"][0], min(dims["h"][1], float(container_inner[2])))

    d_lo, d_hi = spec["density"]
    weight = max(0.05, round(length * width * height * rng.uniform(d_lo, d_hi), 4))
    elastic = bool(rng.random() < float(elastic_prob))

    item: Dict[str, Any] = {
        "sku": f"VOF-{idx:03d}",
        "name": f"{archetype}-{idx:02d}",
        "dimensions": {"length": round(max(length, width), 3),
                       "width": round(min(length, width), 3), "height": height},
        "weightKg": weight,
        "quantity": 1,
        "isElastic": elastic,
        "requirement": "" if elastic else REQUIREMENT_ZH.get(archetype, ""),
        "archetype": archetype,
    }
    for key, value in (spec["flags"] or {}).items():
        item[key] = value
    return item


def _scale_quantities(rng: random.Random, templates: List[Dict[str, Any]], target_volume: float,
                      payload_kg: float, weight_mode: str,
                      container_vol: float) -> List[Dict[str, Any]]:
    """把单件模板按随机权重放大到目标总体积，再按负重模式校准总重。

    单件体积可能本身就接近柜容积（超长/超大件），此时按体积贡献裁剪条目数，
    避免造出"88 个 4 米框架塞进 20GP"这种体积爆炸的无效货单。
    """
    shares = [rng.uniform(0.3, 1.7) for _ in templates]
    unit_vols = [max(t["dimensions"]["length"] * t["dimensions"]["width"] * t["dimensions"]["height"], 1e-6)
                 for t in templates]

    order = sorted(range(len(templates)), key=lambda i: -unit_vols[i])
    kept: List[int] = []
    used = 0.0
    for i in order:
        if kept and used + unit_vols[i] > target_volume * 1.15:
            continue
        kept.append(i)
        used += unit_vols[i]
    kept.sort()
    templates = [templates[i] for i in kept]
    shares = [shares[i] for i in kept]
    unit_vols = [unit_vols[i] for i in kept]

    share_sum = sum(shares) or 1.0
    manifest: List[Dict[str, Any]] = []
    for idx, (tpl, share, unit_vol) in enumerate(zip(templates, shares, unit_vols), start=1):
        qty = max(0, int(round(target_volume * (share / share_sum) / unit_vol)))
        if qty <= 0:
            continue
        item = dict(tpl)
        item["sku"] = f"VOF-{idx:03d}"
        item["quantity"] = qty
        manifest.append(item)
    if not manifest:
        biggest = max(range(len(templates)), key=lambda i: unit_vols[i])
        item = dict(templates[biggest])
        item["sku"] = "VOF-001"
        item["quantity"] = 1
        manifest = [item]

    total_w = sum(it["weightKg"] * it["quantity"] for it in manifest)
    # 关键：重量不能靠「把货改轻」来凑，真实发货方是按柜的瓶颈减数量。
    # 因此这里只调数量，密度保持物理真实——这样载重瓶颈才会自然出现。
    if total_w > 0:
        if weight_mode == "normal":
            target_w = min(total_w, payload_kg * 0.95)
        elif weight_mode == "weight_bound":
            target_w = payload_kg * rng.uniform(0.88, 0.99)
        else:
            target_w = payload_kg * rng.uniform(1.0, 1.6)
        qty_ratio = target_w / total_w
        # 轻泡货按载重"加量"会把体积顶爆（实测到过 5.5 倍柜容），必须用体积封顶
        cargo_vol = sum(it["dimensions"]["length"] * it["dimensions"]["width"]
                        * it["dimensions"]["height"] * it["quantity"] for it in manifest)
        if cargo_vol > 0:
            qty_ratio = min(qty_ratio, container_vol * 1.8 / cargo_vol)
        if abs(qty_ratio - 1.0) > 1e-3:
            for it in manifest:
                scaled = int(round(it["quantity"] * qty_ratio))
                it["quantity"] = max(1, scaled)
    total_units = sum(int(it["quantity"]) for it in manifest)
    if total_units > MAX_TOTAL_UNITS > 0:
        # 超量时按比例减件（不放大单件体积），宁可装不满也不造出不真实的件数
        scale = MAX_TOTAL_UNITS / float(total_units)
        for it in manifest:
            it["quantity"] = max(1, int(round(it["quantity"] * scale)))
    return manifest


def generate_order(seed: int, *, profile: Optional[str] = None,
                   volume_ratio: Optional[float] = None) -> Dict[str, Any]:
    """按发货方画像生成一张虚拟货单（同 seed 100% 可复现）。"""
    rng = random.Random(int(seed))
    if profile is None:
        profile = _pick_weighted(rng, [(n, SHIPPER_PROFILES[n]["weight"]) for n in PROFILE_NAMES])
    if profile not in SHIPPER_PROFILES:
        raise ValueError(f"未知发货方画像: {profile!r}，可选 {sorted(SHIPPER_PROFILES)}")
    prof = SHIPPER_PROFILES[profile]

    container_code = _pick_weighted(rng, prof["containers"])
    inner = CONTAINERS[container_code]["inner"]
    payload = CONTAINERS[container_code]["payload"]
    container_vol = inner[0] * inner[1] * inner[2]

    ratio = float(volume_ratio) if volume_ratio is not None else rng.uniform(*prof["fill"])
    sku_count = max(1, int(round(rng.uniform(*prof["sku"]))))
    # 负重模式由画像结构性决定：工业设备/建材容易载重受限，电商小件几乎不会
    heavy_profile = profile in ("industrial_equipment", "building_materials")
    if heavy_profile:
        weight_mode = _pick_weighted(rng, [("normal", 0.4), ("weight_bound", 0.4), ("weight_overbook", 0.2)])
    else:
        weight_mode = _pick_weighted(rng, [("normal", 0.78), ("weight_bound", 0.15), ("weight_overbook", 0.07)])

    mix = list(prof["mix"].items())
    templates = [_make_item(rng, i, _pick_weighted(rng, mix), inner, float(prof["elastic"]))
                 for i in range(1, sku_count + 1)]
    manifest = _scale_quantities(rng, templates, container_vol * ratio, payload, weight_mode,
                                 container_vol)

    stops_used = 0
    if rng.random() < float(prof["multistop_p"]) and manifest:
        stops_used = rng.randint(2, 4)
        for i, item in enumerate(manifest):
            item["unloadStop"] = 1 + (i % stops_used)

    if rng.random() < float(prof["door_seal_p"]) and manifest:
        door = dict(DOOR_BUFFER)
        door["dimensions"] = dict(DOOR_BUFFER["dimensions"])
        door["quantity"] = max(4, int(round(container_vol * ratio * 0.03 / 0.069)))
        manifest.append(door)

    return {
        "case_id": f"vof_{profile}_{container_code.lower()}_s{int(seed)}",
        "family": "virtual_order",
        "seed": int(seed),
        "container": {"code": container_code, "inner": {"x": inner[0], "y": inner[1], "z": inner[2]},
                      "maxPayloadKg": payload},
        "manifest": manifest,
        "meta": {"profile": profile, "profile_label_zh": prof["label_zh"],
                 "weight_mode": weight_mode, "target_volume_ratio": round(ratio, 4),
                 "stops": stops_used, "sku_count": len(manifest)},
    }


def score_case(case: Dict[str, Any]) -> Dict[str, Any]:
    """用引擎自身的紧上界与场景分类给虚拟货单打分（无需真实标签）。"""
    from backend.solver_v2.api.adapter import InputAdapter
    from backend.solver_v2.engine.bounds import compute_bounds
    from backend.solver_v2.engine.router import extract_manifest_features
    from backend.solver_v2.rsi.genome import classify_manifest_niche

    cspec = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    bounds = compute_bounds(cspec, skus)
    c_vol = max(float(cspec.volume), 1e-9)
    cargo_vol = sum(float(s.box.volume) * int(s.quantity.required) for s in skus)
    weight = sum(float(s.weight_kg) * int(s.quantity.required) for s in skus)
    elastic = sum(1 for s in skus if s.quantity.is_elastic)
    return {
        "case_id": case.get("case_id"),
        "profile": (case.get("meta") or {}).get("profile"),
        "niche": classify_manifest_niche(extract_manifest_features(cspec, skus)),
        "sku_count": len(skus),
        "volume_ratio": round(cargo_vol / c_vol, 4),
        "density_kg_m3": round(weight / cargo_vol, 2) if cargo_vol > 0 else 0.0,
        "elastic_ratio": round(elastic / max(1, len(skus)), 4),
        "binding": str(bounds.binding),
        "ub_util_pct": round(float(bounds.ub_util_pct), 4),
        "payload_ratio": round(weight / max(1.0, float(cspec.max_payload_kg)), 4),
    }


def generate_batch(count: int, *, seed_base: int = TRAIN_SEED_RANGE[0],
                   span: Optional[Tuple[int, int]] = TRAIN_SEED_RANGE) -> List[Dict[str, Any]]:
    """批量生成货单；span 强制校验种子区间（防训练污染盲测集）。"""
    if span is not None:
        lo, hi = span
        if not (lo <= int(seed_base) and int(seed_base) + int(count) - 1 <= hi):
            raise ValueError(f"种子区间越界：请求 {seed_base}..{seed_base + count - 1}，允许 {lo}..{hi}")
    return [generate_order(int(seed_base) + i) for i in range(int(count))]


def coverage_report(cases: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """统计虚拟货单的参数覆盖度与**自然产生**的场景分布，用于对照题库盲区。"""
    scored = [score_case(c) for c in cases]
    if not scored:
        return {"cases": 0}

    def _spread(key: str) -> Dict[str, float]:
        values = sorted(float(s[key]) for s in scored)
        return {"min": round(values[0], 3), "p50": round(values[len(values) // 2], 3),
                "max": round(values[-1], 3)}

    bindings: Dict[str, int] = {}
    niches: Dict[str, int] = {}
    profiles: Dict[str, int] = {}
    for s in scored:
        bindings[s["binding"]] = bindings.get(s["binding"], 0) + 1
        niches[s["niche"]] = niches.get(s["niche"], 0) + 1
        profiles[str(s["profile"])] = profiles.get(str(s["profile"]), 0) + 1
    return {
        "cases": len(scored),
        "volume_ratio": _spread("volume_ratio"),
        "density_kg_m3": _spread("density_kg_m3"),
        "elastic_ratio": _spread("elastic_ratio"),
        "sku_count": _spread("sku_count"),
        "ub_util_pct": _spread("ub_util_pct"),
        "payload_ratio": _spread("payload_ratio"),
        "binding": bindings,
        "niches_natural": niches,
        "profiles": profiles,
        "hard_cases_ub_le_60": sum(1 for s in scored if float(s["ub_util_pct"]) <= 60.0),
        "weight_bound_cases": bindings.get("weight", 0),
    }
