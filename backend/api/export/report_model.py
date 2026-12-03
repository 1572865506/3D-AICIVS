"""装柜报告共享数据模型与无遗漏步骤切分引擎。

用途：兼容前后端多种装柜 payload，归一化为统一 mm/kg 内部模型，
计算 KPI、SKU 汇总、托盘明细、合规告警，并生成无遗漏 3~8 步装柜计划。
输入：payload (dict), locale ("zh-CN"|"en-US"), options (ExportOptions|dict|None)
输出：ReportModel 实例；调用方：pdf_diagrams.py、pdf_pages.py、pdf_builder.py。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .i18n import normalize_locale, tr
from .options import ExportOptions, clean_text, normalize_options


def _f(val: Any, default: float = 0.0) -> float:
    try: return float(val) if val is not None else default
    except (TypeError, ValueError): return default


def _i(val: Any, default: int = 0) -> int:
    try: return int(val) if val is not None else default
    except (TypeError, ValueError): return default


def _pick(d: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    return next((d[k] for k in keys if k in d and d[k] is not None), default)


def _to_mm(val: float, is_m: bool) -> float:
    return val * 1000.0 if is_m else val


@dataclass
class ContainerInfo:
    code: str; length_mm: float; width_mm: float; height_mm: float; max_payload_kg: float; door_zone_mm: float


@dataclass
class PlacedBox:
    idx: int; sku: str; sku_index: int
    x_mm: float; y_mm: float; z_mm: float; l_mm: float; w_mm: float; h_mm: float
    weight_kg: float; orientation: str; pallet_id: str = ""; stop_index: int = 1
    seq: Optional[int] = None; fragile: bool = False; upright: bool = False; step_index: int = 0


@dataclass
class SkuSummary:
    sku_index: int; sku: str; l_mm: float; w_mm: float; h_mm: float; unit_weight_kg: float
    requested_qty: int; placed_qty: int; shortage_qty: int
    total_weight_kg: float; volume_m3: float; volume_share_pct: float
    constraints: List[str] = field(default_factory=list)


@dataclass
class StepPlan:
    step_no: int; x_start_mm: float; x_end_mm: float; box_indices: List[int]
    count: int; total_weight_kg: float
    sku_breakdown: List[Tuple[int, str, int, str, float]]; notes: List[str]


@dataclass
class PalletSummary:
    pallet_id: str; box_count: int; total_weight_kg: float
    x_mm: float; y_mm: float; l_mm: float; w_mm: float; h_mm: float; skus: List[str]


@dataclass
class ReportMetrics:
    volume_util_pct: float; weight_util_pct: float; placed_count: int; requested_count: int
    total_weight_kg: float; used_vol_m3: float; container_vol_m3: float
    cog_mm: Tuple[float, float, float]; cog_offset_x_pct: float; cog_offset_y_pct: float
    door_gap_mm: float; door_sf: float; collisions: int; violations: int
    status: str; alerts: List[str]; pallet_count: int; axle_front_pct: float; axle_rear_pct: float


@dataclass
class ReportModel:
    locale: str; options: ExportOptions; generated_at: str; container: ContainerInfo
    boxes: List[PlacedBox]; skus: List[SkuSummary]; steps: List[StepPlan]
    pallets: List[PalletSummary]; metrics: ReportMetrics


def _extract_req_map(payload: Mapping[str, Any]) -> Dict[str, int]:
    req: Dict[str, int] = {}
    for key in ("skus", "cargo", "cargoItems", "requestedSkus", "skuSummary"):
        for item in (payload.get(key) if isinstance(payload.get(key), list) else []):
            if isinstance(item, Mapping):
                sku = clean_text(_pick(item, "skuId", "sku_id", "sku", "id", "name", default=""))
                qty = _i(_pick(item, "quantity", "qty", "requested", "required", "count"), 0)
                if sku and qty > 0: req[sku] = max(req.get(sku, 0), qty)
    return req


def _build_steps(boxes: List[PlacedBox], c_len_mm: float, door_zone_mm: float, loc: str) -> List[StepPlan]:
    """无遗漏步骤切分：loadingSequence 优先，否则按 X 纵深切分 3~8 步。"""
    n = len(boxes)
    if n == 0:
        return []
    target_k = 1 if n < 3 else min(8, max(3, int(round(c_len_mm / 1800.0))))
    has_seq = all(b.seq is not None for b in boxes)
    if has_seq:
        order = sorted(range(n), key=lambda i: (boxes[i].seq or 0, boxes[i].x_mm, boxes[i].z_mm, boxes[i].y_mm))
        k = min(target_k, n)
        groups = [order[(g * n) // k : ((g + 1) * n) // k] for g in range(k) if ((g + 1) * n) // k > (g * n) // k]
    else:
        min_x, max_x = min(b.x_mm for b in boxes), max(b.x_mm for b in boxes)
        span = max_x - min_x
        if span >= 1.0:
            step_w, buckets = span / target_k, {}
            for i, b in enumerate(boxes):
                bi = min(target_k - 1, max(0, int((b.x_mm - min_x) / step_w)))
                buckets.setdefault(bi, []).append(i)
            groups = [buckets[k] for k in sorted(buckets)]
        else:
            groups = []
        if len(groups) < 3 and n >= 3:
            order = sorted(range(n), key=lambda i: (boxes[i].x_mm, boxes[i].z_mm, boxes[i].y_mm))
            k = min(target_k, n)
            groups = [order[(g * n) // k : ((g + 1) * n) // k] for g in range(k) if ((g + 1) * n) // k > (g * n) // k]
        elif not groups:
            groups = [list(range(n))]

    steps: List[StepPlan] = []
    for s_idx, idxs in enumerate(groups):
        for bi in idxs:
            boxes[bi].step_index = s_idx
        xs0, xs1 = min(boxes[i].x_mm for i in idxs), max(boxes[i].x_mm + boxes[i].l_mm for i in idxs)
        sku_map: Dict[str, List[PlacedBox]] = {}
        for i in idxs:
            sku_map.setdefault(boxes[i].sku, []).append(boxes[i])
        breakdown = [
            (items[0].sku_index, sku_name, len(items), Counter(b.orientation for b in items).most_common(1)[0][0], sum(b.weight_kg for b in items))
            for sku_name, items in sorted(sku_map.items(), key=lambda kv: (-len(kv[1]), kv[1][0].sku_index))
        ]
        notes: List[str] = []
        if any(boxes[i].weight_kg >= 25.0 for i in idxs): notes.append(tr("note_heavy", loc))
        if any(boxes[i].fragile for i in idxs): notes.append(tr("note_fragile", loc))
        if any(boxes[i].upright for i in idxs): notes.append(tr("note_upright", loc))
        if xs1 >= c_len_mm - max(door_zone_mm, 1200.0): notes.append(tr("note_door", loc))
        if not notes: notes.append(tr("note_default", loc))
        steps.append(StepPlan(s_idx + 1, xs0, xs1, idxs, len(idxs), sum(boxes[i].weight_kg for i in idxs), breakdown, notes))
    return steps


def _build_pallets(payload: Mapping[str, Any], boxes: List[PlacedBox], is_m: bool) -> List[PalletSummary]:
    by_pid: Dict[str, List[PlacedBox]] = {}
    for b in boxes:
        if b.pallet_id:
            by_pid.setdefault(b.pallet_id, []).append(b)
    if by_pid:
        return [
            PalletSummary(
                pid, len(its), sum(b.weight_kg for b in its),
                min(b.x_mm for b in its), min(b.y_mm for b in its),
                max(b.x_mm + b.l_mm for b in its) - min(b.x_mm for b in its),
                max(b.y_mm + b.w_mm for b in its) - min(b.y_mm for b in its),
                max(b.z_mm + b.h_mm for b in its), sorted({b.sku for b in its}),
            )
            for pid, its in sorted(by_pid.items())
        ]
    raw_pallets = payload.get("pallets") or (payload.get("palletization") or {}).get("pallets") or []
    res: List[PalletSummary] = []
    for idx, rp in enumerate(raw_pallets if isinstance(raw_pallets, list) else []):
        if not isinstance(rp, Mapping): continue
        pos, dim = _pick(rp, "position", "pos", default=rp), _pick(rp, "dimensions", "dims", default=rp)
        res.append(PalletSummary(
            clean_text(_pick(rp, "palletId", "pallet_id", "id", default=f"PLT-{idx + 1}")),
            _i(_pick(rp, "boxCount", "count", "box_count"), 0),
            _f(_pick(rp, "weightKg", "weight_kg", "totalWeightKg", "weight"), 0.0),
            _to_mm(_f(pos.get("x"), 0.0), is_m), _to_mm(_f(pos.get("y"), 0.0), is_m),
            _to_mm(_f(_pick(dim, "L", "l", "length"), 1.2 if is_m else 1200.0), is_m),
            _to_mm(_f(_pick(dim, "W", "w", "width"), 1.0 if is_m else 1000.0), is_m),
            _to_mm(_f(_pick(dim, "H", "h", "height"), 1.2 if is_m else 1200.0), is_m),
            [clean_text(s) for s in (rp.get("skus") or []) if s],
        ))
    return res


def build_report_model(
    payload: Mapping[str, Any], locale: str = "zh-CN", options: Optional[ExportOptions | Mapping[str, Any]] = None
) -> ReportModel:
    """将前后端多种装柜 payload 归一化为共享 ReportModel（内部统一 mm / kg）。"""
    loc, opts, p = normalize_locale(locale), normalize_options(options), (payload or {})
    c_raw = p.get("container") or p.get("containerSpec") or p.get("container_spec") or {}
    u = c_raw.get("usable") or c_raw.get("dimensions") or c_raw
    raw_l = _f(_pick(u, "L", "Lx", "intL", "length", "length_mm"), 12.032)
    is_m = raw_l < 100.0
    dz_raw = _f(_pick(c_raw, "doorZoneLengthM", "door_zone_length_m", "door_zone_mm"), 1.2 if is_m else 1200.0)
    container = ContainerInfo(
        code=clean_text(_pick(c_raw, "code", "type", "name", default="40HQ"), max_len=32),
        length_mm=max(_to_mm(raw_l, is_m), 100.0),
        width_mm=max(_to_mm(_f(_pick(u, "W", "Ly", "intW", "width", "width_mm"), 2.352 if is_m else 2352.0), is_m), 100.0),
        height_mm=max(_to_mm(_f(_pick(u, "H", "Lz", "intH", "height", "height_mm"), 2.698 if is_m else 2698.0), is_m), 100.0),
        max_payload_kg=max(_f(_pick(c_raw, "maxPayloadKg", "max_payload_kg") or (_f(c_raw.get("maxPayloadTons"), 0) * 1000 or None), 26500.0), 1.0),
        door_zone_mm=dz_raw * 1000.0 if dz_raw < 100.0 else dz_raw,
    )

    sku_id_map: Dict[str, int] = {}
    boxes: List[PlacedBox] = []
    for idx, item in enumerate(_pick(p, "placements", "boxes", "items", default=[]) or []):
        if not isinstance(item, Mapping): continue
        pos, aabb, dim = _pick(item, "position", "pos", "origin", "min", default=item), item.get("aabb") or {}, _pick(item, "dimensions", "dims", "size", default=item)
        dl = _f(_pick(dim, "L", "l", "dx", "length") or (aabb["max_x"] - aabb["min_x"] if "max_x" in aabb else None), 0.4 if is_m else 400.0)
        dw = _f(_pick(dim, "W", "w", "dy", "width") or (aabb["max_y"] - aabb["min_y"] if "max_y" in aabb else None), 0.3 if is_m else 300.0)
        dh = _f(_pick(dim, "H", "h", "dz", "height") or (aabb["max_z"] - aabb["min_z"] if "max_z" in aabb else None), 0.3 if is_m else 300.0)
        sku = clean_text(_pick(item, "skuId", "sku_id", "sku", "skuName", "name", default=f"SKU-{idx + 1}"), max_len=48)
        sku_idx = sku_id_map.setdefault(sku, len(sku_id_map) + 1)
        seq_raw = _pick(item, "loadingSequence", "loading_sequence", "sequence")
        boxes.append(PlacedBox(
            idx + 1, sku, sku_idx,
            _to_mm(_f(pos.get("x") if "x" in pos else aabb.get("min_x"), 0.0), is_m),
            _to_mm(_f(pos.get("y") if "y" in pos else aabb.get("min_y"), 0.0), is_m),
            _to_mm(_f(pos.get("z") if "z" in pos else aabb.get("min_z"), 0.0), is_m),
            _to_mm(dl, is_m), _to_mm(dw, is_m), _to_mm(dh, is_m),
            _f(_pick(item, "weightKg", "weight_kg", "weight"), 0.0),
            clean_text(_pick(item, "orientation", "rotation", default="LWH"), max_len=16),
            clean_text(_pick(item, "palletId", "pallet_id", "pallet", default=""), max_len=32),
            _i(_pick(item, "stopIndex", "stop_index", "stop"), 1),
            _i(seq_raw, 0) if seq_raw is not None else None,
            bool(_pick(item, "fragile", "isFragile", "is_fragile", default=False)),
            bool(_pick(item, "upright", "uprightOnly", "upright_only", default=False)),
        ))

    req_map = _extract_req_map(p)
    used_vol_m3 = sum((b.l_mm * b.w_mm * b.h_mm) / 1e9 for b in boxes)
    c_vol_m3 = max((container.length_mm * container.width_mm * container.height_mm) / 1e9, 1e-6)
    total_wt = sum(b.weight_kg for b in boxes)
    sku_groups: Dict[str, List[PlacedBox]] = {}
    for b in boxes:
        sku_groups.setdefault(b.sku, []).append(b)
    skus: List[SkuSummary] = []
    for sku_name, items in sorted(sku_groups.items(), key=lambda kv: kv[1][0].sku_index):
        first, pq = items[0], len(items)
        rq = max(req_map.get(sku_name, pq), pq)
        vol, twt = sum((b.l_mm * b.w_mm * b.h_mm) / 1e9 for b in items), sum(b.weight_kg for b in items)
        tags = [t for cond, t in ((any(b.fragile for b in items), tr("tag_fragile", loc)), (any(b.upright for b in items), tr("tag_upright", loc)), (first.weight_kg >= 25.0, tr("tag_heavy", loc))) if cond] or [tr("tag_std", loc)]
        skus.append(SkuSummary(first.sku_index, sku_name, first.l_mm, first.w_mm, first.h_mm, twt / max(pq, 1), rq, pq, max(0, rq - pq), twt, vol, vol / max(used_vol_m3, 1e-9) * 100.0, tags))

    m = p.get("metrics") or p.get("summary") or {}
    vol_util = _f(_pick(m, "utilization_pct", "volumeUtilizationPct", "volume_utilization_pct", "spaceUtilization"), used_vol_m3 / c_vol_m3 * 100.0)
    wt_util = _f(_pick(m, "weightUtilizationPct", "weight_utilization_pct"), total_wt / container.max_payload_kg * 100.0)
    cog_raw = m.get("cog") or m.get("centerOfGravity") or {}
    if total_wt > 1e-6 and not cog_raw:
        cog = (sum((b.x_mm + b.l_mm / 2) * b.weight_kg for b in boxes) / total_wt, sum((b.y_mm + b.w_mm / 2) * b.weight_kg for b in boxes) / total_wt, sum((b.z_mm + b.h_mm / 2) * b.weight_kg for b in boxes) / total_wt)
    elif boxes and not cog_raw:
        cog = (sum(b.x_mm + b.l_mm / 2 for b in boxes) / len(boxes), sum(b.y_mm + b.w_mm / 2 for b in boxes) / len(boxes), sum(b.z_mm + b.h_mm / 2 for b in boxes) / len(boxes))
    else:
        cx, cy, cz = _f(cog_raw.get("x"), container.length_mm / 2), _f(cog_raw.get("y"), container.width_mm / 2), _f(cog_raw.get("z"), container.height_mm / 3)
        cm = cx < 100.0 and cy < 100.0 and cz < 100.0
        cog = (_to_mm(cx, cm), _to_mm(cy, cm), _to_mm(cz, cm))

    cog_ox, cog_oy = (cog[0] - container.length_mm / 2) / container.length_mm * 100.0, (cog[1] - container.width_mm / 2) / container.width_mm * 100.0
    axle_rear = max(5.0, min(95.0, (cog[0] / container.length_mm) * 100.0))
    dg_raw = _pick(m, "door_gap_m", "doorGapM", "door_gap_mm")
    door_gap_mm = max(0.0, container.length_mm - max((b.x_mm + b.l_mm for b in boxes), default=0.0)) if dg_raw is None else (_f(dg_raw) * 1000.0 if _f(dg_raw) < 100.0 else _f(dg_raw))
    door_sf = _f(_pick(m, "door_safety_factor", "doorSafetyFactor"), 1.5 if boxes else 2.0)
    collisions, violations = _i(_pick(m, "collisions", "collisionCount"), 0), _i(_pick(m, "violations", "violationCount"), 0)
    shortage_total = sum(s.shortage_qty for s in skus) + _i(_pick(m, "unplaced_count", "unplacedCount"), 0)

    alerts = [msg for cond, msg in (
        (collisions > 0, tr("alert_collision", loc, n=collisions)), (violations > 0, tr("alert_violation", loc, n=violations)),
        (shortage_total > 0, tr("alert_shortage", loc, n=shortage_total)), (abs(cog_ox) > 15.0, tr("alert_cog_x", loc, v=cog_ox)),
        (abs(cog_oy) > 8.0, tr("alert_cog_y", loc, v=cog_oy)), (door_sf < 1.2, tr("alert_door_sf", loc, v=door_sf)),
    ) if cond]
    for extra in (m.get("alerts") or m.get("warnings") or []):
        txt = clean_text(extra, max_len=120)
        if txt and txt not in alerts: alerts.append(txt)

    gv = str((m.get("delivery_gate") or m.get("deliveryGate") or {}).get("verdict") or "").upper()
    status = "FAIL" if (collisions > 0 or violations > 0 or gv in ("REJECT", "FAIL")) else ("CHECK" if (alerts or gv in ("WARN", "CHECK")) else "PASS")
    pallets, steps = _build_pallets(p, boxes, is_m), _build_steps(boxes, container.length_mm, container.door_zone_mm, loc)
    metrics = ReportMetrics(vol_util, wt_util, len(boxes), sum(s.requested_qty for s in skus) or len(boxes), total_wt, used_vol_m3, c_vol_m3, cog, cog_ox, cog_oy, door_gap_mm, door_sf, collisions, violations, status, alerts, len(pallets), 100.0 - axle_rear, axle_rear)
    return ReportModel(loc, opts, datetime.now().strftime("%Y-%m-%d %H:%M"), container, boxes, skus, steps, pallets, metrics)
