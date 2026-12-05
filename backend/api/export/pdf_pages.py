"""单柜章节全矢量页面渲染器（总览签发页 + 分步作业页 + 附录明细页 + 全局页脚）。

用途：在 PyMuPDF Document 上为每个货柜渲染 100% 全矢量总览页、3D 等距轴测分步页与
按需托盘/轴荷/告警页，并提供两阶段统一页码与面包屑回填。
调用方：backend/api/export/pdf_builder.py。
"""
from __future__ import annotations

from typing import List, Tuple

import fitz

from .i18n import fmt_internal_dims, fmt_len_m, fmt_vol, fmt_weight, tr
from .pdf_diagrams import draw_vector_isometric_step, draw_vector_orthographic_view
from .pdf_theme import (
    ACCENT, ACCENT_DEEP, BORDER_HDR, BORDER_PRIMARY, BORDER_SUBTLE, CANVAS_BG, CARD_BG,
    CONTENT_W, FAIL_FG, INK_BODY, INK_HEADER, INK_HEADING, INK_LINE, INK_MUTED, MARGIN,
    OK_FG, PAGE_H, PAGE_W, TBL_HDR_BG, WARN_ACCENT, WARN_BD, WARN_BG, WARN_FG,
    VectorCanvas, draw_rounded_box, draw_vector_hatch, sku_color,
)
from .report_model import ContainerManifestRow, FleetReportModel, ReportModel


def _draw_kpi_card(
    cv: VectorCanvas, rect: fitz.Rect, label: str, value: str, sub: str,
    accent: Tuple[float, float, float] = ACCENT, pct: float | None = None,
) -> None:
    cv.card(rect, radius=6.0, fill=CARD_BG, stroke=BORDER_PRIMARY, width=0.7)
    sh = cv.page.new_shape()
    draw_rounded_box(sh, fitz.Rect(rect.x0 + 4.5, rect.y0 + 7.0, rect.x0 + 7.5, rect.y1 - 7.0), 1.5, fill=accent)
    sh.commit()
    cv.text(rect.x0 + 13.0, rect.y0 + 13.5, label, size=7.5, color=INK_MUTED, bold=True, max_w=rect.width - 18.0)
    cv.text(rect.x0 + 13.0, rect.y0 + 32.0, value, size=14.0, color=INK_HEADING, bold=True, max_w=rect.width - 18.0)
    if pct is not None:
        cv.progress_bar(fitz.Rect(rect.x0 + 13.0, rect.y0 + 37.5, rect.x1 - 10.0, rect.y0 + 41.5), pct, fill_color=accent)
        cv.text(rect.x0 + 13.0, rect.y1 - 4.5, sub, size=7.0, color=INK_MUTED, max_w=rect.width - 18.0)
    else:
        cv.text(rect.x0 + 13.0, rect.y1 - 7.0, sub, size=7.2, color=INK_MUTED, max_w=rect.width - 18.0)


def render_container_overview_page(
    doc: fitz.Document, model: ReportModel, fleet: FleetReportModel, cntr_row: ContainerManifestRow
) -> str:
    """渲染单柜总览、矢量三视图与底部双栏并排审计/签收页（先轻后重提交以提速）。"""
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    cv = VectorCanvas(page, init_bg=True)
    loc, unit, c, m = model.locale, model.options.unit_system, model.container, model.metrics

    title = (
        tr("cntr_overview_title", loc, label=cntr_row.cntr_label, code=c.code)
        if fleet.is_multi_container else tr("single_overview_title", loc, code=c.code)
    )
    sub = (
        f"{tr('order_no', loc)}: {fleet.order_id or '—'} · {tr('customer', loc)}: {model.options.customer or '—'} · "
        f"{tr('col_dims_int', loc)}: {fmt_internal_dims(c.length_mm, c.width_mm, c.height_mm, unit)} · "
        f"Max: {fmt_weight(c.max_payload_kg, unit)}"
    )
    y = cv.draw_header(title, sub, m.status, tr(f"status_{m.status}", loc),
                       right_meta=f"{tr('container_no', loc)}: {cntr_row.container_no or '__________'}") + 8.0

    # 5 大 KPI 卡片
    gap, kh = 8.0, 54.0
    kw = (CONTENT_W - 4.0 * gap) / 5.0
    kpis = [
        (tr("kpi_vol", loc), f"{m.volume_util_pct:.1f}%",
         f"{fmt_vol(m.used_vol_m3, unit)} / {fmt_vol(m.container_vol_m3, unit)}", ACCENT, m.volume_util_pct),
        (tr("kpi_wt", loc), f"{m.weight_util_pct:.1f}%",
         f"{fmt_weight(m.total_weight_kg, unit)} / {fmt_weight(c.max_payload_kg, unit)}", ACCENT_DEEP, m.weight_util_pct),
        (tr("kpi_boxes", loc), f"{m.placed_count:,}",
         f"{len(model.skus)} SKU · {fmt_weight(m.total_weight_kg, unit)}", OK_FG, None),
        (tr("kpi_cog", loc), f"{m.cog_offset_x_pct:+.1f}% / {m.cog_offset_y_pct:+.1f}%",
         f"{tr('axle_front', loc)} {m.axle_front_pct:.0f}% / {tr('axle_rear', loc)} {m.axle_rear_pct:.0f}%",
         WARN_ACCENT if (abs(m.cog_offset_x_pct) > 15 or abs(m.cog_offset_y_pct) > 8) else ACCENT, None),
        (tr("kpi_door", loc), f"SF {m.door_sf:.2f}", fmt_len_m(m.door_gap_mm, unit),
         FAIL_FG if m.door_sf < 1.2 else OK_FG, None),
    ]
    for i, (lbl, val, s_txt, col, pct) in enumerate(kpis):
        x0 = MARGIN + i * (kw + gap)
        _draw_kpi_card(cv, fitz.Rect(x0, y, x0 + kw, y + kh), lbl, val, s_txt, accent=col, pct=pct)
    y += kh + 8.0

    # 先绘制底部双栏并排（合规审计 + 月台手写签收栏），再绘中部三视图大路径流
    by0, by1 = 496.0, 554.0
    bw = (CONTENT_W - 10.0) * 0.5
    audit_r = fitz.Rect(MARGIN, by0, MARGIN + bw, by1)
    sign_r = fitz.Rect(MARGIN + bw + 10.0, by0, PAGE_W - MARGIN, by1)
    cv.card(audit_r, radius=6.0)
    cv.section_heading(audit_r.x0 + 8.0, audit_r.y0 + 6.0, tr("audit_title", loc))
    cv.text(audit_r.x0 + 10.0, audit_r.y0 + 31.0,
            tr("audit_summary", loc, collisions=m.collisions, violations=m.violations, alerts=len(m.alerts), pallets=m.pallet_count),
            size=8.0, color=INK_HEADING, bold=True, max_w=audit_r.width - 20.0)
    cv.text(audit_r.x0 + 10.0, audit_r.y0 + 46.0, m.alerts[0] if m.alerts else tr("audit_ok", loc), size=7.6,
            color=FAIL_FG if m.status == "FAIL" else (WARN_FG if m.alerts else OK_FG), max_w=audit_r.width - 20.0)

    cv.card(sign_r, radius=6.0)
    cv.section_heading(sign_r.x0 + 8.0, sign_r.y0 + 6.0, tr("sign_title", loc))
    sh = page.new_shape()
    half_sw = (sign_r.width - 24.0) * 0.5
    for lbl, col_i, row_i in ((tr("sign_loader", loc), 0, 0), (tr("sign_inspector", loc), 1, 0),
                              (tr("sign_seal", loc), 0, 1), (tr("sign_date", loc), 1, 1)):
        fx, fy = sign_r.x0 + 10.0 + col_i * (half_sw + 8.0), sign_r.y0 + (33.0 if row_i == 0 else 48.5)
        lw_txt = cv.text(fx, fy, f"{lbl}: ", size=7.8, color=INK_HEADER, bold=True)
        sh.draw_line((fx + lw_txt + 2.0, fy + 1.0), (fx + half_sw - 4.0, fy + 1.0))
    sh.finish(color=INK_LINE, width=0.65)
    sh.commit()

    # 黄金中部矢量正交三视图白卡片
    trip_card = fitz.Rect(MARGIN, y, PAGE_W - MARGIN, 488.0)
    cv.card(trip_card, radius=8.0)
    cv.section_heading(trip_card.x0 + 10.0, trip_card.y0 + 7.0, tr("triptych_title", loc))
    inner = fitz.Rect(trip_card.x0 + 10.0, trip_card.y0 + 24.0, trip_card.x1 - 10.0, trip_card.y1 - 8.0)
    lw, hh = (inner.width - 8.0) * 0.67, (inner.height - 6.0) * 0.5
    draw_vector_orthographic_view(page, fitz.Rect(inner.x0, inner.y0, inner.x0 + lw, inner.y0 + hh), model, "top")
    draw_vector_orthographic_view(page, fitz.Rect(inner.x0, inner.y0 + hh + 6.0, inner.x0 + lw, inner.y1), model, "side")
    draw_vector_orthographic_view(page, fitz.Rect(inner.x0 + lw + 8.0, inner.y0, inner.x1, inner.y1), model, "rear")
    return tr("overview_breadcrumb", loc, label=cntr_row.cntr_label, code=c.code)


def _draw_step_table_cols(cv: VectorCanvas, x0: float, x1: float, y_top: float,
                          rows: List[Tuple[int, str, int, str, float]], loc: str, unit: str, *, compact: bool = False) -> None:
    w = x1 - x0
    pcts = (9.0, 11.0, 38.0, 14.0, 11.0, 17.0) if compact else (7.0, 9.0, 38.0, 14.0, 13.0, 19.0)
    bounds, cur = [], x0
    for i, p in enumerate(pcts):
        nxt = x1 if i == len(pcts) - 1 else cur + w * (p / 100.0)
        bounds.append((cur, nxt)); cur = nxt
    hh, rh, fs = (15.5, 15.5, 6.6) if compact else (17.0, 16.5, 7.3)
    # 单 Shape 批量绘制表头 + 全部行背景/细线/色块
    sh = cv.page.new_shape()
    draw_rounded_box(sh, fitz.Rect(x0, y_top, x1, y_top + hh), 3.0, fill=TBL_HDR_BG)
    sh.draw_line((x0, y_top + hh), (x1, y_top + hh))
    sh.finish(color=BORDER_HDR, width=0.7)
    pad_sw = 3.0 if compact else 6.0
    for idx, (s_idx, _, _, _, _) in enumerate(rows):
        ry = y_top + hh + idx * rh
        sh.draw_rect(fitz.Rect(x0, ry, x1, ry + rh))
        sh.finish(color=None, fill=CARD_BG if idx % 2 == 0 else CANVAS_BG, width=0.0)
        sh.draw_line((x0, ry + rh), (x1, ry + rh))
        sh.finish(color=BORDER_SUBTLE, width=0.4)
        sw = fitz.Rect(bounds[0][0] + pad_sw, ry + 2.8, bounds[0][1] - pad_sw, ry + rh - 2.8)
        draw_rounded_box(sh, sw, 2.0, fill=sku_color(s_idx), stroke=INK_HEADING, width=0.38)
        draw_vector_hatch(sh, sw, s_idx)
    sh.commit()

    hdrs = [tr(k, loc) for k in ("col_swatch", "col_code", "col_sku", "col_qty", "col_orient", "col_twt")]
    for (cx0, cx1), h_txt, al in zip(bounds, hdrs, ("center", "center", "left", "right", "center", "right")):
        cv.text_in_rect(fitz.Rect(cx0, y_top, cx1, y_top + hh), h_txt, size=fs, color=INK_HEADER, bold=True, align=al, pad_x=2.0)
    for idx, (s_idx, s_name, qty, orient, wt) in enumerate(rows):
        ry = y_top + hh + idx * rh
        cv.text_in_rect(fitz.Rect(bounds[1][0], ry, bounds[1][1], ry + rh), f"#{s_idx:02d}", size=fs, color=INK_HEADING, bold=True, align="center", pad_x=1.5)
        cv.text_in_rect(fitz.Rect(bounds[2][0], ry, bounds[2][1], ry + rh), s_name, size=fs, color=INK_BODY, bold=True, pad_x=2.0)
        cv.text_in_rect(fitz.Rect(bounds[3][0], ry, bounds[3][1], ry + rh), f"{qty:,}", size=fs + 0.2, color=ACCENT_DEEP, bold=True, align="right", pad_x=2.0)
        cv.text_in_rect(fitz.Rect(bounds[4][0], ry, bounds[4][1], ry + rh), orient, size=fs - 0.2, color=INK_MUTED, align="center", pad_x=1.5)
        cv.text_in_rect(fitz.Rect(bounds[5][0], ry, bounds[5][1], ry + rh), fmt_weight(wt, unit), size=fs, color=INK_BODY, align="right", pad_x=2.0)


def _draw_step_table(cv: VectorCanvas, rect: fitz.Rect, rows: List[Tuple[int, str, int, str, float]],
                     loc: str, unit: str) -> None:
    cv.card(rect, radius=6.0)
    cv.section_heading(rect.x0 + 8.0, rect.y0 + 6.0, tr("step_tbl_title", loc))
    x0, x1, y_top = rect.x0 + 8.0, rect.x1 - 8.0, rect.y0 + 22.0
    if len(rows) <= 7:
        _draw_step_table_cols(cv, x0, x1, y_top, rows, loc, unit, compact=False)
    else:
        mid, half_w = (len(rows) + 1) // 2, (x1 - x0 - 6.0) * 0.5
        _draw_step_table_cols(cv, x0, x0 + half_w, y_top, rows[:mid], loc, unit, compact=True)
        _draw_step_table_cols(cv, x0 + half_w + 6.0, x1, y_top, rows[mid:], loc, unit, compact=True)


def render_vector_step_pages(
    doc: fitz.Document, model: ReportModel, cntr_row: ContainerManifestRow, step_idx: int
) -> List[str]:
    """渲染分步装柜作业页（先画表格/注意事项，最后提交 3D/顶/侧大图以达极致性能）。"""
    step = model.steps[step_idx]
    loc, unit, total_steps = model.locale, model.options.unit_system, len(model.steps)
    crumb = tr("step_breadcrumb", loc, label=cntr_row.cntr_label, step=step.step_no, total=total_steps)
    crumbs: List[str] = []

    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    cv = VectorCanvas(page, init_bg=True)
    title = tr("step_title", loc, label=cntr_row.cntr_label, step=step.step_no, total=total_steps)
    x_rng = tr("step_x_range", loc, x0=fmt_len_m(step.x_start_mm, unit), x1=fmt_len_m(step.x_end_mm, unit))
    sub = f"{x_rng} · {tr('step_subtotal', loc, count=step.count, weight=fmt_weight(step.total_weight_kg, unit))}"
    y = cv.draw_header(title, sub, model.metrics.status, tr(f"status_{model.metrics.status}", loc),
                       right_meta=f"{model.container.code} · {step.count} pcs") + 8.0

    # 先绘制底部指令表与现场注意事项（轻量文本先写入）
    bot_y0, bot_y1 = 400.0, 554.0
    tbl_w = (CONTENT_W - 8.0) * 0.68
    _draw_step_table(cv, fitz.Rect(MARGIN, bot_y0, MARGIN + tbl_w, bot_y1), step.sku_breakdown[:14], loc, unit)

    note_r = fitz.Rect(MARGIN + tbl_w + 8.0, bot_y0, PAGE_W - MARGIN, bot_y1)
    cv.card(note_r, radius=6.0, fill=WARN_BG, stroke=WARN_BD, width=0.75)
    cv.text(note_r.x0 + 10.0, note_r.y0 + 15.5, f"▲ {tr('notes_title', loc)}", size=8.5, color=WARN_FG, bold=True)
    for i, note in enumerate(step.notes[:4]):
        cv.text(note_r.x0 + 10.0, note_r.y0 + 30.0 + i * 14.5, f"• {note}", size=7.4, color=INK_BODY, max_w=note_r.width - 18.0)
    cv.text(note_r.x0 + 10.0, note_r.y1 - 10.0, tr("step_check_box", loc), size=7.6, color=INK_HEADING, bold=True)

    # 后绘制中部：左 56% 矢量 3D 等距轴测 + 右 44% 顶/侧视图
    mid_y1 = 392.0
    left_w = (CONTENT_W - 8.0) * 0.56
    iso_r = fitz.Rect(MARGIN, y, MARGIN + left_w, mid_y1)
    rx0 = MARGIN + left_w + 8.0
    rh_half = (mid_y1 - y - 6.0) * 0.5
    top_card = fitz.Rect(rx0, y, PAGE_W - MARGIN, y + rh_half)
    side_card = fitz.Rect(rx0, y + rh_half + 6.0, PAGE_W - MARGIN, mid_y1)
    sh_cards = page.new_shape()
    draw_rounded_box(sh_cards, iso_r, 8.0, fill=CARD_BG, stroke=BORDER_PRIMARY, width=0.75)
    draw_rounded_box(sh_cards, top_card, 6.0, fill=CARD_BG, stroke=BORDER_PRIMARY, width=0.75)
    draw_rounded_box(sh_cards, side_card, 6.0, fill=CARD_BG, stroke=BORDER_PRIMARY, width=0.75)
    sh_cards.commit()
    draw_vector_isometric_step(page, fitz.Rect(iso_r.x0 + 6, iso_r.y0 + 6, iso_r.x1 - 6, iso_r.y1 - 6), model, step_idx)
    draw_vector_orthographic_view(page, fitz.Rect(top_card.x0 + 5, top_card.y0 + 5, top_card.x1 - 5, top_card.y1 - 5),
                                  model, "top", highlight_step=step_idx, show_cog=False, show_labels=False)
    draw_vector_orthographic_view(page, fitz.Rect(side_card.x0 + 5, side_card.y0 + 5, side_card.x1 - 5, side_card.y1 - 5),
                                  model, "side", highlight_step=step_idx, show_cog=False, show_labels=False)
    crumbs.append(crumb)

    rem = step.sku_breakdown[14:]
    while rem:
        chunk, rem = rem[:28], rem[28:]
        p2 = doc.new_page(width=PAGE_W, height=PAGE_H)
        cv2 = VectorCanvas(p2, init_bg=True)
        y2 = cv2.draw_header(f"{title} (Cont.)", sub, model.metrics.status, tr(f"status_{model.metrics.status}", loc)) + 8.0
        _draw_step_table(cv2, fitz.Rect(MARGIN, y2, PAGE_W - MARGIN, 554.0), chunk, loc, unit)
        crumbs.append(crumb)
    return crumbs


def render_vector_appendix_page(doc: fitz.Document, model: ReportModel, cntr_row: ContainerManifestRow) -> str:
    """渲染按需托盘、轴荷与安全告警明细页。"""
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    cv = VectorCanvas(page, init_bg=True)
    loc, unit, m = model.locale, model.options.unit_system, model.metrics
    y = cv.draw_header(tr("app_title", loc, label=cntr_row.cntr_label),
                       f"{model.container.code} · {fmt_weight(m.total_weight_kg, unit)}",
                       m.status, tr(f"status_{m.status}", loc)) + 8.0

    left_w = (CONTENT_W - 10.0) * 0.42
    ax_r = fitz.Rect(MARGIN, y, MARGIN + left_w, y + 128.0)
    cv.card(ax_r, radius=8.0)
    cv.section_heading(ax_r.x0 + 10.0, ax_r.y0 + 8.0, tr("axle_title", loc))
    bar = fitz.Rect(ax_r.x0 + 12.0, ax_r.y0 + 34.0, ax_r.x1 - 12.0, ax_r.y0 + 50.0)
    split_x = bar.x0 + bar.width * (m.axle_front_pct / 100.0)
    sh = page.new_shape()
    draw_rounded_box(sh, fitz.Rect(bar.x0, bar.y0, split_x, bar.y1), 4.0, fill=ACCENT)
    draw_rounded_box(sh, fitz.Rect(split_x + 1.5, bar.y0, bar.x1, bar.y1), 4.0, fill=WARN_ACCENT)
    sh.commit()
    cv.text(bar.x0, bar.y1 + 14.0, f"{tr('axle_front', loc)}: {m.axle_front_pct:.1f}%", size=8.0, color=ACCENT_DEEP, bold=True)
    cv.text(bar.x1, bar.y1 + 14.0, f"{tr('axle_rear', loc)}: {m.axle_rear_pct:.1f}%", size=8.0, color=WARN_FG, bold=True, align="right")
    cx, cy, cz = m.cog_mm
    cv.text(ax_r.x0 + 12.0, ax_r.y0 + 86.0, f"CoG: ({fmt_len_m(cx, unit)}, {fmt_len_m(cy, unit)}, {fmt_len_m(cz, unit)})", size=8.0, color=INK_HEADING, bold=True)
    cv.text(ax_r.x0 + 12.0, ax_r.y0 + 104.0, f"ΔX: {m.cog_offset_x_pct:+.1f}%   ΔY: {m.cog_offset_y_pct:+.1f}%   Door SF: {m.door_sf:.2f}", size=7.8, color=INK_MUTED)

    al_r = fitz.Rect(MARGIN, ax_r.y1 + 8.0, MARGIN + left_w, 554.0)
    cv.card(al_r, radius=8.0)
    cv.section_heading(al_r.x0 + 10.0, al_r.y0 + 8.0, tr("alerts_title", loc))
    if m.alerts:
        for i, alert in enumerate(m.alerts[:12]):
            cv.text(al_r.x0 + 12.0, al_r.y0 + 30.0 + i * 16.0, f"• {alert}", size=7.8, color=FAIL_FG if m.status == "FAIL" else WARN_FG, max_w=al_r.width - 24.0)
    else:
        cv.text(al_r.x0 + 12.0, al_r.y0 + 30.0, f"✓ {tr('no_alerts', loc)}", size=8.0, color=OK_FG, bold=True)

    pr = fitz.Rect(MARGIN + left_w + 10.0, y, PAGE_W - MARGIN, 554.0)
    cv.card(pr, radius=8.0)
    cv.section_heading(pr.x0 + 10.0, pr.y0 + 8.0, tr("pallets_title", loc))
    if not model.pallets:
        cv.text(pr.x0 + 12.0, pr.y0 + 38.0, tr("no_pallets", loc), size=8.2, color=INK_MUTED)
    else:
        px0, px1 = pr.x0 + 10.0, pr.x1 - 10.0
        pw, bnds, cur = px1 - px0, [], px0
        for i, p in enumerate((16.0, 12.0, 18.0, 22.0, 32.0)):
            nxt = px1 if i == 4 else cur + pw * (p / 100.0)
            bnds.append((cur, nxt)); cur = nxt
        py, rh = pr.y0 + 26.0, 17.0
        sh_t = page.new_shape()
        draw_rounded_box(sh_t, fitz.Rect(px0, py, px1, py + 18.0), 3.0, fill=TBL_HDR_BG)
        for idx in range(min(24, len(model.pallets))):
            ry = py + 18.0 + idx * rh
            sh_t.draw_rect(fitz.Rect(px0, ry, px1, ry + rh))
            sh_t.finish(color=None, fill=CARD_BG if idx % 2 == 0 else CANVAS_BG)
            sh_t.draw_line((px0, ry + rh), (px1, ry + rh))
            sh_t.finish(color=BORDER_SUBTLE, width=0.45)
        sh_t.commit()
        for (bx0, bx1), k, al in zip(bnds, ("col_pallet", "col_qty", "col_twt", "col_pos", "col_skus"),
                                     ("left", "right", "right", "center", "left")):
            cv.text_in_rect(fitz.Rect(bx0, py, bx1, py + 18.0), tr(k, loc), size=7.4, color=INK_HEADER, bold=True, align=al)
        for idx, plt in enumerate(model.pallets[:24]):
            ry = py + 18.0 + idx * rh
            cv.text_in_rect(fitz.Rect(bnds[0][0], ry, bnds[0][1], ry + rh), plt.pallet_id, size=7.4, color=ACCENT_DEEP, bold=True)
            cv.text_in_rect(fitz.Rect(bnds[1][0], ry, bnds[1][1], ry + rh), f"{plt.box_count:,}", size=7.4, color=INK_HEADING, bold=True, align="right")
            cv.text_in_rect(fitz.Rect(bnds[2][0], ry, bnds[2][1], ry + rh), fmt_weight(plt.total_weight_kg, unit), size=7.4, color=INK_BODY, align="right")
            cv.text_in_rect(fitz.Rect(bnds[3][0], ry, bnds[3][1], ry + rh), f"({plt.x_mm/1000:.2f}, {plt.y_mm/1000:.2f})", size=7.2, color=INK_MUTED, align="center")
            cv.text_in_rect(fitz.Rect(bnds[4][0], ry, bnds[4][1], ry + rh), ", ".join(plt.skus), size=7.2, color=INK_BODY)
    return tr("appendix_breadcrumb", loc, label=cntr_row.cntr_label)


def stamp_footers(doc: fitz.Document, breadcrumbs: List[str], locale: str, remark: str = "") -> None:
    """两阶段收尾回填：按 doc[idx] 安全访问每页，统一写入页码、面包屑与底部备注。"""
    total = len(doc)
    left_txt = f"{tr('remark', locale)}: {remark}" if remark else "3D-AICIVS · Vector Work Order"
    for idx in range(total):
        page = doc[idx]
        crumb = breadcrumbs[idx] if idx < len(breadcrumbs) else ""
        cv = VectorCanvas(page, init_bg=False, register_font=False)
        sh = page.new_shape()
        sh.draw_line((MARGIN, PAGE_H - 22.0), (PAGE_W - MARGIN, PAGE_H - 22.0))
        sh.finish(color=BORDER_SUBTLE, width=0.5)
        sh.commit()
        cv.text(MARGIN, PAGE_H - 10.0, left_txt, size=7.2, color=INK_MUTED, max_w=CONTENT_W * 0.55)
        cv.text(PAGE_W - MARGIN, PAGE_H - 10.0, f"{tr('page_footer', locale, page=idx + 1, total=total)} · {crumb}", size=7.2, color=INK_MUTED, align="right")
