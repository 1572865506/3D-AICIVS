"""3D 等距轴测分步图与正交工程三视图渲染引擎。

用途：基于 Pillow 绘制标准 30° 等距轴测 3D 分步装柜图（画家算法）与
俯视/侧视/门区后视工程图，并输出可供 Excel Sheet 1 嵌入的三视图 PNG。
输入：PIL.Image、矩形区域、ReportModel、步骤索引与 PdfTheme
输出：就地绘制到图像，或返回 PNG 字节流 (bytes)
调用方：pdf_pages.py、Phase 2 Excel 导出器及单元测试。
"""
from __future__ import annotations

import io
import math
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw

from .i18n import fmt_axis_tick, tr
from .pdf_theme import (
    BG_PAGE,
    BG_PANEL,
    BORDER,
    BORDER_DARK,
    DANGER_RED,
    DOOR_ORANGE,
    GHOST_EDGE,
    GHOST_LEFT,
    GHOST_RIGHT,
    GHOST_TOP,
    INK,
    INK_MUTED,
    NAVY,
    PdfTheme,
)
from .report_model import PlacedBox, ReportModel

Rect = Tuple[int, int, int, int]
_COS30 = 0.8660254037844386
_SIN30 = 0.5


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    *,
    fill: Tuple[int, int, int],
    width: int = 2,
    dash: int = 8,
) -> None:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return
    steps = max(1, int(dist // (dash * 2)))
    for i in range(steps + 1):
        t0 = (i * 2 * dash) / dist
        t1 = min(1.0, ((i * 2 + 1) * dash) / dist)
        if t0 >= 1.0:
            break
        draw.line(
            [(p0[0] + dx * t0, p0[1] + dy * t0), (p0[0] + dx * t1, p0[1] + dy * t1)],
            fill=fill,
            width=width,
        )


def _draw_cog_target(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: int = 6) -> None:
    """绘制工程重心十字靶标。"""
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BG_PAGE, outline=DANGER_RED, width=2)
    draw.line([(cx - r - 4, cy), (cx + r + 4, cy)], fill=DANGER_RED, width=2)
    draw.line([(cx, cy - r - 4), (cx, cy + r + 4)], fill=DANGER_RED, width=2)


def draw_isometric_step(
    img: Image.Image,
    box_rect: Rect,
    model: ReportModel,
    step_index: int,
    theme: PdfTheme,
) -> None:
    """绘制标准 30° 等距轴测 3D 分步装柜图（严格画家算法）。

    历史步骤箱体以不透明浅灰三面着色；当前步骤箱体以 SKU 专属色三面明暗着色。
    """
    draw = ImageDraw.Draw(img)
    rx0, ry0, rx1, ry1 = box_rect
    draw.rectangle([rx0, ry0, rx1, ry1], fill=BG_PANEL, outline=BORDER, width=1)

    s = theme.scale
    pad_t = int(28 * s)
    pad_b = int(26 * s)
    pad_x = int(20 * s)
    draw.text((rx0 + int(10 * s), ry0 + int(6 * s)), tr("view_iso", model.locale), fill=NAVY, font=theme.font(13))

    c = model.container
    cl, cw, ch = c.length_mm, c.width_mm, c.height_mm

    def raw_proj(x: float, y: float, z: float) -> Tuple[float, float]:
        return (x - y) * _COS30, (x + y) * _SIN30 - z

    corners = [
        raw_proj(x, y, z)
        for x in (0.0, cl)
        for y in (0.0, cw)
        for z in (0.0, ch)
    ]
    u_min = min(p[0] for p in corners)
    u_max = max(p[0] for p in corners)
    v_min = min(p[1] for p in corners)
    v_max = max(p[1] for p in corners)

    avail_w = max(20.0, (rx1 - rx0) - 2 * pad_x)
    avail_h = max(20.0, (ry1 - ry0) - pad_t - pad_b)
    scale = min(avail_w / max(u_max - u_min, 1.0), avail_h / max(v_max - v_min, 1.0)) * 0.94
    off_x = rx0 + pad_x + (avail_w - (u_max - u_min) * scale) * 0.5 - u_min * scale
    off_y = ry0 + pad_t + (avail_h - (v_max - v_min) * scale) * 0.5 - v_min * scale

    def proj(x: float, y: float, z: float) -> Tuple[float, float]:
        u, v = raw_proj(x, y, z)
        return off_x + u * scale, off_y + v * scale

    # 1. 集装箱底面与后部线框
    p000, pL00 = proj(0, 0, 0), proj(cl, 0, 0)
    p0W0, pLW0 = proj(0, cw, 0), proj(cl, cw, 0)
    p00H, pL0H = proj(0, 0, ch), proj(cl, 0, ch)
    p0WH, pLWH = proj(0, cw, ch), proj(cl, cw, ch)

    draw.polygon([p000, pL00, pLW0, p0W0], fill=(241, 245, 249))
    w_base = max(2, int(2 * s))
    draw.line([p000, pL00], fill=BORDER_DARK, width=w_base)
    draw.line([p000, p0W0], fill=BORDER_DARK, width=w_base)
    draw.line([p000, p00H], fill=BORDER, width=1)
    draw.line([p00H, pL0H], fill=BORDER, width=1)
    draw.line([p00H, p0WH], fill=BORDER, width=1)

    # 门区警戒线（底面投影）
    dz_x = max(0.0, cl - c.door_zone_mm)
    _draw_dashed_line(draw, proj(dz_x, 0, 0), proj(dz_x, cw, 0), fill=DOOR_ORANGE, width=max(1, int(1.5 * s)))

    # 2. 画家算法排序并绘制箱体
    visible: List[PlacedBox] = [
        b for b in model.boxes if (step_index < 0 or b.step_index <= step_index)
    ]
    visible.sort(key=lambda b: (b.x_mm + b.y_mm + b.z_mm, b.z_mm, b.x_mm, b.y_mm))

    f_code = theme.font(9)
    for b in visible:
        x0, y0, z0 = b.x_mm, b.y_mm, b.z_mm
        x1, y1, z1 = x0 + b.l_mm, y0 + b.w_mm, z0 + b.h_mm
        is_hist = step_index >= 0 and b.step_index < step_index
        if is_hist:
            c_top, c_front, c_side, c_edge = GHOST_TOP, GHOST_RIGHT, GHOST_LEFT, GHOST_EDGE
        else:
            c_top, c_front, c_side = theme.sku_iso_faces(b.sku_index)
            c_edge = INK

        q001, q101 = proj(x0, y0, z1), proj(x1, y0, z1)
        q111, q011 = proj(x1, y1, z1), proj(x0, y1, z1)
        q100, q110, q010 = proj(x1, y0, z0), proj(x1, y1, z0), proj(x0, y1, z0)

        # 右前面 (x=x1, 朝向箱门)、左前面 (y=y1, 侧面)、顶面 (z=z1)
        draw.polygon([q100, q110, q111, q101], fill=c_front, outline=c_edge)
        draw.polygon([q010, q110, q111, q011], fill=c_side, outline=c_edge)
        draw.polygon([q001, q101, q111, q011], fill=c_top, outline=c_edge)

        # 当前步骤大箱体标 #编号
        if not is_hist and abs(q111[0] - q001[0]) >= 22 * s and abs(q111[1] - q001[1]) >= 10 * s:
            cx = (q001[0] + q111[0]) * 0.5
            cy = (q001[1] + q111[1]) * 0.5
            draw.text((cx - 8 * s, cy - 5 * s), f"#{b.sku_index:02d}", fill=INK, font=f_code)

    # 3. 前部透明线框与橙色门框
    draw.line([p0W0, pLW0], fill=NAVY, width=w_base)
    draw.line([p0W0, p0WH], fill=NAVY, width=1)
    draw.line([p0WH, pLWH], fill=NAVY, width=1)
    # 橙色箱门框
    w_door = max(2, int(2.2 * s))
    for a, b_pt in ((pL00, pLW0), (pLW0, pLWH), (pLWH, pL0H), (pL0H, pL00)):
        draw.line([a, b_pt], fill=DOOR_ORANGE, width=w_door)

    # 4. 柜头 Front 与橙色箱门 Door 方向标注
    f_lbl = theme.font(11)
    pf = proj(0, cw * 0.5, ch)
    draw.text((max(rx0 + 8, pf[0] - 32 * s), max(ry0 + pad_t, pf[1] - 16 * s)), tr("front_label", model.locale), fill=NAVY, font=f_lbl)
    pd = proj(cl, cw * 0.5, 0)
    draw.text((min(rx1 - 80 * s, pd[0] + 6 * s), min(ry1 - 18 * s, pd[1] + 2 * s)), tr("door_label", model.locale), fill=DOOR_ORANGE, font=f_lbl)


def draw_orthographic_view(
    img: Image.Image,
    box_rect: Rect,
    model: ReportModel,
    view: str,
    theme: PdfTheme,
    highlight_step: Optional[int] = None,
) -> None:
    """绘制俯视(top)、侧视(side)、门区后视(rear)正交工程图。"""
    draw = ImageDraw.Draw(img)
    rx0, ry0, rx1, ry1 = box_rect
    draw.rectangle([rx0, ry0, rx1, ry1], fill=BG_PANEL, outline=BORDER, width=1)

    s = theme.scale
    c = model.container
    unit = model.options.unit_system
    title_key = {"top": "view_top", "side": "view_side", "rear": "view_rear"}.get(view, "view_top")
    draw.text((rx0 + int(8 * s), ry0 + int(5 * s)), tr(title_key, model.locale), fill=NAVY, font=theme.font(11))

    pad_l, pad_r, pad_t, pad_b = int(34 * s), int(12 * s), int(24 * s), int(22 * s)
    avail_w = max(20.0, (rx1 - rx0) - pad_l - pad_r)
    avail_h = max(20.0, (ry1 - ry0) - pad_t - pad_b)

    if view == "top":
        dom_x, dom_y, flip_y = c.length_mm, c.width_mm, False
    elif view == "side":
        dom_x, dom_y, flip_y = c.length_mm, c.height_mm, True
    else:
        dom_x, dom_y, flip_y = c.width_mm, c.height_mm, True

    sc = min(avail_w / max(dom_x, 1.0), avail_h / max(dom_y, 1.0))
    pw, ph = dom_x * sc, dom_y * sc
    ox = rx0 + pad_l + (avail_w - pw) * 0.5
    oy = ry0 + pad_t + (avail_h - ph) * 0.5

    def to_px(vx: float, vy: float) -> Tuple[float, float]:
        px = ox + vx * sc
        py = (oy + ph - vy * sc) if flip_y else (oy + vy * sc)
        return px, py

    # 容器外框
    frame_c = DOOR_ORANGE if view == "rear" else NAVY
    draw.rectangle([ox, oy, ox + pw, oy + ph], fill=BG_PAGE, outline=frame_c, width=max(2, int(1.8 * s)))

    # 筛选与排序箱体
    boxes = [b for b in model.boxes if (highlight_step is None or b.step_index <= highlight_step)]
    if view == "top":
        boxes.sort(key=lambda b: (b.z_mm, b.x_mm, b.y_mm))
    elif view == "side":
        boxes.sort(key=lambda b: (b.y_mm, b.z_mm, b.x_mm))
    else:
        boxes.sort(key=lambda b: (b.x_mm, b.z_mm, b.y_mm))

    f_code = theme.font(8)
    for b in boxes:
        if view == "top":
            ax0, ay0, ax1, ay1 = b.x_mm, b.y_mm, b.x_mm + b.l_mm, b.y_mm + b.w_mm
        elif view == "side":
            ax0, ay0, ax1, ay1 = b.x_mm, b.z_mm, b.x_mm + b.l_mm, b.z_mm + b.h_mm
        else:
            ax0, ay0, ax1, ay1 = b.y_mm, b.z_mm, b.y_mm + b.w_mm, b.z_mm + b.h_mm

        p0, p1 = to_px(ax0, ay0), to_px(ax1, ay1)
        ix0, ix1 = int(round(min(p0[0], p1[0]))), int(round(max(p0[0], p1[0])))
        iy0, iy1 = int(round(min(p0[1], p1[1]))), int(round(max(p0[1], p1[1])))
        if ix1 <= ix0:
            ix1 = ix0 + 1
        if iy1 <= iy0:
            iy1 = iy0 + 1

        is_hist = highlight_step is not None and b.step_index < highlight_step
        if is_hist:
            draw.rectangle([ix0, iy0, ix1, iy1], fill=GHOST_TOP, outline=GHOST_EDGE, width=1)
        else:
            theme.fill_textured_rect(img, draw, (ix0, iy0, ix1, iy1), b.sku_index, outline=INK)
            if (ix1 - ix0) >= 22 * s and (iy1 - iy0) >= 12 * s:
                draw.text((ix0 + 2, iy0 + 1), f"#{b.sku_index:02d}", fill=BG_PAGE, font=f_code)

    # 门区橙色警戒线（仅 top / side）
    if view in ("top", "side") and c.door_zone_mm > 0:
        dz_px, _ = to_px(max(0.0, c.length_mm - c.door_zone_mm), 0.0)
        _draw_dashed_line(draw, (dz_px, oy), (dz_px, oy + ph), fill=DOOR_ORANGE, width=max(1, int(1.6 * s)))

    # 重心十字靶标
    cog = model.metrics.cog_mm
    if view == "top":
        gx, gy = to_px(cog[0], cog[1])
    elif view == "side":
        gx, gy = to_px(cog[0], cog[2])
    else:
        gx, gy = to_px(cog[1], cog[2])
    _draw_cog_target(draw, gx, gy, r=max(4, int(5 * s)))

    # 标尺刻度
    f_tick = theme.font(8)
    for k in range(5):
        frac = k / 4.0
        tx = ox + pw * frac
        draw.line([(tx, oy + ph), (tx, oy + ph + 3)], fill=INK_MUTED, width=1)
        draw.text((tx - 10 * s, oy + ph + 4), fmt_axis_tick(dom_x * frac, unit), fill=INK_MUTED, font=f_tick)
    for k in (0, 2, 4):
        frac = k / 4.0
        ty = (oy + ph - ph * frac) if flip_y else (oy + ph * frac)
        draw.line([(ox - 3, ty), (ox, ty)], fill=INK_MUTED, width=1)
        draw.text((rx0 + 4, ty - 5 * s), fmt_axis_tick(dom_y * frac, unit), fill=INK_MUTED, font=f_tick)


def render_overview_triptych_png(
    model: ReportModel,
    width: int = 1200,
    height: int = 420,
) -> bytes:
    """渲染三视图（俯视+侧视+门区后视）合图 PNG 字节流，供 Excel Sheet 1 直接嵌入。"""
    img = Image.new("RGB", (width, height), BG_PAGE)
    theme = PdfTheme(locale=model.locale, dpi=150)
    pad = 12
    gap = 10
    rear_w = int((width - 2 * pad - gap) * 0.28)
    left_w = width - 2 * pad - gap - rear_w
    top_h = (height - 2 * pad - gap) // 2
    side_h = height - 2 * pad - gap - top_h

    draw_orthographic_view(img, (pad, pad, pad + left_w, pad + top_h), model, "top", theme)
    draw_orthographic_view(img, (pad, pad + top_h + gap, pad + left_w, height - pad), model, "side", theme)
    draw_orthographic_view(img, (pad + left_w + gap, pad, width - pad, height - pad), model, "rear", theme)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()
