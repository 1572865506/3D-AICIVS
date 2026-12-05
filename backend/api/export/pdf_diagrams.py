"""全矢量 3D 等距轴测图与正交工程三视图渲染引擎（PyMuPDF Native Vector）。

用途：在 PyMuPDF Page 上直接以高速原生 PDF 矢量路径流批量绘制 30° 等距轴测分步图与
正交工程三视图（俯视/侧视/门区后视），并提供同源光栅化 PNG 接口供 Excel Sheet 1 复用。
调用方：pdf_pages.py、excel_builder.py、tests/。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import fitz

from .i18n import fmt_axis_tick, tr
from .pdf_theme import (
    BORDER_HDR,
    BORDER_SUBTLE,
    CANVAS_BG,
    CARD_BG,
    FAIL_FG,
    GHOST_EDGE,
    GHOST_LEFT,
    GHOST_RIGHT,
    GHOST_TOP,
    INK_HEADING,
    INK_LINE,
    INK_MUTED,
    RGBf,
    SKU_PALETTE,
    WARN_ACCENT,
    VectorCanvas,
    draw_rounded_box,
    draw_vector_hatch,
    shade_rgb,
    sku_color,
)
from .report_model import ReportModel

_COS30 = 0.8660254037844386
_SIN30 = 0.5

# 预计算 12 色三面受光 RGB 字符串，避免 2,000 箱循环中重复格式化
_SKU_FACES_STR: Tuple[Tuple[str, str, str], ...] = tuple(
    (
        f"{shade_rgb(c, 0.18)[0]:.3f} {shade_rgb(c, 0.18)[1]:.3f} {shade_rgb(c, 0.18)[2]:.3f}",
        f"{c[0]:.3f} {c[1]:.3f} {c[2]:.3f}",
        f"{shade_rgb(c, -0.18)[0]:.3f} {shade_rgb(c, -0.18)[1]:.3f} {shade_rgb(c, -0.18)[2]:.3f}",
    )
    for c in SKU_PALETTE
)
_SKU_TOP_STR: Tuple[str, ...] = tuple(
    f"{shade_rgb(c, 0.12)[0]:.3f} {shade_rgb(c, 0.12)[1]:.3f} {shade_rgb(c, 0.12)[2]:.3f}"
    for c in SKU_PALETTE
)
_GHOST_STR = (
    f"{GHOST_TOP[0]:.3f} {GHOST_TOP[1]:.3f} {GHOST_TOP[2]:.3f}",
    f"{GHOST_RIGHT[0]:.3f} {GHOST_RIGHT[1]:.3f} {GHOST_RIGHT[2]:.3f}",
    f"{GHOST_LEFT[0]:.3f} {GHOST_LEFT[1]:.3f} {GHOST_LEFT[2]:.3f}",
)
_INK_EDGE_STR = f"{INK_HEADING[0]:.3f} {INK_HEADING[1]:.3f} {INK_HEADING[2]:.3f}"
_GHOST_EDGE_STR = f"{GHOST_EDGE[0]:.3f} {GHOST_EDGE[1]:.3f} {GHOST_EDGE[2]:.3f}"


def _edge_width(box_count: int) -> float:
    if box_count <= 250: return 0.50
    if box_count <= 800: return 0.35
    return 0.22


def _iso_raw(x: float, y: float, z: float) -> Tuple[float, float]:
    return ((x - y) * _COS30, (x + y) * _SIN30 - z)


def _draw_label_tag(cv: VectorCanvas, cx: float, cy: float, code: str) -> None:
    r = fitz.Rect(cx - 8.0, cy - 4.5, cx + 8.0, cy + 4.5)
    sh = cv.page.new_shape()
    draw_rounded_box(sh, r, 2.0, fill=CARD_BG, stroke=BORDER_HDR, width=0.4)
    sh.commit()
    cv.text_in_rect(r, code, size=6.2, color=INK_HEADING, bold=True, align="center", pad_x=0.5)


def draw_vector_isometric_step(
    page: fitz.Page,
    rect: fitz.Rect,
    model: ReportModel,
    step_idx: int,
    *,
    show_labels: bool = True,
) -> None:
    """在指定矩形内以高速原生 PDF 矢量路径流绘制 3D 等距轴测分步装柜图。"""
    cv = VectorCanvas(page, init_bg=False)
    sh_bg = page.new_shape()
    draw_rounded_box(sh_bg, rect, 6.0, fill=CANVAS_BG, stroke=BORDER_SUBTLE, width=0.6)
    sh_bg.commit()
    cv.text(rect.x0 + 8.0, rect.y0 + 11.5, tr("view_iso", model.locale), size=8.0, color=INK_HEADING, bold=True)

    c = model.container
    L, W, H = c.length_mm, c.width_mm, c.height_mm
    corners = [_iso_raw(x, y, z) for x in (0.0, L) for y in (0.0, W) for z in (0.0, H)]
    min_u, max_u = min(p[0] for p in corners), max(p[0] for p in corners)
    min_v, max_v = min(p[1] for p in corners), max(p[1] for p in corners)
    span_u, span_v = max(max_u - min_u, 1.0), max(max_v - min_v, 1.0)

    inner = fitz.Rect(rect.x0 + 16.0, rect.y0 + 18.0, rect.x1 - 16.0, rect.y1 - 16.0)
    scale = min(inner.width / span_u, inner.height / span_v)
    ox = inner.x0 + (inner.width - span_u * scale) * 0.5 - min_u * scale
    oy = inner.y0 + (inner.height - span_v * scale) * 0.5 - min_v * scale
    ph = page.rect.height

    def proj(x: float, y: float, z: float) -> Tuple[float, float]:
        u, v = _iso_raw(x, y, z)
        return (ox + u * scale, oy + v * scale)

    # 先绘底板、标尺文字与方向标注，再一次提交大箱体路径流
    fp, dp = proj(0, 0, H), proj(L, W, 0)
    cv.text(max(rect.x0 + 8.0, fp[0] - 24.0), max(rect.y0 + 24.0, fp[1] - 3.0),
            tr("front_label", model.locale), size=7.2, color=INK_MUTED, bold=True)
    cv.text(min(rect.x1 - 8.0, dp[0] + 6.0), min(rect.y1 - 5.0, dp[1] + 9.0),
            tr("door_label", model.locale), size=7.2, color=WARN_ACCENT, bold=True, align="right")

    # 1. 集装箱底板与后方虚线
    sh = page.new_shape()
    sh.draw_polyline([proj(0, 0, 0), proj(L, 0, 0), proj(L, W, 0), proj(0, W, 0), proj(0, 0, 0)])
    sh.finish(color=BORDER_HDR, fill=(0.918, 0.937, 0.961), width=0.6)
    for p0, p1 in ((proj(0, 0, 0), proj(0, 0, H)), (proj(0, 0, H), proj(L, 0, H)), (proj(0, 0, H), proj(0, W, H))):
        sh.draw_line(p0, p1)
    sh.finish(color=INK_LINE, width=0.55, dashes="[3 2]")

    # 2. 高速原生 PDF 矢量路径流批量写入全部可见箱体（画家算法排序）
    visible = [b for b in model.boxes if b.step_index <= step_idx]
    visible.sort(key=lambda b: (b.x_mm + b.y_mm + b.z_mm * 1.02, b.z_mm, b.x_mm, b.y_mm))
    ew = _edge_width(len(visible))
    ghost_ew = min(0.25, ew)
    active_count = sum(1 for b in visible if b.step_index == step_idx)
    label_candidates: List[Tuple[float, float, str]] = []

    sx_c, sy_c = _COS30 * scale, _SIN30 * scale
    cmds: List[str] = ["\nq 1 j"]
    last_RG = ""
    last_w = -1.0
    for b in visible:
        is_curr = b.step_index == step_idx
        if is_curr:
            ct, cr, cl = _SKU_FACES_STR[(max(1, b.sku_index) - 1) % 12]
            ce, lw = _INK_EDGE_STR, ew
        else:
            ct, cr, cl = _GHOST_STR
            ce, lw = _GHOST_EDGE_STR, ghost_ew
        if ce != last_RG:
            cmds.append(f"{ce} RG")
            last_RG = ce
        if lw != last_w:
            cmds.append(f"{lw:.2f} w")
            last_w = lw

        x0, y0, z0 = b.x_mm, b.y_mm, b.z_mm
        x1, y1, z1 = x0 + b.l_mm, y0 + b.w_mm, z0 + b.h_mm
        # 直接内联投影到 PDF 坐标 (y_pdf = ph - y_fitz)
        p001x, p001y = ox + (x0 - y0) * sx_c, ph - (oy + (x0 + y0) * sy_c - z1 * scale)
        p101x, p101y = ox + (x1 - y0) * sx_c, ph - (oy + (x1 + y0) * sy_c - z1 * scale)
        p111x, p111y = ox + (x1 - y1) * sx_c, ph - (oy + (x1 + y1) * sy_c - z1 * scale)
        p011x, p011y = ox + (x0 - y1) * sx_c, ph - (oy + (x0 + y1) * sy_c - z1 * scale)
        dz_pt = b.h_mm * scale
        p100y, p110y, p010y = p101y - dz_pt, p111y - dz_pt, p011y - dz_pt

        cmds.append(
            f"{cl} rg {p011x:.1f} {p010y:.1f} m {p111x:.1f} {p110y:.1f} l {p111x:.1f} {p111y:.1f} l {p011x:.1f} {p011y:.1f} l h B\n"
            f"{cr} rg {p101x:.1f} {p100y:.1f} m {p111x:.1f} {p110y:.1f} l {p111x:.1f} {p111y:.1f} l {p101x:.1f} {p101y:.1f} l h B\n"
            f"{ct} rg {p001x:.1f} {p001y:.1f} m {p101x:.1f} {p101y:.1f} l {p111x:.1f} {p111y:.1f} l {p011x:.1f} {p011y:.1f} l h B"
        )
        if is_curr and show_labels and active_count <= 160:
            if abs(p101x - p011x) >= 22.0 and abs(p001y - p111y) >= 11.0:
                label_candidates.append(((p001x + p111x) * 0.5, ph - (p001y + p111y) * 0.5, f"#{b.sku_index:02d}"))

    cmds.append("Q\n")
    sh.totalcont += "\n".join(cmds)

    # 3. 集装箱前景线框与橙色箱门框
    for p0, p1 in (
        (proj(0, W, 0), proj(0, W, H)), (proj(0, W, H), proj(L, W, H)),
        (proj(L, 0, H), proj(L, W, H)), (proj(0, W, 0), proj(L, W, 0)),
    ):
        sh.draw_line(p0, p1)
    sh.finish(color=INK_MUTED, width=0.65)
    sh.draw_polyline([proj(L, 0, 0), proj(L, W, 0), proj(L, W, H), proj(L, 0, H), proj(L, 0, 0)])
    sh.finish(color=WARN_ACCENT, fill=None, width=1.15)
    sh.commit()

    # 4. 矢量铭牌
    for lx, ly, code in label_candidates[:60]:
        _draw_label_tag(cv, lx, ly, code)


def draw_vector_orthographic_view(
    page: fitz.Page,
    rect: fitz.Rect,
    model: ReportModel,
    view: str = "top",
    *,
    highlight_step: Optional[int] = None,
    show_cog: bool = True,
    show_labels: bool = True,
) -> None:
    """在指定矩形内以高速原生 PDF 矢量路径流绘制正交工程视图 (top / side / rear)。"""
    cv = VectorCanvas(page, init_bg=False)
    sh_bg = page.new_shape()
    draw_rounded_box(sh_bg, rect, 6.0, fill=CANVAS_BG, stroke=BORDER_SUBTLE, width=0.6)
    sh_bg.commit()

    title_key = {"top": "view_top", "side": "view_side", "rear": "view_rear"}.get(view, "view_top")
    cv.text(rect.x0 + 7.0, rect.y0 + 10.5, tr(title_key, model.locale), size=7.5, color=INK_HEADING, bold=True)

    c = model.container
    dom_u, dom_v = (c.length_mm, c.width_mm) if view == "top" else ((c.length_mm, c.height_mm) if view == "side" else (c.width_mm, c.height_mm))
    pad_l, pad_r, pad_t, pad_b = 10.0, 10.0, 14.5, 13.0
    aw, ah = max(10.0, rect.width - pad_l - pad_r), max(10.0, rect.height - pad_t - pad_b)
    scale = min(aw / max(dom_u, 1.0), ah / max(dom_v, 1.0))
    draw_w, draw_h = dom_u * scale, dom_v * scale
    ox, oy = rect.x0 + pad_l + (aw - draw_w) * 0.5, rect.y0 + pad_t + (ah - draw_h) * 0.5
    box_area = fitz.Rect(ox, oy, ox + draw_w, oy + draw_h)
    ph = page.rect.height

    unit, n_ticks = model.options.unit_system, 4 if view in ("top", "side") else 2
    for ti in range(n_ticks + 1):
        frac = ti / n_ticks
        al = "left" if ti == 0 else ("right" if ti == n_ticks else "center")
        cv.text(ox + draw_w * frac, rect.y1 - 3.0, fmt_axis_tick(dom_u * frac, unit), size=6.4, color=INK_MUTED, align=al)

    sh = page.new_shape()
    sh.draw_rect(box_area)
    sh.finish(color=BORDER_HDR, fill=CARD_BG, width=0.75)

    boxes = [b for b in model.boxes if b.step_index <= highlight_step] if highlight_step is not None else list(model.boxes)
    boxes.sort(key=(lambda b: b.z_mm) if view == "top" else ((lambda b: -b.y_mm) if view == "side" else (lambda b: b.x_mm)))
    ew = _edge_width(len(boxes))
    ghost_ew = min(0.25, ew)
    allow_hatch, allow_lbl = len(boxes) <= 600, show_labels and len(boxes) <= 180
    labels: List[Tuple[float, float, str]] = []
    hatch_list: List[Tuple[fitz.Rect, int]] = []

    cmds: List[str] = ["\nq"]
    last_rg, last_RG, last_w = "", "", -1.0
    for b in boxes:
        if view == "top":
            rx0, ry0, rw, rh = ox + b.x_mm * scale, oy + b.y_mm * scale, b.l_mm * scale, b.w_mm * scale
        elif view == "side":
            rx0, rw, rh = ox + b.x_mm * scale, b.l_mm * scale, b.h_mm * scale
            ry0 = oy + draw_h - (b.z_mm + b.h_mm) * scale
        else:
            rx0, rw, rh = ox + b.y_mm * scale, b.w_mm * scale, b.h_mm * scale
            ry0 = oy + draw_h - (b.z_mm + b.h_mm) * scale

        is_hl = (highlight_step is None) or (b.step_index == highlight_step)
        if is_hl:
            si = (max(1, b.sku_index) - 1) % 12
            rg_s = _SKU_TOP_STR[si] if view == "top" else _SKU_FACES_STR[si][1]
            RG_s, lw = _INK_EDGE_STR, ew
        else:
            rg_s, RG_s, lw = _GHOST_STR[1], _GHOST_EDGE_STR, ghost_ew
        if rg_s != last_rg: cmds.append(f"{rg_s} rg"); last_rg = rg_s
        if RG_s != last_RG: cmds.append(f"{RG_s} RG"); last_RG = RG_s
        if lw != last_w: cmds.append(f"{lw:.2f} w"); last_w = lw
        cmds.append(f"{rx0:.1f} {ph - ry0 - rh:.1f} {rw:.1f} {rh:.1f} re B")

        if is_hl and allow_hatch and rw >= 14.0 and rh >= 10.0:
            hatch_list.append((fitz.Rect(rx0, ry0, rx0 + rw, ry0 + rh), b.sku_index))
        if is_hl and allow_lbl and rw >= 20.0 and rh >= 11.0:
            labels.append((rx0 + rw * 0.5, ry0 + rh * 0.5, f"#{b.sku_index:02d}"))

    cmds.append("Q\n")
    sh.totalcont += "\n".join(cmds)

    for hr, s_idx in hatch_list:
        draw_vector_hatch(sh, hr, s_idx)

    if view in ("top", "side") and c.door_zone_mm > 0:
        dz_x = ox + max(0.0, c.length_mm - c.door_zone_mm) * scale
        sh.draw_line((dz_x, oy), (dz_x, oy + draw_h))
        sh.finish(color=WARN_ACCENT, width=0.9, dashes="[3 2]")

    if show_cog and model.boxes:
        cx, cy, cz = model.metrics.cog_mm
        gx, gy = (ox + cx * scale, oy + cy * scale) if view == "top" else (
            (ox + cx * scale, oy + draw_h - cz * scale) if view == "side" else (ox + cy * scale, oy + draw_h - cz * scale)
        )
        sh.draw_circle((gx, gy), 4.2)
        sh.finish(color=FAIL_FG, fill=CARD_BG, width=1.1)
        sh.draw_line((gx - 6.5, gy), (gx + 6.5, gy))
        sh.draw_line((gx, gy - 6.5), (gx, gy + 6.5))
        sh.finish(color=FAIL_FG, width=0.9)

    sh.draw_rect(box_area)
    sh.finish(color=INK_HEADING, fill=None, width=0.8)
    sh.commit()

    for lx, ly, code in labels[:45]:
        _draw_label_tag(cv, lx, ly, code)


def render_overview_triptych_png(model: ReportModel, width: int = 1080, height: int = 340) -> bytes:
    """使用 PyMuPDF 临时页面同源矢量渲染三视图并光栅化为高清 PNG，供 Excel Sheet 1 嵌入。"""
    pw, ph = max(320.0, width * 0.5), max(120.0, height * 0.5)
    doc = fitz.open()
    try:
        page = doc.new_page(width=pw, height=ph)
        VectorCanvas(page, init_bg=True)
        pad, gap = 6.0, 6.0
        left_w, half_h = (pw - 2.0 * pad - gap) * 0.68, (ph - 2.0 * pad - gap) * 0.5
        draw_vector_orthographic_view(page, fitz.Rect(pad, pad, pad + left_w, pad + half_h), model, "top")
        draw_vector_orthographic_view(page, fitz.Rect(pad, pad + half_h + gap, pad + left_w, ph - pad), model, "side")
        draw_vector_orthographic_view(page, fitz.Rect(pad + left_w + gap, pad, pw - pad, ph - pad), model, "rear")
        return page.get_pixmap(matrix=fitz.Matrix(width / pw, height / ph), alpha=False).tobytes("png")
    finally:
        doc.close()


draw_isometric_step = draw_vector_isometric_step
draw_orthographic_view = draw_vector_orthographic_view
