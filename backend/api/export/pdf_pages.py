"""瑞士工业风多页 PDF 页面排版渲染器。

用途：渲染 Page 1（总览与签发单）、Page 2（SKU 图例与总清单）、
Page 3+（3D 等距轴测 + 顶/侧视图分步作业页）与可选末页（重心轴荷与托盘/告警）。
输入：ReportModel、PdfTheme、画布宽高 (w, h) 与页码；输出：PIL.Image.Image (RGB)。
调用方：pdf_builder.py。
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw

from .i18n import fmt_dim, fmt_len_m, fmt_vol, fmt_weight, tr
from .pdf_diagrams import draw_isometric_step, draw_orthographic_view
from .pdf_theme import (
    BG_PAGE, BG_PANEL, BORDER, BORDER_DARK, DANGER_RED, DOOR_ORANGE,
    INK, INK_MUTED, NAVY, NAVY_SOFT, SAFE_GREEN, WARN_AMBER, PdfTheme,
)
from .report_model import ReportModel


def _draw_header(draw: ImageDraw.ImageDraw, w: int, theme: PdfTheme, title: str, subtitle: str, right_text: str = "") -> int:
    s = theme.scale
    hh = int(72 * s)
    draw.rectangle([0, 0, w, hh], fill=NAVY)
    draw.rectangle([0, hh, w, hh + int(4 * s)], fill=DOOR_ORANGE)
    draw.text((int(28 * s), int(12 * s)), title, fill=BG_PAGE, font=theme.font(22))
    draw.text((int(28 * s), int(44 * s)), subtitle, fill=(203, 213, 225), font=theme.font(11))
    if right_text:
        draw.text((w - int(290 * s), int(24 * s)), right_text, fill=(226, 232, 240), font=theme.font(12))
    return hh + int(14 * s)


def _draw_footer(draw: ImageDraw.ImageDraw, w: int, h: int, theme: PdfTheme, loc: str, page_no: int, total_pages: int) -> None:
    s = theme.scale
    y = h - int(24 * s)
    draw.line([(int(28 * s), y - int(4 * s)), (w - int(28 * s), y - int(4 * s))], fill=BORDER, width=1)
    draw.text((w - int(190 * s), y), tr("page_footer", loc, page=page_no, total=total_pages), fill=INK_MUTED, font=theme.font(10))


def _draw_status_badge(draw: ImageDraw.ImageDraw, x: int, y: int, status: str, loc: str, theme: PdfTheme) -> None:
    """形状+文字双编码状态徽章（圆形✔ PASS / 三角▲ CHECK / 八边形✖ FAIL）。"""
    s = theme.scale
    bw, bh, col = int(200 * s), int(42 * s), theme.status_rgb(status)
    draw.rounded_rectangle([x, y, x + bw, y + bh], radius=int(6 * s), fill=col)
    cx, cy, r, lw = x + int(22 * s), y + bh // 2, int(12 * s), max(2, int(2 * s))
    if status == "PASS":
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=BG_PAGE, width=lw)
        draw.line([(cx - r * 0.45, cy), (cx - r * 0.1, cy + r * 0.4), (cx + r * 0.5, cy - r * 0.4)], fill=BG_PAGE, width=lw)
    elif status == "CHECK":
        draw.polygon([(cx, cy - r), (cx + r, cy + r * 0.85), (cx - r, cy + r * 0.85)], outline=BG_PAGE)
        draw.line([(cx, cy - r * 0.35), (cx, cy + r * 0.25)], fill=BG_PAGE, width=lw)
        draw.ellipse([cx - 2, cy + r * 0.45, cx + 2, cy + r * 0.65], fill=BG_PAGE)
    else:
        pts = [(cx + r * math.cos(math.pi / 8 + i * math.pi / 4), cy + r * math.sin(math.pi / 8 + i * math.pi / 4)) for i in range(8)]
        draw.polygon(pts, outline=BG_PAGE)
        d = r * 0.42
        draw.line([(cx - d, cy - d), (cx + d, cy + d)], fill=BG_PAGE, width=lw)
        draw.line([(cx + d, cy - d), (cx - d, cy + d)], fill=BG_PAGE, width=lw)
    draw.text((x + int(42 * s), y + int(11 * s)), tr(f"status_{status}", loc), fill=BG_PAGE, font=theme.font(14))


def render_cover_page(model: ReportModel, theme: PdfTheme, w: int, h: int, page_no: int, total_pages: int) -> Image.Image:
    """Page 1: 总览与安全签发单。"""
    img = Image.new("RGB", (w, h), BG_PAGE)
    draw = ImageDraw.Draw(img)
    s, loc, unit, opts, m, c = theme.scale, model.locale, model.options.unit_system, model.options, model.metrics, model.container
    ed_txt = tr("edition_full" if opts.edition == "full" else "edition_client", loc)
    y = _draw_header(draw, w, theme, tr("doc_title", loc), f"{tr('doc_subtitle', loc)} · {ed_txt} · {model.generated_at}")
    _draw_status_badge(draw, w - int(228 * s), int(15 * s), m.status, loc, theme)

    mx, meta_h = int(28 * s), int(38 * s)
    draw.rectangle([mx, y, w - mx, y + meta_h], fill=NAVY_SOFT, outline=BORDER, width=1)
    fields = [
        (tr("order_no", loc), opts.order_no), (tr("container_no", loc), opts.container_no),
        (tr("customer", loc), opts.customer),
        (tr("container_spec", loc), f"{c.code} ({fmt_len_m(c.length_mm, unit)}×{fmt_len_m(c.width_mm, unit)}×{fmt_len_m(c.height_mm, unit)})"),
        (tr("remark", loc), opts.remark),
    ]
    cw_col = (w - 2 * mx) // len(fields)
    for i, (lbl, val) in enumerate(fields):
        fx = mx + i * cw_col + int(10 * s)
        draw.text((fx, y + int(10 * s)), f"{lbl}:", fill=NAVY, font=theme.font(11))
        vx = fx + int(68 * s)
        if val:
            draw.text((vx, y + int(10 * s)), val[:28], fill=INK, font=theme.font(11))
        else:
            draw.line([(vx, y + int(25 * s)), (mx + (i + 1) * cw_col - int(14 * s), y + int(25 * s))], fill=BORDER_DARK, width=1)
    y += meta_h + int(12 * s)

    kpi_h, gap = int(76 * s), int(12 * s)
    kw = (w - 2 * mx - 4 * gap) // 5
    kpis = [
        (tr("kpi_vol", loc), f"{m.volume_util_pct:.1f}%", f"{fmt_vol(m.used_vol_m3, unit)} / {fmt_vol(m.container_vol_m3, unit)}", NAVY),
        (tr("kpi_wt", loc), f"{m.weight_util_pct:.1f}%", f"{fmt_weight(m.total_weight_kg, unit)} / {fmt_weight(c.max_payload_kg, unit)}", NAVY),
        (tr("kpi_boxes", loc), f"{m.placed_count} / {m.requested_count}", fmt_weight(m.total_weight_kg, unit), SAFE_GREEN if m.placed_count >= m.requested_count else WARN_AMBER),
        (tr("kpi_cog", loc), f"X {m.cog_offset_x_pct:+.1f}% | Y {m.cog_offset_y_pct:+.1f}%", f"{tr('axle_front', loc)} {m.axle_front_pct:.0f}% / {m.axle_rear_pct:.0f}%", SAFE_GREEN if abs(m.cog_offset_x_pct) <= 15 and abs(m.cog_offset_y_pct) <= 8 else WARN_AMBER),
        (tr("kpi_door", loc), f"SF {m.door_sf:.2f}", fmt_len_m(m.door_gap_mm, unit), SAFE_GREEN if m.door_sf >= 1.2 else DANGER_RED),
    ]
    for i, (lbl, big, sub, accent) in enumerate(kpis):
        kx = mx + i * (kw + gap)
        draw.rectangle([kx, y, kx + kw, y + kpi_h], fill=BG_PANEL, outline=BORDER, width=1)
        draw.rectangle([kx, y, kx + int(5 * s), y + kpi_h], fill=accent)
        draw.text((kx + int(12 * s), y + int(7 * s)), lbl, fill=INK_MUTED, font=theme.font(10))
        draw.text((kx + int(12 * s), y + int(25 * s)), big, fill=INK, font=theme.font(18))
        draw.text((kx + int(12 * s), y + int(53 * s)), sub, fill=INK_MUTED, font=theme.font(9))
    y += kpi_h + int(12 * s)

    sign_h, audit_h = int(68 * s), int(76 * s)
    diag_h = h - y - audit_h - sign_h - int(48 * s)
    rear_w = int((w - 2 * mx - gap) * 0.27)
    left_w, top_h = w - 2 * mx - gap - rear_w, (diag_h - gap) // 2
    draw_orthographic_view(img, (mx, y, mx + left_w, y + top_h), model, "top", theme)
    draw_orthographic_view(img, (mx, y + top_h + gap, mx + left_w, y + diag_h), model, "side", theme)
    draw_orthographic_view(img, (mx + left_w + gap, y, w - mx, y + diag_h), model, "rear", theme)
    y += diag_h + int(12 * s)

    draw.rectangle([mx, y, w - mx, y + audit_h], fill=BG_PANEL, outline=BORDER, width=1)
    draw.text((mx + int(12 * s), y + int(8 * s)), tr("audit_title", loc), fill=NAVY, font=theme.font(12))
    draw.text((mx + int(180 * s), y + int(9 * s)), tr("audit_summary", loc, collisions=m.collisions, violations=m.violations, alerts=len(m.alerts), pallets=m.pallet_count), fill=INK_MUTED, font=theme.font(11))
    msg = (" · ".join(m.alerts[:2])) if m.alerts else tr("audit_ok", loc)
    draw.text((mx + int(12 * s), y + int(34 * s)), msg[:120], fill=DANGER_RED if m.status == "FAIL" else (WARN_AMBER if m.alerts else SAFE_GREEN), font=theme.font(12))
    y += audit_h + int(12 * s)

    draw.rectangle([mx, y, w - mx, y + sign_h], fill=BG_PAGE, outline=BORDER_DARK, width=1)
    sign_cols = [tr("sign_loader", loc), tr("sign_inspector", loc), tr("sign_seal", loc), tr("sign_date", loc)]
    sw = (w - 2 * mx) // len(sign_cols)
    for i, slbl in enumerate(sign_cols):
        sx = mx + i * sw + int(14 * s)
        draw.text((sx, y + int(10 * s)), slbl, fill=NAVY, font=theme.font(11))
        draw.line([(sx, y + int(48 * s)), (mx + (i + 1) * sw - int(18 * s), y + int(48 * s))], fill=BORDER_DARK, width=1)
    _draw_footer(draw, w, h, theme, loc, page_no, total_pages)
    return img


def render_sku_legend_page(model: ReportModel, theme: PdfTheme, w: int, h: int, page_no: int, total_pages: int) -> Image.Image:
    """Page 2: SKU 颜色纹理图例与装柜总清单。"""
    img = Image.new("RGB", (w, h), BG_PAGE)
    draw = ImageDraw.Draw(img)
    s, loc, unit = theme.scale, model.locale, model.options.unit_system
    y = _draw_header(draw, w, theme, tr("p2_title", loc), f"{model.container.code} · {len(model.skus)} SKUs · {model.metrics.placed_count} pcs", model.generated_at)

    mx, tw = int(28 * s), w - int(56 * s)
    cols = [
        (tr("col_swatch", loc), 0.06), (tr("col_code", loc), 0.06), (tr("col_sku", loc), 0.17),
        (tr("col_dim", loc), 0.16), (tr("col_uwt", loc), 0.08), (tr("col_const", loc), 0.13),
        (tr("col_req", loc), 0.06), (tr("col_placed", loc), 0.06), (tr("col_short", loc), 0.06),
        (tr("col_twt", loc), 0.09), (tr("col_vshare", loc), 0.07),
    ]
    xs = [mx]
    for _, frac in cols:
        xs.append(xs[-1] + int(tw * frac))
    xs[-1] = w - mx

    hdr_h = int(32 * s)
    draw.rectangle([mx, y, w - mx, y + hdr_h], fill=NAVY)
    for i, (name, _) in enumerate(cols):
        draw.text((xs[i] + int(6 * s), y + int(8 * s)), name, fill=BG_PAGE, font=theme.font(11))
    y += hdr_h

    max_rows = max(1, min(len(model.skus), int((h - y - int(95 * s)) // int(30 * s))))
    row_h = min(int(34 * s), max(int(24 * s), (h - y - int(95 * s)) // max(max_rows, 1)))
    f_row = theme.font(10)
    for idx, sk in enumerate(model.skus[:max_rows]):
        draw.rectangle([mx, y, w - mx, y + row_h], fill=BG_PAGE if idx % 2 == 0 else BG_PANEL, outline=BORDER, width=1)
        theme.fill_textured_rect(img, draw, (xs[0] + int(8 * s), y + int(5 * s), xs[1] - int(8 * s), y + row_h - int(5 * s)), sk.sku_index)
        vals = ["", f"#{sk.sku_index:02d}", sk.sku[:24], fmt_dim(sk.l_mm, sk.w_mm, sk.h_mm, unit), fmt_weight(sk.unit_weight_kg, unit), "/".join(sk.constraints), str(sk.requested_qty), str(sk.placed_qty), str(sk.shortage_qty), fmt_weight(sk.total_weight_kg, unit), f"{sk.volume_share_pct:.1f}%"]
        for ci in range(1, len(cols)):
            draw.text((xs[ci] + int(6 * s), y + int(7 * s)), vals[ci], fill=DANGER_RED if (ci == 8 and sk.shortage_qty > 0) else INK, font=f_row)
        y += row_h

    draw.rectangle([mx, y, w - mx, y + int(34 * s)], fill=NAVY_SOFT, outline=NAVY, width=1)
    tot_vals = {2: tr("row_total", loc), 6: str(sum(sk.requested_qty for sk in model.skus)), 7: str(model.metrics.placed_count), 8: str(sum(sk.shortage_qty for sk in model.skus)), 9: fmt_weight(model.metrics.total_weight_kg, unit), 10: "100.0%"}
    for ci, val in tot_vals.items():
        draw.text((xs[ci] + int(6 * s), y + int(9 * s)), val, fill=NAVY, font=theme.font(11))
    _draw_footer(draw, w, h, theme, loc, page_no, total_pages)
    return img


def render_step_page(model: ReportModel, step_idx: int, theme: PdfTheme, w: int, h: int, page_no: int, total_pages: int) -> Image.Image:
    """Page 3+: 分步装柜作业页（左侧 56% 3D 等距轴测 + 右侧上下 Top/Side + 底部指令表）。"""
    img = Image.new("RGB", (w, h), BG_PAGE)
    draw = ImageDraw.Draw(img)
    s, loc, unit, st = theme.scale, model.locale, model.options.unit_system, model.steps[step_idx]
    x_rng = tr("step_x_range", loc, x0=fmt_len_m(st.x_start_mm, unit), x1=fmt_len_m(st.x_end_mm, unit))
    sub = f"{x_rng}  ·  {tr('step_subtotal', loc, count=st.count, weight=fmt_weight(st.total_weight_kg, unit))}"
    y = _draw_header(draw, w, theme, tr("step_title", loc, step=st.step_no, total=len(model.steps)), sub, model.container.code)

    mx, gap, bot_h = int(28 * s), int(12 * s), int(245 * s)
    mid_h = h - y - bot_h - int(42 * s)
    iso_w = int((w - 2 * mx - gap) * 0.56)
    rt_x, top_h = mx + iso_w + gap, (mid_h - gap) // 2
    draw_isometric_step(img, (mx, y, mx + iso_w, y + mid_h), model, step_idx, theme)
    draw_orthographic_view(img, (rt_x, y, w - mx, y + top_h), model, "top", theme, highlight_step=step_idx)
    draw_orthographic_view(img, (rt_x, y + top_h + gap, w - mx, y + mid_h), model, "side", theme, highlight_step=step_idx)

    by = y + mid_h + int(12 * s)
    tbl_w = int((w - 2 * mx - gap) * 0.68)
    draw.rectangle([mx, by, mx + tbl_w, by + bot_h], fill=BG_PANEL, outline=BORDER, width=1)
    draw.rectangle([mx, by, mx + tbl_w, by + int(28 * s)], fill=NAVY)
    draw.text((mx + int(10 * s), by + int(6 * s)), f"{tr('step_tbl_title', loc)} ({x_rng})", fill=BG_PAGE, font=theme.font(11))

    cols = [(tr("col_swatch", loc), 0.08), (tr("col_code", loc), 0.10), (tr("col_sku", loc), 0.34), (tr("col_qty", loc), 0.14), (tr("col_orient", loc), 0.16), (tr("col_twt", loc), 0.18)]
    cxs = [mx]
    for _, frac in cols:
        cxs.append(cxs[-1] + int(tbl_w * frac))
    cxs[-1] = mx + tbl_w
    ry = by + int(28 * s)
    draw.rectangle([mx, ry, mx + tbl_w, ry + int(24 * s)], fill=NAVY_SOFT, outline=BORDER, width=1)
    for i, (cname, _) in enumerate(cols):
        draw.text((cxs[i] + int(6 * s), ry + int(5 * s)), cname, fill=NAVY, font=theme.font(10))
    ry += int(24 * s)
    row_h = int(26 * s)
    for s_idx, sku_name, cnt, orient, swt in st.sku_breakdown[:7]:
        draw.rectangle([mx, ry, mx + tbl_w, ry + row_h], fill=BG_PAGE, outline=BORDER, width=1)
        theme.fill_textured_rect(img, draw, (cxs[0] + int(6 * s), ry + int(4 * s), cxs[1] - int(6 * s), ry + row_h - int(4 * s)), s_idx)
        for ci, val in enumerate([f"#{s_idx:02d}", sku_name[:26], str(cnt), orient, fmt_weight(swt, unit)], start=1):
            draw.text((cxs[ci] + int(6 * s), ry + int(5 * s)), val, fill=INK, font=theme.font(10))
        ry += row_h

    nx = mx + tbl_w + gap
    draw.rectangle([nx, by, w - mx, by + bot_h], fill=(255, 251, 235), outline=WARN_AMBER, width=1)
    draw.rectangle([nx, by, w - mx, by + int(28 * s)], fill=WARN_AMBER)
    draw.text((nx + int(10 * s), by + int(6 * s)), tr("notes_title", loc), fill=BG_PAGE, font=theme.font(11))
    ny = by + int(38 * s)
    for note in st.notes[:5]:
        draw.text((nx + int(12 * s), ny), f"• {note[:38]}", fill=INK, font=theme.font(11))
        if len(note) > 38:
            ny += int(18 * s)
            draw.text((nx + int(22 * s), ny), note[38:76], fill=INK, font=theme.font(11))
        ny += int(26 * s)
    _draw_footer(draw, w, h, theme, loc, page_no, total_pages)
    return img


def render_appendix_page(model: ReportModel, theme: PdfTheme, w: int, h: int, page_no: int, total_pages: int) -> Image.Image:
    """可选末页：重心/轴荷分布 + 安全告警 + 托盘明细。"""
    img = Image.new("RGB", (w, h), BG_PAGE)
    draw = ImageDraw.Draw(img)
    s, loc, unit, m = theme.scale, model.locale, model.options.unit_system, model.metrics
    y = _draw_header(draw, w, theme, tr("app_title", loc), f"{model.container.code} · {model.generated_at}")

    mx, gap = int(28 * s), int(16 * s)
    lw, body_h = int((w - 2 * mx - gap) * 0.44), h - y - int(44 * s)
    rx, ax_h = mx + lw + gap, int(210 * s)

    draw.rectangle([mx, y, mx + lw, y + ax_h], fill=BG_PANEL, outline=BORDER, width=1)
    draw.text((mx + int(12 * s), y + int(10 * s)), tr("axle_title", loc), fill=NAVY, font=theme.font(13))
    bar_x, bar_w, bar_h, bar_y = mx + int(20 * s), lw - int(40 * s), int(34 * s), y + int(56 * s)
    fw = int(bar_w * (m.axle_front_pct / 100.0))
    draw.rectangle([bar_x, bar_y, bar_x + fw, bar_y + bar_h], fill=NAVY)
    draw.rectangle([bar_x + fw, bar_y, bar_x + bar_w, bar_y + bar_h], fill=DOOR_ORANGE)
    draw.text((bar_x, bar_y + bar_h + int(10 * s)), f"{tr('axle_front', loc)}: {m.axle_front_pct:.1f}%", fill=NAVY, font=theme.font(11))
    draw.text((bar_x + bar_w - int(150 * s), bar_y + bar_h + int(10 * s)), f"{tr('axle_rear', loc)}: {m.axle_rear_pct:.1f}%", fill=DOOR_ORANGE, font=theme.font(11))
    cog = m.cog_mm
    draw.text((bar_x, bar_y + bar_h + int(42 * s)), f"CoG: ({fmt_len_m(cog[0], unit)}, {fmt_len_m(cog[1], unit)}, {fmt_len_m(cog[2], unit)})", fill=INK, font=theme.font(11))
    draw.text((bar_x, bar_y + bar_h + int(68 * s)), f"Offset: X {m.cog_offset_x_pct:+.1f}%  /  Y {m.cog_offset_y_pct:+.1f}%", fill=INK_MUTED, font=theme.font(11))

    ay = y + ax_h + gap
    draw.rectangle([mx, ay, mx + lw, y + body_h], fill=BG_PANEL, outline=BORDER, width=1)
    draw.text((mx + int(12 * s), ay + int(10 * s)), tr("alerts_title", loc), fill=DANGER_RED if m.alerts else SAFE_GREEN, font=theme.font(13))
    cy = ay + int(42 * s)
    for al in (m.alerts or [tr("no_alerts", loc)])[:12]:
        draw.text((mx + int(14 * s), cy), f"• {al[:52]}", fill=DANGER_RED if m.alerts else SAFE_GREEN, font=theme.font(11))
        cy += int(26 * s)

    draw.rectangle([rx, y, w - mx, y + body_h], fill=BG_PANEL, outline=BORDER, width=1)
    draw.text((rx + int(12 * s), y + int(10 * s)), f"{tr('pallets_title', loc)} ({len(model.pallets)})", fill=NAVY, font=theme.font(13))
    py = y + int(42 * s)
    if not model.pallets:
        draw.text((rx + int(16 * s), py), tr("no_pallets", loc), fill=INK_MUTED, font=theme.font(12))
    else:
        rw = (w - mx) - rx - int(24 * s)
        pxs = [rx + int(12 * s), rx + int(12 * s + rw * 0.18), rx + int(12 * s + rw * 0.30), rx + int(12 * s + rw * 0.46), rx + int(12 * s + rw * 0.70)]
        draw.rectangle([pxs[0], py, w - mx - int(12 * s), py + int(26 * s)], fill=NAVY)
        for ci, lbl in enumerate([tr("col_pallet", loc), tr("col_qty", loc), tr("col_twt", loc), tr("col_pos", loc), tr("col_skus", loc)]):
            draw.text((pxs[ci] + int(5 * s), py + int(6 * s)), lbl, fill=BG_PAGE, font=theme.font(10))
        py += int(26 * s)
        for idx, pl in enumerate(model.pallets[:24]):
            draw.rectangle([pxs[0], py, w - mx - int(12 * s), py + int(26 * s)], fill=BG_PAGE if idx % 2 == 0 else BG_PANEL, outline=BORDER, width=1)
            for ci, v in enumerate([pl.pallet_id[:14], str(pl.box_count), fmt_weight(pl.total_weight_kg, unit), f"({fmt_len_m(pl.x_mm, unit)}, {fmt_len_m(pl.y_mm, unit)})", ",".join(pl.skus)[:24]]):
                draw.text((pxs[ci] + int(5 * s), py + int(6 * s)), v, fill=INK, font=theme.font(10))
            py += int(26 * s)
    _draw_footer(draw, w, h, theme, loc, page_no, total_pages)
    return img
