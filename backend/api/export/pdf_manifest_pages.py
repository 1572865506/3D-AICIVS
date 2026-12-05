"""Page 1（及自动续页）货柜清单全矢量渲染模块（单柜 & 多柜同构）。

用途：渲染 PDF 首页「货柜清单 (Container Manifest)」，包含品牌头、订单与船队汇总卡、
表 A（货柜清单真矢量表）与表 B（全单 SKU 装柜汇总真矢量表，超多 SKU 自动跨页零丢行）。
输入：fitz.Document, FleetReportModel；输出：生成的 (Page, breadcrumb) 列表。
调用方：backend/api/export/pdf_builder.py。
"""
from __future__ import annotations

from typing import List, Sequence, Tuple

import fitz

from .i18n import fmt_dim, fmt_internal_dims, fmt_vol, fmt_weight, tr
from .pdf_theme import (
    ACCENT, ACCENT_BD, ACCENT_DEEP, ACCENT_SUBTLE, BORDER_HDR, BORDER_SUBTLE,
    CANVAS_BG, CARD_BG, CONTENT_W, FAIL_BG, FAIL_BD, FAIL_FG, INK_BODY,
    INK_HEADER, INK_HEADING, INK_LINE, INK_MUTED, MARGIN, PAGE_H, PAGE_W,
    TBL_HDR_BG, TEAL, WARN_ACCENT, WARN_BD, WARN_BG, WARN_FG,
    VectorCanvas, draw_rounded_box, draw_vector_hatch, sku_color,
)
from .report_model import ContainerManifestRow, FleetReportModel, MasterSkuSummary

_SAFE_BOTTOM = PAGE_H - MARGIN - 16.0
_COL_A_PCTS = (5.5, 6.5, 16.5, 14.5, 7.5, 14.5, 12.5, 9.5, 7.5, 5.5)
_COL_B_PCTS = (4.5, 4.5, 17.5, 13.5, 7.5, 12.0, 6.0, 6.0, 5.5, 11.5, 11.5)


def _col_bounds(x0: float, width: float, pcts: Sequence[float]) -> List[Tuple[float, float]]:
    bounds: List[Tuple[float, float]] = []
    cur = x0
    for i, pct in enumerate(pcts):
        nxt = (x0 + width) if i == len(pcts) - 1 else (cur + width * (pct / 100.0))
        bounds.append((cur, nxt))
        cur = nxt
    return bounds


def _draw_table_header(cv: VectorCanvas, y: float, bounds: List[Tuple[float, float]],
                       headers: Sequence[str], aligns: Sequence[str], h: float = 19.0) -> float:
    x0, x1 = bounds[0][0], bounds[-1][1]
    sh = cv.page.new_shape()
    draw_rounded_box(sh, fitz.Rect(x0, y, x1, y + h), 4.0, fill=TBL_HDR_BG, stroke=None, width=0.0)
    sh.draw_line((x0, y + h), (x1, y + h))
    sh.finish(color=BORDER_HDR, width=0.8)
    sh.commit()
    for (cx0, cx1), title, al in zip(bounds, headers, aligns):
        cv.text_in_rect(fitz.Rect(cx0, y, cx1, y + h), title, size=7.5, color=INK_HEADER, bold=True, align=al, pad_x=3.5)
    return y + h


def _draw_row_bg(cv: VectorCanvas, x0: float, x1: float, y: float, h: float,
                 idx: int, *, is_total: bool = False) -> None:
    sh = cv.page.new_shape()
    fill = ACCENT_SUBTLE if is_total else (CARD_BG if idx % 2 == 0 else CANVAS_BG)
    sh.draw_rect(fitz.Rect(x0, y, x1, y + h))
    sh.finish(color=None, fill=fill, width=0.0)
    if is_total:
        sh.draw_line((x0, y), (x1, y))
        sh.finish(color=ACCENT, width=1.0)
    else:
        sh.draw_line((x0, y + h), (x1, y + h))
        sh.finish(color=BORDER_SUBTLE, width=0.45)
    sh.commit()


def _draw_constraint_chips(cv: VectorCanvas, rect: fitz.Rect, tags: List[str]) -> None:
    """在单元格内居中渲染 1~2 枚前端同款圆角约束胶囊。"""
    shown = (tags or [])[:2]
    if not shown:
        return
    items: List[Tuple[str, Tuple[float, float, float], Tuple[float, float, float], Tuple[float, float, float], float]] = []
    for t in shown:
        low = t.lower()
        if "竖" in t or "upright" in low:
            lbl, fg, bg, bd = f"↑{t}", ACCENT_DEEP, ACCENT_SUBTLE, ACCENT_BD
        elif "碎" in t or "fragile" in low:
            lbl, fg, bg, bd = f"◇{t}", WARN_FG, WARN_BG, WARN_BD
        elif "重" in t or "heavy" in low:
            lbl, fg, bg, bd = f"H{t}", INK_HEADER, TBL_HDR_BG, BORDER_HDR
        else:
            lbl, fg, bg, bd = t, INK_MUTED, CANVAS_BG, BORDER_SUBTLE
        w = min(rect.width * 0.48 if len(shown) > 1 else rect.width - 6.0, cv.text_width(lbl, 6.4) + 8.0)
        items.append((lbl, fg, bg, bd, max(20.0, w)))
    total_w = sum(it[4] for it in items) + max(0, len(items) - 1) * 3.0
    cur_x = rect.x0 + max(2.0, (rect.width - total_w) * 0.5)
    cy0, cy1 = rect.y0 + (rect.height - 11.5) * 0.5, rect.y0 + (rect.height + 11.5) * 0.5
    for lbl, fg, bg, bd, w in items:
        cv.pill(fitz.Rect(cur_x, cy0, min(rect.x1 - 2.0, cur_x + w), cy1), lbl, fg, bg, bd, size=6.4, bold=True)
        cur_x += w + 3.0


def _new_manifest_page(doc: fitz.Document, fleet: FleetReportModel, is_first: bool) -> Tuple[fitz.Page, VectorCanvas, float]:
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    cv = VectorCanvas(page, init_bg=True)
    loc, opts = fleet.locale, fleet.options
    unit_lbl = tr("unit_imperial" if opts.unit_system == "imperial" else "unit_metric", loc)
    ed_lbl = tr("edition_full" if opts.edition == "full" else "edition_client", loc)
    st_lbl = tr(f"status_{fleet.overall_status}", loc)
    title = tr("manifest_title", loc) if is_first else f"{tr('manifest_title', loc)} · {tr('sec_master_cont', loc)}"
    sub = tr("manifest_subtitle", loc, ts=fleet.generated_at, unit=unit_lbl)
    y = cv.draw_header(title, sub, fleet.overall_status, st_lbl, edition_text=ed_lbl,
                       accent_bar=TEAL if fleet.is_multi_container else ACCENT)
    return page, cv, y + 8.0


def _draw_summary_card(cv: VectorCanvas, fleet: FleetReportModel, y: float) -> float:
    loc, opts, unit = fleet.locale, fleet.options, fleet.options.unit_system
    card = fitz.Rect(MARGIN, y, PAGE_W - MARGIN, y + 40.0)
    cv.card(card, radius=8.0)
    sh = cv.page.new_shape()
    sh.draw_line((card.x0 + 10, y + 20.0), (card.x1 - 10, y + 20.0))
    sh.finish(color=BORDER_SUBTLE, width=0.5)
    sh.commit()

    # Row 1: 订单号 | 客户 | 方案规模
    r1_cols = [
        (tr("order_no", loc), fleet.order_id or "—"),
        (tr("customer", loc), opts.customer or "—"),
        (tr("fleet_scale", loc), fleet.fleet_summary_text),
    ]
    w3 = (card.width - 20.0) / 3.0
    for i, (k, v) in enumerate(r1_cols):
        rx = card.x0 + 10.0 + i * w3
        kw = cv.text(rx, y + 13.5, f"{k}: ", size=8.0, color=INK_MUTED, bold=True)
        cv.text(rx + kw, y + 13.5, v, size=8.3, color=ACCENT_DEEP if i == 2 else INK_HEADING,
                bold=(i == 2), max_w=w3 - kw - 8.0)

    # Row 2: 总箱数 | 总毛重 | 平均空间利用率 | 预估总运费/总容积
    fourth_k = tr("est_cost_lbl", loc) if fleet.total_cost > 0 else tr("kpi_vol", loc)
    fourth_v = f"{fleet.currency} {fleet.total_cost:,.0f}" if fleet.total_cost > 0 else f"{fmt_vol(fleet.total_used_vol_m3, unit)} / {fmt_vol(fleet.total_capacity_vol_m3, unit)}"
    r2_cols = [
        (tr("total_boxes_lbl", loc), f"{fleet.total_placed:,} / {fleet.total_requested:,}"),
        (tr("total_weight_lbl", loc), fmt_weight(fleet.total_weight_kg, unit)),
        (tr("avg_util_lbl", loc), f"{fleet.avg_volume_util_pct:.1f}%"),
        (fourth_k, fourth_v),
    ]
    w4 = (card.width - 20.0) / 4.0
    for i, (k, v) in enumerate(r2_cols):
        rx = card.x0 + 10.0 + i * w4
        kw = cv.text(rx, y + 33.0, f"{k}: ", size=8.0, color=INK_MUTED, bold=True)
        cv.text(rx + kw, y + 33.0, v, size=8.3, color=INK_HEADING, bold=True, max_w=w4 - kw - 8.0)
    return card.y1 + 10.0


def _draw_schedule_row(cv: VectorCanvas, row: ContainerManifestRow, bounds: List[Tuple[float, float]],
                       y: float, h: float, idx: int, loc: str, unit: str) -> None:
    _draw_row_bg(cv, bounds[0][0], bounds[-1][1], y, h, idx)
    r = lambda ci: fitz.Rect(bounds[ci][0], y, bounds[ci][1], y + h)
    cv.text_in_rect(r(0), row.cntr_label, size=8.0, color=ACCENT_DEEP, bold=True, align="center")
    # 柜型胶囊
    tr1 = fitz.Rect(bounds[1][0] + 5, y + 3.0, bounds[1][1] - 5, y + h - 3.0)
    cv.pill(tr1, row.code, ACCENT_DEEP, ACCENT_SUBTLE, ACCENT_BD, size=7.2)
    # 柜号 / 铅封号（空值画留白横线）
    if row.container_no or row.seal_no:
        txt = f"{row.container_no or '______'} / {row.seal_no or '______'}"
        cv.text_in_rect(r(2), txt, size=7.5, color=INK_BODY, align="left")
    else:
        sh = cv.page.new_shape()
        x0, x1, ly = bounds[2][0] + 4.0, bounds[2][1] - 4.0, y + h - 5.5
        mid = (x0 + x1) * 0.5
        sh.draw_line((x0, ly), (mid - 5.0, ly))
        sh.draw_line((mid + 5.0, ly), (x1, ly))
        sh.finish(color=INK_LINE, width=0.6)
        sh.commit()
        cv.text(mid, ly, "/", size=7.5, color=INK_MUTED, align="center")
    cv.text_in_rect(r(3), fmt_internal_dims(row.length_mm, row.width_mm, row.height_mm, unit), size=7.4, color=INK_BODY)
    cv.text_in_rect(r(4), f"{row.placed_count:,}", size=8.0, color=INK_HEADING, bold=True, align="right")
    wt_txt = f"{fmt_weight(row.gross_weight_kg, unit)} ({row.weight_util_pct:.0f}%)"
    cv.text_in_rect(r(5), wt_txt, size=7.3, color=INK_BODY, align="right")
    # 微型利用率进度条 + 百分比
    bx0, bx1 = bounds[6][0] + 4.0, bounds[6][1] - 32.0
    if bx1 - bx0 >= 18.0:
        cv.progress_bar(fitz.Rect(bx0, y + (h - 4.5) * 0.5, bx1, y + (h + 4.5) * 0.5), row.volume_util_pct)
    cv.text_in_rect(r(6), f"{row.volume_util_pct:.1f}%", size=7.6, color=INK_HEADING, bold=True, align="right")
    cog_warn = abs(row.cog_offset_x_pct) > 15.0 or abs(row.cog_offset_y_pct) > 8.0
    cv.text_in_rect(r(7), f"{row.cog_offset_x_pct:+.1f}%/{row.cog_offset_y_pct:+.1f}%",
                    size=7.2, color=WARN_ACCENT if cog_warn else INK_BODY, bold=cog_warn, align="center")
    sr = fitz.Rect(bounds[8][0] + 4, y + 3.0, bounds[8][1] - 4, y + h - 3.0)
    cv.status_pill(sr, row.status, tr(f"status_short_{row.status}", loc), size=6.8)
    ps = f"{row.pallet_count}P·{row.stop_count}S" if row.pallet_count > 0 else f"{'散' if loc == 'zh-CN' else 'L'}·{row.stop_count}S"
    cv.text_in_rect(r(9), ps, size=7.3, color=INK_MUTED, align="center")


def _draw_sku_row(cv: VectorCanvas, s: MasterSkuSummary, bounds: List[Tuple[float, float]],
                  y: float, h: float, idx: int, unit: str) -> None:
    _draw_row_bg(cv, bounds[0][0], bounds[-1][1], y, h, idx)
    r = lambda ci: fitz.Rect(bounds[ci][0], y, bounds[ci][1], y + h)
    # 矢量色块 + 12 种黑白纹样
    sw = fitz.Rect(bounds[0][0] + 8.0, y + (h - 10.5) * 0.5, bounds[0][1] - 8.0, y + (h + 10.5) * 0.5)
    sh = cv.page.new_shape()
    draw_rounded_box(sh, sw, 2.2, fill=sku_color(s.sku_index), stroke=INK_HEADING, width=0.45)
    draw_vector_hatch(sh, sw, s.sku_index)
    sh.commit()
    cv.text_in_rect(r(1), f"#{s.sku_index:02d}", size=7.6, color=INK_HEADING, bold=True, align="center")
    cv.text_in_rect(r(2), s.sku, size=7.6, color=INK_BODY, bold=True, align="left")
    dim_txt = fmt_dim(s.l_mm, s.w_mm, s.h_mm, unit) if s.l_mm > 0 else "—"
    cv.text_in_rect(r(3), dim_txt, size=7.3, color=INK_BODY, align="left")
    cv.text_in_rect(r(4), fmt_weight(s.unit_weight_kg, unit) if s.unit_weight_kg > 0 else "—", size=7.3, color=INK_BODY, align="right")
    _draw_constraint_chips(cv, r(5), s.constraints)
    cv.text_in_rect(r(6), f"{s.requested_qty:,}", size=7.6, color=INK_BODY, align="right")
    cv.text_in_rect(r(7), f"{s.placed_qty:,}", size=7.6, color=INK_HEADING, bold=True, align="right")
    if s.shortage_qty > 0:
        sr = fitz.Rect(bounds[8][0] + 4, y + 2.8, bounds[8][1] - 4, y + h - 2.8)
        cv.pill(sr, f"{s.shortage_qty:,}", FAIL_FG, FAIL_BG, FAIL_BD, size=7.3, bold=True)
    else:
        cv.text_in_rect(r(8), "-", size=7.6, color=INK_MUTED, align="right")
    cv.text_in_rect(r(9), s.container_dist, size=7.2, color=INK_HEADER, align="left")
    cv.text_in_rect(r(10), f"{fmt_weight(s.total_weight_kg, unit)} ({s.volume_share_pct:.1f}%)", size=7.2, color=INK_BODY, align="right")


def render_manifest_pages(doc: fitz.Document, fleet: FleetReportModel) -> List[str]:
    """渲染 Page 1（及自动续页）货柜清单，返回每页 breadcrumb 列表。"""
    loc, unit = fleet.locale, fleet.options.unit_system
    crumb = tr("manifest_breadcrumb", loc)
    crumbs: List[str] = []

    _, cv, y = _new_manifest_page(doc, fleet, is_first=True)
    crumbs.append(crumb)
    y = _draw_summary_card(cv, fleet, y)

    # 表 A：货柜清单真矢量表
    tot_viol = sum(rm.metrics.violations for rm in fleet.containers)
    cv.section_heading(MARGIN, y, tr("sec_container_schedule", loc),
                       badge=tr("schedule_badge", loc, n=len(fleet.manifest_rows), v=tot_viol))
    y += 16.0
    bounds_a = _col_bounds(MARGIN, CONTENT_W, _COL_A_PCTS)
    hdrs_a = [tr(k, loc) for k in ("col_cntr_seq", "col_cntr_type", "col_cntr_seal", "col_dims_int",
                                   "col_boxes", "col_wt_util", "col_vol_util", "col_cog_xy", "col_safety", "col_plt_stops")]
    aligns_a = ("center", "center", "left", "left", "right", "right", "right", "center", "center", "center")
    y = _draw_table_header(cv, y, bounds_a, hdrs_a, aligns_a)
    row_h_a = 18.5
    for idx, row in enumerate(fleet.manifest_rows):
        if y + row_h_a > _SAFE_BOTTOM:
            _, cv, y = _new_manifest_page(doc, fleet, is_first=False)
            crumbs.append(crumb)
            y = _draw_table_header(cv, y, bounds_a, hdrs_a, aligns_a)
        _draw_schedule_row(cv, row, bounds_a, y, row_h_a, idx, loc, unit)
        y += row_h_a
    if len(fleet.manifest_rows) > 1:
        if y + row_h_a > _SAFE_BOTTOM:
            _, cv, y = _new_manifest_page(doc, fleet, is_first=False)
            crumbs.append(crumb)
        _draw_row_bg(cv, bounds_a[0][0], bounds_a[-1][1], y, row_h_a, 0, is_total=True)
        cv.text_in_rect(fitz.Rect(bounds_a[0][0], y, bounds_a[1][1], y + row_h_a),
                        f"{tr('row_total', loc)} ({len(fleet.manifest_rows)})", size=7.8, color=INK_HEADING, bold=True, align="center")
        cv.text_in_rect(fitz.Rect(bounds_a[3][0], y, bounds_a[3][1], y + row_h_a),
                        fmt_vol(fleet.total_capacity_vol_m3, unit), size=7.5, color=INK_HEADING, bold=True)
        cv.text_in_rect(fitz.Rect(bounds_a[4][0], y, bounds_a[4][1], y + row_h_a),
                        f"{fleet.total_placed:,}", size=7.8, color=INK_HEADING, bold=True, align="right")
        cv.text_in_rect(fitz.Rect(bounds_a[5][0], y, bounds_a[5][1], y + row_h_a),
                        fmt_weight(fleet.total_weight_kg, unit), size=7.5, color=INK_HEADING, bold=True, align="right")
        cv.text_in_rect(fitz.Rect(bounds_a[6][0], y, bounds_a[6][1], y + row_h_a),
                        f"{fleet.avg_volume_util_pct:.1f}%", size=7.8, color=ACCENT_DEEP, bold=True, align="right")
        cv.status_pill(fitz.Rect(bounds_a[8][0] + 4, y + 3.0, bounds_a[8][1] - 4, y + row_h_a - 3.0),
                       fleet.overall_status, tr(f"status_short_{fleet.overall_status}", loc), size=6.8)
        y += row_h_a

    # 表 B：全单 SKU 装柜汇总真矢量表（支持无限行自动跨页）
    y += 10.0
    if y + 54.0 > _SAFE_BOTTOM:
        _, cv, y = _new_manifest_page(doc, fleet, is_first=False)
        crumbs.append(crumb)
    cv.section_heading(MARGIN, y, tr("sec_master_manifest", loc),
                       badge=tr("sku_badge", loc, n=len(fleet.master_skus), s=fleet.total_shortage))
    y += 16.0
    bounds_b = _col_bounds(MARGIN, CONTENT_W, _COL_B_PCTS)
    hdrs_b = [tr(k, loc) for k in ("col_swatch", "col_code", "col_sku", "col_dim", "col_uwt", "col_const",
                                   "col_req", "col_placed", "col_short", "col_containers", "col_wt_vol")]
    aligns_b = ("center", "center", "left", "left", "right", "center", "right", "right", "right", "left", "right")
    y = _draw_table_header(cv, y, bounds_b, hdrs_b, aligns_b)
    row_h_b = 17.2
    for idx, sku in enumerate(fleet.master_skus):
        if y + row_h_b > _SAFE_BOTTOM:
            _, cv, y = _new_manifest_page(doc, fleet, is_first=False)
            crumbs.append(crumb)
            cv.section_heading(MARGIN, y, tr("sec_master_cont", loc),
                               badge=tr("sku_badge", loc, n=len(fleet.master_skus), s=fleet.total_shortage))
            y += 16.0
            y = _draw_table_header(cv, y, bounds_b, hdrs_b, aligns_b)
        _draw_sku_row(cv, sku, bounds_b, y, row_h_b, idx, unit)
        y += row_h_b

    # 表 B 合计行
    if y + row_h_b > _SAFE_BOTTOM:
        _, cv, y = _new_manifest_page(doc, fleet, is_first=False)
        crumbs.append(crumb)
        y = _draw_table_header(cv, y, bounds_b, hdrs_b, aligns_b)
    _draw_row_bg(cv, bounds_b[0][0], bounds_b[-1][1], y, row_h_b, 0, is_total=True)
    cv.text_in_rect(fitz.Rect(bounds_b[0][0], y, bounds_b[5][1], y + row_h_b),
                    f"{tr('row_total', loc)} (TOTAL)", size=7.8, color=INK_HEADING, bold=True, align="left", pad_x=6.0)
    cv.text_in_rect(fitz.Rect(bounds_b[6][0], y, bounds_b[6][1], y + row_h_b),
                    f"{fleet.total_requested:,}", size=7.8, color=INK_HEADING, bold=True, align="right")
    cv.text_in_rect(fitz.Rect(bounds_b[7][0], y, bounds_b[7][1], y + row_h_b),
                    f"{fleet.total_placed:,}", size=7.8, color=ACCENT_DEEP, bold=True, align="right")
    cv.text_in_rect(fitz.Rect(bounds_b[8][0], y, bounds_b[8][1], y + row_h_b),
                    f"{fleet.total_shortage:,}" if fleet.total_shortage > 0 else "0",
                    size=7.8, color=FAIL_FG if fleet.total_shortage > 0 else INK_HEADING, bold=True, align="right")
    cv.text_in_rect(fitz.Rect(bounds_b[9][0], y, bounds_b[9][1], y + row_h_b),
                    f"{len(fleet.manifest_rows)} {'柜' if loc == 'zh-CN' else 'Cntr'}", size=7.5, color=INK_HEADING, bold=True)
    cv.text_in_rect(fitz.Rect(bounds_b[10][0], y, bounds_b[10][1], y + row_h_b),
                    f"{fmt_weight(fleet.total_weight_kg, unit)} (100%)", size=7.4, color=INK_HEADING, bold=True, align="right")
    return crumbs
