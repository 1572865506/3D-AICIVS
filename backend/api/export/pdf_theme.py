"""瑞士工业风 PDF 主题、12 色 SKU 调色板、12 种黑白纹理与字体加载器。

用途：统一管理 PDF 配色、三面明暗着色、黑白打印纹理 tile 缓存与 CJK/Latin 字体回退。
输入：locale ("zh-CN"|"en-US"), dpi (150|200)；输出：PdfTheme 实例。
调用方：pdf_diagrams.py、pdf_pages.py、pdf_builder.py。
"""
from __future__ import annotations

import os
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFont

RGB = Tuple[int, int, int]

NAVY: RGB = (19, 49, 92)           # #13315C 主色
NAVY_SOFT: RGB = (238, 243, 249)
BG_PAGE: RGB = (255, 255, 255)
BG_PANEL: RGB = (248, 250, 252)
BORDER: RGB = (203, 213, 225)
BORDER_DARK: RGB = (71, 85, 105)
INK: RGB = (15, 23, 42)
INK_MUTED: RGB = (100, 116, 139)

SAFE_GREEN: RGB = (26, 127, 55)    # #1A7F37
WARN_AMBER: RGB = (183, 121, 31)   # #B7791F
DANGER_RED: RGB = (198, 40, 40)    # #C62828
DOOR_ORANGE: RGB = (227, 100, 20)  # #E36414

GHOST_TOP: RGB = (229, 231, 235)   # #E5E7EB
GHOST_LEFT: RGB = (209, 213, 219)  # #D1D5DB
GHOST_RIGHT: RGB = (196, 201, 212) # #C4C9D4
GHOST_EDGE: RGB = (156, 163, 175)  # #9CA3AF

SKU_COLORS: List[RGB] = [
    (37, 99, 235), (16, 150, 104), (217, 119, 6), (220, 38, 38),
    (124, 58, 237), (8, 145, 178), (219, 39, 119), (101, 163, 13),
    (234, 88, 12), (79, 70, 229), (13, 148, 136), (161, 98, 7),
]
PATTERN_NAMES: List[str] = [
    "solid", "diag_r", "diag_l", "cross", "horiz", "vert",
    "dots_sparse", "grid", "diag_dense", "dots_dense", "brick", "frame",
]
_CJK_FONTS = [
    "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc", "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
]
_LATIN_FONTS = [
    "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]


def _shade(rgb: RGB, factor: float) -> RGB:
    if factor >= 0:
        return tuple(min(255, int(c + (255 - c) * factor)) for c in rgb)  # type: ignore[return-value]
    return tuple(max(0, int(c * (1.0 + factor))) for c in rgb)  # type: ignore[return-value]


def _make_pattern_tile(base_rgb: RGB, pat_idx: int, tile_sz: int = 16) -> Image.Image:
    """生成 16x16 黑白打印兼容纹理 tile（12 种图案）。"""
    img = Image.new("RGB", (tile_sz, tile_sz), base_rgb)
    d, lc, hc, p = ImageDraw.Draw(img), _shade(base_rgb, -0.42), _shade(base_rgb, 0.55), pat_idx % 12
    if p == 1:
        for o in (-16, -8, 0, 8, 16): d.line([(o, 16), (o + 16, 0)], fill=lc, width=1)
    elif p == 2:
        for o in (-16, -8, 0, 8, 16): d.line([(o, 0), (o + 16, 16)], fill=lc, width=1)
    elif p == 3:
        for o in (-8, 0, 8):
            d.line([(o, 0), (o + 16, 16)], fill=lc, width=1)
            d.line([(o, 16), (o + 16, 0)], fill=lc, width=1)
    elif p == 4:
        for y in (3, 11): d.line([(0, y), (16, y)], fill=lc, width=2)
    elif p == 5:
        for x in (3, 11): d.line([(x, 0), (x, 16)], fill=lc, width=2)
    elif p == 6:
        for x, y in ((4, 4), (12, 12)): d.ellipse([x - 2, y - 2, x + 2, y + 2], fill=hc, outline=lc)
    elif p == 7:
        for k in (0, 8):
            d.line([(k, 0), (k, 16)], fill=lc, width=1)
            d.line([(0, k), (16, k)], fill=lc, width=1)
    elif p == 8:
        for o in range(-16, 32, 4): d.line([(o, 16), (o + 16, 0)], fill=lc, width=1)
    elif p == 9:
        for y in (3, 11):
            for x in (3, 11): d.rectangle([x, y, x + 2, y + 2], fill=lc)
    elif p == 10:
        d.line([(0, 0), (16, 0)], fill=lc); d.line([(0, 8), (16, 8)], fill=lc)
        d.line([(8, 0), (8, 8)], fill=lc); d.line([(0, 8), (0, 16)], fill=lc)
    elif p == 11:
        d.rectangle([2, 2, 13, 13], outline=hc, width=2)
    return img


class PdfTheme:
    """瑞士工业风主题对象（字体探测回退 + 12 色纹理预生成缓存）。"""

    def __init__(self, locale: str = "zh-CN", dpi: int = 150) -> None:
        self.locale, self.dpi, self.scale = locale, dpi, dpi / 150.0
        paths = (_LATIN_FONTS + _CJK_FONTS) if locale == "en-US" else (_CJK_FONTS + _LATIN_FONTS)
        self._font_path = next((p for p in paths if os.path.exists(p)), None)
        self._fonts: Dict[int, ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
        self._sheets: Dict[int, Image.Image] = {}
        for idx in range(len(SKU_COLORS)):
            tile = _make_pattern_tile(SKU_COLORS[idx], idx)
            sheet = Image.new("RGB", (128, 128))
            for ty in range(0, 128, 16):
                for tx in range(0, 128, 16):
                    sheet.paste(tile, (tx, ty))
            self._sheets[idx] = sheet

    def font(self, pt_at_150: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        sz = max(9, int(round(pt_at_150 * self.scale)))
        if sz not in self._fonts:
            try:
                self._fonts[sz] = ImageFont.truetype(self._font_path, sz) if self._font_path else ImageFont.load_default()
            except OSError:
                self._fonts[sz] = ImageFont.load_default()
        return self._fonts[sz]

    def sku_rgb(self, sku_index: int) -> RGB:
        return SKU_COLORS[(max(1, sku_index) - 1) % len(SKU_COLORS)]

    def sku_iso_faces(self, sku_index: int) -> Tuple[RGB, RGB, RGB]:
        """返回 3D 轴测三面着色：(顶面 +15%, 正面原色, 侧面 -18%)。"""
        base = self.sku_rgb(sku_index)
        return _shade(base, 0.15), base, _shade(base, -0.18)

    def status_rgb(self, status: str) -> RGB:
        return SAFE_GREEN if status == "PASS" else (WARN_AMBER if status == "CHECK" else DANGER_RED)

    def fill_textured_rect(
        self, img: Image.Image, draw: ImageDraw.ImageDraw, rect: Tuple[int, int, int, int], sku_index: int, *, outline: RGB = INK
    ) -> None:
        """在指定矩形快速裁贴预生成黑白纹理并描边。"""
        x0, y0, x1, y1 = rect
        rw, rh = x1 - x0, y1 - y0
        if rw <= 0 or rh <= 0:
            return
        idx = (max(1, sku_index) - 1) % len(SKU_COLORS)
        if rw < 10 or rh < 10 or idx == 0:
            draw.rectangle([x0, y0, x1, y1], fill=SKU_COLORS[idx], outline=outline, width=1)
            return
        sheet = self._sheets[idx]
        if rw <= 128 and rh <= 128:
            img.paste(sheet.crop((0, 0, rw, rh)), (x0, y0))
        else:
            for yy in range(y0, y1, 128):
                ch = min(128, y1 - yy)
                for xx in range(x0, x1, 128):
                    cw = min(128, x1 - xx)
                    img.paste(sheet.crop((0, 0, cw, ch)), (xx, yy))
        draw.rectangle([x0, y0, x1, y1], outline=outline, width=1)
