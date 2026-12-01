"""工业级 PDF / Excel 装柜作业指导书导出引擎。

用途：将装柜求解结果（兼容前后端多种 payload 结构）导出为样式化 Excel 工作簿
与多页 A4 横版高分辨率工程剖面图 PDF。
输入：payload (dict), locale ("zh-CN" | "en-US")
输出：标准 .xlsx / .pdf 二进制字节流 (bytes)
调用方：API 导出路由（/api/v1/export/excel, /api/v1/export/pdf）与单测。
"""
from __future__ import annotations

import hashlib
import io
import os
from datetime import datetime
from typing import Any, Dict, List, Tuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image, ImageDraw, ImageFont

SKU_PALETTE = [
    (59, 130, 246), (16, 185, 129), (245, 158, 11), (239, 68, 68),
    (139, 92, 246), (6, 182, 212), (236, 72, 153), (132, 204, 22),
    (249, 115, 22), (99, 102, 241), (20, 184, 166), (234, 179, 8),
    (168, 85, 247), (14, 165, 233), (244, 63, 94), (34, 197, 94),
]
CJK_FONTS = [
    "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc", "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
]
LATIN_FONTS = [
    "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]


def _f(val: Any, default: float = 0.0) -> float:
    try: return float(val) if val is not None else default
    except (TypeError, ValueError): return default


def _i(val: Any, default: int = 0) -> int:
    try: return int(val) if val is not None else default
    except (TypeError, ValueError): return default


def _pick(d: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    return next((d[k] for k in keys if k in d and d[k] is not None), default)


def _sku_color(sku: str) -> Tuple[int, int, int]:
    return SKU_PALETTE[hashlib.md5(sku.encode("utf-8", errors="ignore")).digest()[0] % len(SKU_PALETTE)]


def _normalize_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """兼容前端/后端多种 payload 结构，归一化为统一内部模型。"""
    p = payload or {}
    c_raw = p.get("container") or p.get("containerSpec") or p.get("container_spec") or {}
    u = c_raw.get("usable") or c_raw.get("dimensions") or c_raw
    c_l = _f(_pick(u, "L", "Lx", "intL", "length"), 12.032)
    c_w = _f(_pick(u, "W", "Ly", "intW", "width"), 2.352)
    c_h = _f(_pick(u, "H", "Lz", "intH", "height"), 2.698)
    max_kg = _f(_pick(c_raw, "maxPayloadKg", "max_payload_kg") or (_f(c_raw.get("maxPayloadTons"), 0) * 1000 or None), 26500.0)
    door_zone = _f(_pick(c_raw, "doorZoneLengthM", "door_zone_length_m"), 1.2)
    c_code = str(_pick(c_raw, "code", "type", "name", default="40HQ"))

    raw_items = _pick(p, "placements", "boxes", "items", default=[]) or []
    placements: List[Dict[str, Any]] = []
    pallet_ids = set()
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict): continue
        pos, aabb, dim = _pick(item, "position", "pos", "origin", "min", default=item), item.get("aabb") or {}, _pick(item, "dimensions", "dims", "size", default=item)
        x = _f(pos["x"] if "x" in pos else aabb.get("min_x"), 0.0)
        y = _f(pos["y"] if "y" in pos else aabb.get("min_y"), 0.0)
        z = _f(pos["z"] if "z" in pos else aabb.get("min_z"), 0.0)
        l = _f(_pick(dim, "L", "l", "dx", "length") or (aabb["max_x"] - aabb["min_x"] if "max_x" in aabb else None), 0.4)
        w = _f(_pick(dim, "W", "w", "dy", "width") or (aabb["max_y"] - aabb["min_y"] if "max_y" in aabb else None), 0.3)
        h = _f(_pick(dim, "H", "h", "dz", "height") or (aabb["max_z"] - aabb["min_z"] if "max_z" in aabb else None), 0.3)
        sku = str(_pick(item, "skuId", "sku_id", "sku", "skuName", "name", default=f"SKU-{idx + 1}"))
        wt = _f(_pick(item, "weightKg", "weight_kg", "weight"), 0.0)
        pal_id = str(_pick(item, "palletId", "pallet_id", "pallet", default=""))
        if pal_id: pallet_ids.add(pal_id)
        seq_raw = _pick(item, "loadingSequence", "loading_sequence", "sequence")
        placements.append({
            "idx": idx + 1, "sku": sku, "x": x, "y": y, "z": z, "L": l, "W": w, "H": h, "weight": wt,
            "orientation": str(_pick(item, "orientation", "rotation", default="LWH")),
            "pallet_id": pal_id, "stop": _i(_pick(item, "stopIndex", "stop_index", "stop"), 1),
            "seq": _i(seq_raw, -1) if seq_raw is not None else None,
            "fragile": bool(_pick(item, "fragile", "isFragile", "is_fragile", default=False)),
            "upright": bool(_pick(item, "upright", "uprightOnly", "upright_only", default=False)),
        })

    raw_pallets = p.get("pallets") or (p.get("palletization") or {}).get("pallets") or []
    pallet_count = max(len(raw_pallets) if isinstance(raw_pallets, list) else 0, len(pallet_ids))
    m = p.get("metrics") or p.get("summary") or {}
    c_vol = max(c_l * c_w * c_h, 1e-6)
    used_vol = sum(b["L"] * b["W"] * b["H"] for b in placements)
    total_wt = sum(b["weight"] for b in placements)
    vol_util = _f(_pick(m, "utilization_pct", "volumeUtilizationPct", "volume_utilization_pct", "spaceUtilization"), used_vol / c_vol * 100.0)
    wt_util = _f(_pick(m, "weightUtilizationPct", "weight_utilization_pct"), total_wt / max(max_kg, 1e-6) * 100.0)

    cog_raw = m.get("cog") or m.get("centerOfGravity") or {}
    if total_wt > 1e-6 and not cog_raw:
        cog = tuple(sum((b[k] + b[dk] / 2.0) * b["weight"] for b in placements) / total_wt for k, dk in (("x", "L"), ("y", "W"), ("z", "H")))
    elif placements and not cog_raw:
        cog = tuple(sum(b[k] + b[dk] / 2.0 for b in placements) / len(placements) for k, dk in (("x", "L"), ("y", "W"), ("z", "H")))
    else:
        cog = (_f(cog_raw.get("x"), c_l / 2.0), _f(cog_raw.get("y"), c_w / 2.0), _f(cog_raw.get("z"), c_h / 3.0))

    max_x = max((b["x"] + b["L"] for b in placements), default=0.0)
    door_gap = _f(_pick(m, "door_gap_m", "doorGapM"), max(0.0, c_l - max_x))
    door_sf = _f(_pick(m, "door_safety_factor", "doorSafetyFactor"), 1.5 if placements else 2.0)
    collisions = _i(_pick(m, "collisions", "collisionCount"), 0)
    violations = _i(_pick(m, "violations", "violationCount"), 0)
    gate = m.get("delivery_gate") or m.get("deliveryGate") or {}
    verdict = str(gate.get("verdict") or ("PASS" if collisions == 0 and violations == 0 else "REJECT"))

    return {
        "container": {"code": c_code, "L": c_l, "W": c_w, "H": c_h, "max_kg": max_kg, "door_zone": door_zone},
        "placements": placements,
        "summary": {
            "vol_util": vol_util, "wt_util": wt_util, "count": len(placements), "total_weight": total_wt,
            "used_vol": used_vol, "container_vol": c_vol, "cog": cog,
            "cog_offset_x_pct": (cog[0] - c_l / 2.0) / max(c_l, 1e-6) * 100.0,
            "cog_offset_y_pct": (cog[1] - c_w / 2.0) / max(c_w, 1e-6) * 100.0,
            "door_gap": door_gap, "door_sf": door_sf, "collisions": collisions, "violations": violations,
            "verdict": verdict, "pallet_count": pallet_count,
        },
    }


def _build_waves(placements: List[Dict[str, Any]], c_l: float, is_en: bool) -> List[Dict[str, Any]]:
    if not placements: return []
    has_seq = all(b["seq"] is not None for b in placements)
    ordered = sorted(placements, key=(lambda b: b["seq"]) if has_seq else (lambda b: (b["x"], b["z"], b["y"])))
    step_m, buckets = 1.5, {}
    for b in ordered: buckets.setdefault(max(0, int(b["x"] // step_m)), []).append(b)
    waves: List[Dict[str, Any]] = []
    for wave_no, bi in enumerate(sorted(buckets), start=1):
        items, x0, x1 = buckets[bi], bi * step_m, min(c_l, (bi + 1) * step_m)
        sku_cnt: Dict[str, int] = {}
        for b in items: sku_cnt[b["sku"]] = sku_cnt.get(b["sku"], 0) + 1
        top_skus = ", ".join(f"{k}×{v}" for k, v in sorted(sku_cnt.items(), key=lambda kv: -kv[1])[:5])
        if len(sku_cnt) > 5: top_skus += f" (+{len(sku_cnt) - 5})"
        near_door, has_frag = x1 >= c_l - 1.5, any(b["fragile"] for b in items)
        tip = ("Door zone: brace & strap" if near_door else ("Handle fragile top layer" if has_frag else "Tight wall alignment")) if is_en \
            else ("门区注意锁紧防倾覆" if near_door else ("含易碎件，严禁重压" if has_frag else "贴墙靠紧、底部找平"))
        waves.append({"wave": wave_no, "range": f"{x0:.2f}m - {x1:.2f}m", "skus": top_skus,
                      "count": len(items), "weight": sum(b["weight"] for b in items), "tip": tip})
    return waves


def _build_sku_summary(placements: List[Dict[str, Any]], used_vol: float, is_en: bool) -> List[Dict[str, Any]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for b in placements: groups.setdefault(b["sku"], []).append(b)
    rows, denom = [], max(used_vol, 1e-9)
    for sku, items in sorted(groups.items()):
        s0, cnt = items[0], len(items)
        tw, tv = sum(b["weight"] for b in items), sum(b["L"] * b["W"] * b["H"] for b in items)
        flags = [lbl for cond, lbl in (
            (any(b["pallet_id"] for b in items), "Pallet" if is_en else "托盘"),
            (any(b["fragile"] for b in items), "Fragile" if is_en else "易碎"),
            (any(b["upright"] for b in items), "Upright" if is_en else "直立"),
        ) if cond]
        rows.append({"sku": sku, "L": s0["L"], "W": s0["W"], "H": s0["H"], "unit_wt": tw / cnt if cnt else 0.0,
                     "count": cnt, "total_wt": tw, "total_vol": tv, "vol_share": tv / denom if used_vol > 0 else 0.0,
                     "attrs": "/".join(flags) if flags else ("Standard" if is_en else "常规")})
    return rows


def _write_styled_sheet(ws, headers: List[str], rows: List[List[Any]], col_fmts: Dict[int, str] | None = None) -> None:
    hdr_fill, zebra_fill = PatternFill("solid", fgColor="1E3A5F"), PatternFill("solid", fgColor="F8FAFC")
    hdr_font, body_font = Font(name="Arial", size=10, bold=True, color="FFFFFF"), Font(name="Arial", size=10, color="1E293B")
    thin = Side(border_style="thin", color="CBD5E1")
    border, fmts = Border(left=thin, right=thin, top=thin, bottom=thin), col_fmts or {}
    ws.append(headers)
    ws.freeze_panes, ws.row_dimensions[1].height = "A2", 24
    for ci in range(1, len(headers) + 1):
        c = ws.cell(1, ci)
        c.fill, c.font, c.border, c.alignment = hdr_fill, hdr_font, border, Alignment(horizontal="center", vertical="center")
    for r in rows: ws.append(r)
    for ri in range(2, ws.max_row + 1):
        for ci in range(1, ws.max_column + 1):
            c = ws.cell(ri, ci)
            c.font, c.border = body_font, border
            if ri % 2 == 1: c.fill = zebra_fill
            if ci in fmts: c.number_format = fmts[ci]
    for col in ws.columns:
        w = max((min(sum(2 if ord(ch) > 127 else 1 for ch in ("" if c.value is None else str(c.value))) + 4, 48) for c in col), default=10)
        ws.column_dimensions[get_column_letter(col[0].column)].width = max(8, w)


def build_loading_excel(payload: dict, locale: str = "zh-CN") -> bytes:
    """生成 4 工作表样式化装柜作业指导书 Excel 字节流。"""
    is_en = str(locale or "").lower().startswith("en")
    data = _normalize_payload(payload)
    c, s, placements = data["container"], data["summary"], data["placements"]
    waves, skus = _build_waves(placements, c["L"], is_en), _build_sku_summary(placements, s["used_vol"], is_en)

    wb = Workbook()
    ws1 = wb.active
    ws1.title = "Summary & Safety" if is_en else "总览与安全审计"
    audit_ok = s["collisions"] == 0 and s["violations"] == 0
    sum_rows = [
        ["Container Type" if is_en else "柜型", c["code"], ""],
        ["Inner Dimensions (m)" if is_en else "内径尺寸 (m)", f"{c['L']:.3f} × {c['W']:.3f} × {c['H']:.3f}", f"{s['container_vol']:.2f} m³"],
        ["Volume Utilization (%)" if is_en else "空间利用率 (%)", round(s["vol_util"], 2), f"{s['used_vol']:.2f} m³"],
        ["Weight Utilization (%)" if is_en else "重量利用率 (%)", round(s["wt_util"], 2), f"Max {c['max_kg']:.0f} kg"],
        ["Total Boxes" if is_en else "总装入件数", s["count"], ""],
        ["Total Weight (kg)" if is_en else "总重量 (kg)", round(s["total_weight"], 2), ""],
        ["Center of Gravity (m)" if is_en else "重心坐标 X/Y/Z (m)", f"({s['cog'][0]:.2f}, {s['cog'][1]:.2f}, {s['cog'][2]:.2f})",
         f"ΔX {s['cog_offset_x_pct']:+.1f}% / ΔY {s['cog_offset_y_pct']:+.1f}%"],
        ["Door Zone Safety / Gap" if is_en else "门区安全系数 / 缝隙", f"SF {s['door_sf']:.2f} / {s['door_gap']:.2f} m", f"Zone {c['door_zone']:.1f} m"],
        ["Collisions / Violations" if is_en else "碰撞 / 违规审计", f"{s['collisions']} / {s['violations']}", s["verdict"] if audit_ok else f"WARN ({s['verdict']})"],
        ["Pallet Count" if is_en else "托盘数", s["pallet_count"], ""],
    ]
    _write_styled_sheet(ws1, ["Metric", "Value", "Audit Note"] if is_en else ["指标项", "数值", "审计说明"], sum_rows)

    ws2 = wb.create_sheet("Step-by-Step Waves" if is_en else "分步装柜作业表")
    _write_styled_sheet(ws2, ["Wave", "X Range", "SKU Breakdown", "Qty", "Subtotal Weight (kg)", "Operator Tip"]
                        if is_en else ["波次号", "X 纵深区间", "SKU 组成", "件数", "重量小计 (kg)", "作业提示"],
                        [[f"Wave {w['wave']}" if is_en else f"波次 {w['wave']}", w["range"], w["skus"], w["count"], round(w["weight"], 2), w["tip"]] for w in waves],
                        {4: "#,##0", 5: "#,##0.00"})

    ws3 = wb.create_sheet("SKU Summary" if is_en else "SKU 装柜汇总")
    _write_styled_sheet(ws3, ["SKU", "L(m)", "W(m)", "H(m)", "Unit Wt(kg)", "Qty", "Total Wt(kg)", "Total Vol(m³)", "Vol Share", "Attributes"]
                        if is_en else ["SKU", "长(m)", "宽(m)", "高(m)", "单重(kg)", "装入数", "总重(kg)", "总体积(m³)", "体积占比", "属性"],
                        [[r["sku"], r["L"], r["W"], r["H"], round(r["unit_wt"], 2), r["count"], round(r["total_wt"], 2),
                          round(r["total_vol"], 4), r["vol_share"], r["attrs"]] for r in skus],
                        {2: "0.000", 3: "0.000", 4: "0.000", 5: "0.00", 6: "#,##0", 7: "#,##0.00", 8: "0.000", 9: "0.0%"})

    ws4 = wb.create_sheet("3D Placements" if is_en else "3D 坐标明细")
    _write_styled_sheet(ws4, ["#", "SKU", "X(m)", "Y(m)", "Z(m)", "L(m)", "W(m)", "H(m)", "Weight(kg)", "Orientation", "Pallet ID", "Stop"]
                        if is_en else ["序号", "SKU", "X(m)", "Y(m)", "Z(m)", "L(m)", "W(m)", "H(m)", "重量(kg)", "朝向", "托盘ID", "站次"],
                        [[b["idx"], b["sku"], b["x"], b["y"], b["z"], b["L"], b["W"], b["H"], round(b["weight"], 2),
                          b["orientation"], b["pallet_id"] or "-", b["stop"]] for b in placements],
                        {3: "0.000", 4: "0.000", 5: "0.000", 6: "0.000", 7: "0.000", 8: "0.000", 9: "0.00"})

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _load_fonts(want_cjk: bool) -> Tuple[Dict[str, Any], bool]:
    cjk_path = next((p for p in CJK_FONTS if os.path.exists(p)), None)
    latin_path = next((p for p in LATIN_FONTS if os.path.exists(p)), None)
    chosen, has_cjk, fonts = (cjk_path if (want_cjk and cjk_path) else (latin_path or cjk_path)), bool(cjk_path), {}
    for k, sz in (("title", 32), ("h2", 22), ("kpi", 26), ("body", 16), ("small", 13)):
        try: fonts[k] = ImageFont.truetype(chosen, sz) if chosen else ImageFont.load_default()
        except Exception: fonts[k], has_cjk = ImageFont.load_default(), False
    return fonts, has_cjk


def _draw_view(dr: ImageDraw.ImageDraw, rect: Tuple[int, int, int, int], title: str, max_u: float, max_v: float,
               placements: List[Dict[str, Any]], axis: str, cog: Tuple[float, float, float], door_x: float, fh, fs) -> None:
    x0, y0, x1, y1 = rect
    dr.rectangle([x0, y0, x1, y1], fill=(248, 250, 252), outline=(148, 163, 184), width=2)
    dr.text((x0 + 12, y0 + 8), title, fill=(15, 23, 42), font=fh)
    pw, ph = max(10, x1 - x0 - 40), max(10, y1 - y0 - 64)
    sc = min(pw / max(max_u, 1e-6), ph / max(max_v, 1e-6))
    ox, oy = x0 + 20 + (pw - max_u * sc) / 2.0, y0 + 42 + (ph - max_v * sc) / 2.0
    bx1, by1 = ox + max_u * sc, oy + max_v * sc
    dr.rectangle([ox, oy, bx1, by1], fill=(255, 255, 255), outline=(30, 58, 95), width=2)
    for b in placements:
        u0, u1, v0, v1 = ((b["x"], b["x"] + b["L"], b["y"], b["y"] + b["W"]) if axis == "XY"
                          else ((b["x"], b["x"] + b["L"], b["z"], b["z"] + b["H"]) if axis == "XZ"
                                else (b["y"], b["y"] + b["W"], b["z"], b["z"] + b["H"])))
        px0, px1 = ox + u0 * sc, max(ox + u1 * sc, ox + u0 * sc + 1)
        py0, py1 = by1 - v1 * sc, max(by1 - v0 * sc, by1 - v1 * sc + 1)
        dr.rectangle([px0, py0, px1, py1], fill=_sku_color(b["sku"]), outline=(30, 41, 59), width=1)
    if axis in ("XY", "XZ") and 0 < door_x < max_u:
        dx = ox + door_x * sc
        for yy in range(int(oy), int(by1), 12):
            dr.line([(dx, yy), (dx, min(yy + 6, by1))], fill=(220, 38, 38), width=2)
        dr.text((dx - 42, oy + 4), "DOOR", fill=(220, 38, 38), font=fs)
    cx, cy = ox + (cog[0] if axis in ("XY", "XZ") else cog[1]) * sc, by1 - (cog[1] if axis == "XY" else cog[2]) * sc
    dr.line([(cx - 10, cy), (cx + 10, cy)], fill=(220, 38, 38), width=3)
    dr.line([(cx, cy - 10), (cx, cy + 10)], fill=(220, 38, 38), width=3)
    dr.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], outline=(220, 38, 38), width=2)


def build_loading_pdf(payload: dict, locale: str = "zh-CN") -> bytes:
    """生成 A4 横版多页工程装柜指导书 PDF 字节流。"""
    want_cjk = not str(locale or "").lower().startswith("en")
    fonts, has_cjk = _load_fonts(want_cjk)
    is_en = (not want_cjk) or (not has_cjk)
    data = _normalize_payload(payload)
    c, s, placements = data["container"], data["summary"], data["placements"]
    waves, skus = _build_waves(placements, c["L"], is_en), _build_sku_summary(placements, s["used_vol"], is_en)

    W, H, pages = 1754, 1240, []
    p1 = Image.new("RGB", (W, H), (255, 255, 255))
    d1 = ImageDraw.Draw(p1)
    d1.rectangle([0, 0, W, 92], fill=(30, 58, 95))
    d1.text((40, 26), f"3D-AICIVS Container Loading Guide | {c['code']}" if is_en else f"3D-AICIVS 工业级装柜作业指导书 | {c['code']}",
            fill=(255, 255, 255), font=fonts["title"])
    d1.text((W - 320, 36), datetime.now().strftime("%Y-%m-%d %H:%M"), fill=(203, 213, 225), font=fonts["body"])

    kpis = [
        ("Volume Util" if is_en else "空间利用率", f"{s['vol_util']:.1f}%"),
        ("Weight Util" if is_en else "重量利用率", f"{s['wt_util']:.1f}%"),
        ("Boxes / Pallets" if is_en else "件数 / 托盘", f"{s['count']} / {s['pallet_count']}"),
        ("Total Weight" if is_en else "总重量", f"{s['total_weight']:.1f} kg"),
        ("Safety Audit" if is_en else "安全审计", s["verdict"]),
    ]
    cw = (W - 144) // 5
    for idx, (label, val) in enumerate(kpis):
        kx0 = 40 + idx * (cw + 16)
        d1.rounded_rectangle([kx0, 112, kx0 + cw, 206], radius=10, fill=(241, 245, 249), outline=(203, 213, 225), width=2)
        d1.text((kx0 + 18, 124), label, fill=(71, 85, 105), font=fonts["small"])
        d1.text((kx0 + 18, 152), val, fill=(22, 163, 74) if (idx == 4 and s["verdict"] == "PASS") else (15, 23, 42), font=fonts["kpi"])

    door_x = max(0.0, c["L"] - c["door_zone"])
    _draw_view(d1, (40, 226, 1160, 626), "Top View (X-Y)" if is_en else "俯视图 (Top X-Y)", c["L"], c["W"], placements, "XY", s["cog"], door_x, fonts["h2"], fonts["small"])
    _draw_view(d1, (40, 646, 1160, 1046), "Side View (X-Z)" if is_en else "侧视图 (Side X-Z)", c["L"], c["H"], placements, "XZ", s["cog"], door_x, fonts["h2"], fonts["small"])
    _draw_view(d1, (1180, 226, W - 40, 1046), "Rear Door View (Y-Z)" if is_en else "门区后视图 (Rear Y-Z)", c["W"], c["H"], placements, "YZ", s["cog"], door_x, fonts["h2"], fonts["small"])

    d1.rounded_rectangle([40, 1068, W - 40, 1196], radius=8, fill=(248, 250, 252), outline=(148, 163, 184), width=2)
    audit = (f"Safety Summary: Collisions={s['collisions']} | Violations={s['violations']} | CoG=({s['cog'][0]:.2f},{s['cog'][1]:.2f},{s['cog'][2]:.2f})m "
             f"(dX {s['cog_offset_x_pct']:+.1f}%, dY {s['cog_offset_y_pct']:+.1f}%) | Door Gap={s['door_gap']:.2f}m (SF {s['door_sf']:.2f}) | Gate={s['verdict']}"
             if is_en else f"安全合规摘要：碰撞={s['collisions']} | 违规={s['violations']} | 重心=({s['cog'][0]:.2f},{s['cog'][1]:.2f},{s['cog'][2]:.2f})m "
             f"(偏移 X:{s['cog_offset_x_pct']:+.1f}%, Y:{s['cog_offset_y_pct']:+.1f}%) | 门区缝隙={s['door_gap']:.2f}m (安全系数 {s['door_sf']:.2f}) | 结论={s['verdict']}")
    d1.text((64, 1118), audit, fill=(15, 23, 42), font=fonts["body"])
    pages.append(p1)

    def new_page(hdr: str):
        im = Image.new("RGB", (W, H), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        dr.rectangle([0, 0, W, 72], fill=(30, 58, 95))
        dr.text((40, 20), hdr, fill=(255, 255, 255), font=fonts["h2"])
        return [im, dr, 96]

    def draw_table(state: List[Any], sec: str, cols: List[Tuple[str, int]], rows: List[List[str]]) -> None:
        if state[2] > H - 180:
            pages.append(state[0]); state[:] = new_page(sec)
        state[1].text((40, state[2]), sec, fill=(30, 58, 95), font=fonts["h2"]); state[2] += 38

        def hdr_bar():
            state[1].rectangle([40, state[2], W - 40, state[2] + 36], fill=(30, 58, 95))
            cx = 52
            for name, width in cols:
                state[1].text((cx, state[2] + 9), name, fill=(255, 255, 255), font=fonts["small"]); cx += width
            state[2] += 38

        hdr_bar()
        if not rows:
            state[1].text((52, state[2] + 8), "No data" if is_en else "暂无数据", fill=(100, 116, 139), font=fonts["body"]); state[2] += 40
        for ri, row in enumerate(rows):
            if state[2] > H - 70:
                pages.append(state[0]); state[:] = new_page(sec); hdr_bar()
            state[1].rectangle([40, state[2], W - 40, state[2] + 32], fill=(248, 250, 252) if ri % 2 else (255, 255, 255), outline=(226, 232, 240))
            cx = 52
            for val, (_, width) in zip(row, cols):
                txt, cap = str(val), max(8, width // 11)
                state[1].text((cx, state[2] + 7), txt if len(txt) <= cap else txt[:cap - 2] + "..", fill=(30, 41, 59), font=fonts["small"]); cx += width
            state[2] += 32
        state[2] += 28

    st = new_page("Loading Waves & SKU Breakdown" if is_en else "分步装柜波次清单与 SKU 汇总")
    w_cols = [("Wave", 120), ("X Range", 210), ("SKU Breakdown", 620), ("Qty", 100), ("Weight(kg)", 160), ("Operator Tip", 440)] if is_en \
        else [("波次", 120), ("X 纵深区间", 210), ("SKU 组成", 620), ("件数", 100), ("重量小计(kg)", 160), ("作业提示", 440)]
    draw_table(st, "1. Step-by-Step Loading Waves" if is_en else "一、分步装柜波次表", w_cols,
               [[f"W{w['wave']}", w["range"], w["skus"], str(w["count"]), f"{w['weight']:.1f}", w["tip"]] for w in waves])
    s_cols = [("SKU", 280), ("Dims L×W×H (m)", 260), ("Unit(kg)", 130), ("Qty", 110), ("Total(kg)", 160), ("Vol(m³)", 150), ("Share", 130), ("Attributes", 430)] if is_en \
        else [("SKU", 280), ("尺寸 L×W×H (m)", 260), ("单重(kg)", 130), ("装入数", 110), ("总重(kg)", 160), ("总体积(m³)", 150), ("体积占比", 130), ("属性标记", 430)]
    draw_table(st, "2. SKU Loading Summary" if is_en else "二、SKU 装柜汇总表", s_cols,
               [[r["sku"], f"{r['L']:.2f}×{r['W']:.2f}×{r['H']:.2f}", f"{r['unit_wt']:.1f}", str(r["count"]),
                 f"{r['total_wt']:.1f}", f"{r['total_vol']:.3f}", f"{r['vol_share'] * 100:.1f}%", r["attrs"]] for r in skus])
    pages.append(st[0])

    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:], resolution=150.0)
    return buf.getvalue()
