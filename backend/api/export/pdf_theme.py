"""全矢量 PDF 前端同源设计系统与 PyMuPDF VectorCanvas 原语栈。

用途：严格映射前端 designTokens.css / appBase.css 浅色卡片色彩令牌，
封装 PyMuPDF 内置 CJK 字体、无重影粗体 (render_mode=2)、矢量圆角卡片、
胶囊徽章、进度条与 12 色黑白打印兼容矢量几何纹样。
调用方：pdf_diagrams.py、pdf_manifest_pages.py、pdf_pages.py、pdf_builder.py。
"""
from __future__ import annotations

from typing import Optional, Tuple

import fitz

RGBf = Tuple[float, float, float]
PAGE_W, PAGE_H, MARGIN = 841.89, 595.28, 24.0
CONTENT_W = PAGE_W - 2.0 * MARGIN

# 前端同源浅色视觉令牌 (RGB float 0..1)
CANVAS_BG: RGBf = (0.973, 0.980, 0.988)       # #F8FAFC
CARD_BG: RGBf = (1.000, 1.000, 1.000)         # #FFFFFF
TBL_HDR_BG: RGBf = (0.945, 0.961, 0.976)      # #F1F5F9
BORDER_PRIMARY: RGBf = (0.816, 0.835, 0.867)  # #D0D5DD
BORDER_SUBTLE: RGBf = (0.886, 0.910, 0.941)   # #E2E8F0
BORDER_HDR: RGBf = (0.796, 0.835, 0.882)      # #CBD5E1
ACCENT: RGBf = (0.145, 0.388, 0.922)          # #2563EB
ACCENT_DEEP: RGBf = (0.114, 0.306, 0.847)     # #1D4ED8
ACCENT_SUBTLE: RGBf = (0.937, 0.965, 1.000)   # #EFF6FF
ACCENT_BD: RGBf = (0.749, 0.859, 0.996)       # #BFDBFE
TEAL: RGBf = (0.051, 0.580, 0.533)            # #0D9488
TEAL_SUBTLE: RGBf = (0.941, 0.992, 0.980)     # #F0FDFA
INK_HEADING: RGBf = (0.059, 0.090, 0.165)     # #0F172A
INK_BODY: RGBf = (0.114, 0.161, 0.224)        # #1D2939
INK_HEADER: RGBf = (0.200, 0.255, 0.333)      # #334155
INK_MUTED: RGBf = (0.400, 0.439, 0.522)       # #667085
INK_LINE: RGBf = (0.580, 0.639, 0.722)        # #94A3B8

OK_FG, OK_BG, OK_BD = (0.027, 0.580, 0.333), (0.925, 0.992, 0.961), (0.655, 0.953, 0.816)
WARN_FG, WARN_BG, WARN_BD = (0.706, 0.325, 0.035), (1.000, 0.984, 0.922), (0.992, 0.902, 0.541)
WARN_ACCENT: RGBf = (0.863, 0.408, 0.012)     # #DC6803
FAIL_FG, FAIL_BG, FAIL_BD = (0.851, 0.176, 0.125), (0.996, 0.949, 0.949), (0.996, 0.792, 0.792)
GHOST_TOP, GHOST_RIGHT, GHOST_LEFT, GHOST_EDGE = (0.945, 0.961, 0.976), (0.886, 0.910, 0.941), (0.796, 0.835, 0.882), (0.580, 0.639, 0.722)

SKU_PALETTE: Tuple[RGBf, ...] = (
    (0.145, 0.388, 0.922), (0.020, 0.588, 0.412), (0.851, 0.467, 0.024), (0.863, 0.149, 0.149),
    (0.486, 0.227, 0.929), (0.031, 0.569, 0.698), (0.859, 0.153, 0.467), (0.396, 0.639, 0.051),
    (0.918, 0.345, 0.047), (0.310, 0.275, 0.898), (0.051, 0.580, 0.533), (0.792, 0.541, 0.016),
)
CJK_FONT = fitz.Font("cjk")
FONT_NAME = "F_CJK"


def sku_color(sku_index: int) -> RGBf:
    return SKU_PALETTE[(max(1, sku_index) - 1) % len(SKU_PALETTE)]


def shade_rgb(rgb: RGBf, delta: float) -> RGBf:
    if delta >= 0: return tuple(min(1.0, c + (1.0 - c) * delta) for c in rgb)  # type: ignore[return-value]
    f = max(0.0, 1.0 + delta)
    return tuple(max(0.0, c * f) for c in rgb)  # type: ignore[return-value]


def status_palette(status: str) -> Tuple[RGBf, RGBf, RGBf]:
    code = str(status or "").upper()
    if code in ("PASS", "OK"): return OK_FG, OK_BG, OK_BD
    if code in ("CHECK", "WARN"): return WARN_FG, WARN_BG, WARN_BD
    return FAIL_FG, FAIL_BG, FAIL_BD


def draw_rounded_box(
    shape: fitz.Shape, rect: fitz.Rect, radius_pt: float,
    fill: Optional[RGBf] = None, stroke: Optional[RGBf] = None, width: float = 0.75,
) -> None:
    if rect.width <= 0.1 or rect.height <= 0.1: return
    r = min(max(0.0, radius_pt), rect.width * 0.5, rect.height * 0.5)
    shape.draw_rect(rect, radius=(r / rect.width, r / rect.height) if r > 0.0 else None)
    shape.finish(color=stroke, fill=fill, width=width if stroke else 0.0)


def draw_vector_hatch(shape: fitz.Shape, rect: fitz.Rect, sku_index: int, color: RGBf = (0.06, 0.09, 0.16)) -> None:
    """在矩形内绘制 12 种黑白打印兼容纯矢量几何纹样（0 位图）。"""
    pat = (max(1, sku_index) - 1) % 12
    if pat == 0 or rect.width < 6 or rect.height < 6: return
    x0, y0, x1, y1 = rect.x0 + 1.0, rect.y0 + 1.0, rect.x1 - 1.0, rect.y1 - 1.0
    w, h = x1 - x0, y1 - y0
    if w <= 2 or h <= 2: return
    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    if pat in (1, 3, 8):
        step, d = (3.5 if pat == 8 else 5.0), -h
        while d < w:
            sx, sy, ex, ey = max(x0, x0 + d), y0 + max(0.0, -d), min(x1, x0 + d + h), min(y1, y0 + (x1 - (x0 + d)))
            if ex > sx and ey > sy: shape.draw_line((sx, ey), (ex, sy))
            d += step
    if pat in (2, 3):
        d = -h
        while d < w:
            sx, sy, ex, ey = max(x0, x0 + d), y0 + max(0.0, -d), min(x1, x0 + d + h), min(y1, y0 + (x1 - (x0 + d)))
            if ex > sx and ey > sy: shape.draw_line((sx, sy), (ex, ey))
            d += 5.0
    if pat == 4:
        for f in (0.33, 0.67): shape.draw_line((x0, y0 + h * f), (x1, y0 + h * f))
    elif pat == 5:
        for f in (0.33, 0.67): shape.draw_line((x0 + w * f, y0), (x0 + w * f, y1))
    elif pat == 6: shape.draw_circle((cx, cy), min(w, h) * 0.22)
    elif pat == 7:
        shape.draw_line((x0 + 1, cy), (x1 - 1, cy)); shape.draw_line((cx, y0 + 1), (cx, y1 - 1))
    elif pat == 9:
        r = max(1.0, min(w, h) * 0.14)
        shape.draw_circle((x0 + w * 0.3, y0 + h * 0.3), r); shape.draw_circle((x0 + w * 0.7, y0 + h * 0.7), r)
    elif pat == 10:
        shape.draw_line((x0, cy), (x1, cy)); shape.draw_line((cx, y0), (cx, cy))
    elif pat == 11:
        shape.draw_rect(fitz.Rect(x0 + w * 0.2, y0 + h * 0.2, x1 - w * 0.2, y1 - h * 0.2))
    shape.finish(color=color, fill=None, width=0.42, stroke_opacity=0.45)


class VectorCanvas:
    """单页全矢量排版辅助器，封装 CJK 文本测宽、无重影粗体与卡片/徽章原语。"""

    def __init__(self, page: fitz.Page, *, init_bg: bool = True, register_font: Optional[bool] = None) -> None:
        self.page = page
        if init_bg if register_font is None else register_font:
            self.page.insert_font(fontname=FONT_NAME, fontbuffer=CJK_FONT.buffer)
        if init_bg:
            sh = self.page.new_shape()
            sh.draw_rect(page.rect)
            sh.finish(color=None, fill=CANVAS_BG, width=0.0)
            sh.commit()

    @staticmethod
    def text_width(text: str, size: float) -> float:
        return float(CJK_FONT.text_length(text or "", fontsize=size))

    def truncate(self, text: str, size: float, max_w: float) -> str:
        s = str(text or "")
        if not s or max_w <= 2.0 or self.text_width(s, size) <= max_w: return s
        ew = self.text_width("…", size)
        lo, hi = 0, len(s)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.text_width(s[:mid], size) + ew <= max_w: lo = mid
            else: hi = mid - 1
        return (s[:lo] + "…") if lo > 0 else "…"

    def text(
        self, x: float, y_base: float, text: str, size: float = 8.0,
        color: RGBf = INK_BODY, *, bold: bool = False, align: str = "left", max_w: Optional[float] = None,
    ) -> float:
        s = self.truncate(text, size, max_w) if max_w is not None else str(text or "")
        if not s: return 0.0
        w = self.text_width(s, size)
        tx = x - w if align == "right" else (x - w * 0.5 if align == "center" else x)
        if bold:
            self.page.insert_text((tx, y_base), s, fontname=FONT_NAME, fontsize=size,
                                  color=color, fill=color, render_mode=2, border_width=0.028)
        else:
            self.page.insert_text((tx, y_base), s, fontname=FONT_NAME, fontsize=size, color=color, render_mode=0)
        return w

    def text_in_rect(
        self, rect: fitz.Rect, text: str, size: float = 8.0, color: RGBf = INK_BODY,
        *, bold: bool = False, align: str = "left", pad_x: float = 4.0,
    ) -> float:
        avail, y_base = max(4.0, rect.width - 2.0 * pad_x), rect.y0 + (rect.height + size * 0.72) * 0.5
        if align == "right": return self.text(rect.x1 - pad_x, y_base, text, size, color, bold=bold, align="right", max_w=avail)
        if align == "center": return self.text((rect.x0 + rect.x1) * 0.5, y_base, text, size, color, bold=bold, align="center", max_w=avail)
        return self.text(rect.x0 + pad_x, y_base, text, size, color, bold=bold, align="left", max_w=avail)

    def card(self, rect: fitz.Rect, radius: float = 8.0, fill: RGBf = CARD_BG,
             stroke: RGBf = BORDER_PRIMARY, width: float = 0.75) -> None:
        sh = self.page.new_shape()
        draw_rounded_box(sh, rect, radius, fill=fill, stroke=stroke, width=width)
        sh.commit()

    def pill(self, rect: fitz.Rect, label: str, fg: RGBf, bg: RGBf, bd: RGBf, size: float = 7.5, *, bold: bool = True) -> None:
        sh = self.page.new_shape()
        draw_rounded_box(sh, rect, rect.height * 0.5, fill=bg, stroke=bd, width=0.65)
        sh.commit()
        self.text_in_rect(rect, label, size=size, color=fg, bold=bold, align="center", pad_x=3.0)

    def status_pill(self, rect: fitz.Rect, status: str, label: str, size: float = 7.5) -> None:
        fg, bg, bd = status_palette(status)
        self.pill(rect, label, fg, bg, bd, size=size, bold=True)

    def progress_bar(self, rect: fitz.Rect, pct: float, fill_color: RGBf = ACCENT) -> None:
        sh = self.page.new_shape()
        draw_rounded_box(sh, rect, rect.height * 0.5, fill=BORDER_SUBTLE)
        frac = max(0.0, min(1.0, pct / 100.0))
        if frac > 0.01:
            fw = max(rect.height, rect.width * frac)
            draw_rounded_box(sh, fitz.Rect(rect.x0, rect.y0, min(rect.x1, rect.x0 + fw), rect.y1), rect.height * 0.5, fill=fill_color)
        sh.commit()

    def section_heading(self, x: float, y: float, title: str, badge: str = "", right_x: float = PAGE_W - MARGIN) -> None:
        sh = self.page.new_shape()
        draw_rounded_box(sh, fitz.Rect(x, y + 1.5, x + 3.0, y + 12.5), 1.5, fill=ACCENT)
        sh.commit()
        self.text(x + 7.5, y + 11.0, title, size=10.0, color=INK_HEADING, bold=True)
        if badge:
            bw = min(160.0, self.text_width(badge, 7.2) + 12.0)
            self.pill(fitz.Rect(right_x - bw, y + 0.5, right_x, y + 13.5), badge, INK_HEADER, TBL_HDR_BG, BORDER_HDR, size=7.2)

    def draw_header(
        self, title: str, subtitle: str, status: str, status_text: str,
        *, edition_text: str = "", right_meta: str = "", accent_bar: RGBf = ACCENT,
    ) -> float:
        """渲染页面顶部纯白品牌卡片头，返回底部 Y 坐标。"""
        hdr = fitz.Rect(MARGIN, MARGIN, PAGE_W - MARGIN, MARGIN + 44.0)
        self.card(hdr, radius=8.0)
        sh = self.page.new_shape()
        draw_rounded_box(sh, fitz.Rect(hdr.x0 + 10, hdr.y0 + 9, hdr.x0 + 36, hdr.y0 + 35), 6.0, fill=accent_bar)
        sh.commit()
        self.text_in_rect(fitz.Rect(hdr.x0 + 10, hdr.y0 + 9, hdr.x0 + 36, hdr.y0 + 35), "3D", size=10.5, color=CARD_BG, bold=True, align="center", pad_x=1.0)
        st_w = min(132.0, max(92.0, self.text_width(status_text, 8.5) + 18.0))
        st_rect = fitz.Rect(hdr.x1 - 10 - st_w, hdr.y0 + 11, hdr.x1 - 10, hdr.y0 + 33)
        self.status_pill(st_rect, status, status_text, size=8.5)
        right_edge = st_rect.x0 - 8.0
        if edition_text:
            ew = min(84.0, max(52.0, self.text_width(edition_text, 7.5) + 14.0))
            ed_rect = fitz.Rect(right_edge - ew, hdr.y0 + 14, right_edge, hdr.y0 + 30)
            self.pill(ed_rect, edition_text, ACCENT_DEEP, ACCENT_SUBTLE, ACCENT_BD, size=7.5)
            right_edge = ed_rect.x0 - 8.0
        if right_meta:
            mw = min(180.0, self.text_width(right_meta, 8.0) + 10.0)
            self.text(right_edge, hdr.y0 + 25.0, right_meta, size=8.0, color=INK_HEADER, bold=True, align="right", max_w=mw)
            right_edge -= mw + 8.0
        self.text(hdr.x0 + 44.0, hdr.y0 + 21.0, title, size=13.5, color=INK_HEADING, bold=True, max_w=max(120.0, right_edge - (hdr.x0 + 44.0)))
        self.text(hdr.x0 + 44.0, hdr.y0 + 35.5, subtitle, size=8.0, color=INK_MUTED, max_w=hdr.x1 - hdr.x0 - 170.0)
        return hdr.y1
