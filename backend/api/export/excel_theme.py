"""工业级 Excel 导出主题样式与打印排版辅助模块（与前端浅色卡片风格同源）。

用途：为 5-Sheet 工业装柜作业指导书 Excel 提供与前端设计令牌一致的现代浅色配色
（品牌电光蓝 #2563EB、浅石板表头 #F1F5F9、斑马纹 #F8FAFC、浅蓝合计行 #EFF6FF、
合规绿/警戒橙/拦截红状态徽章）、细灰边框、数字格式与横向一页宽打印配置。
调用方：backend/api/export/excel_builder.py。
"""
from __future__ import annotations

from typing import Dict, Iterable, Optional

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

# 前端同源现代浅色色板（与 pdf_theme.py 保持一致）
COLOR_NAVY = "2563EB"         # 品牌电光蓝（主标题/强强调）
COLOR_SUBHEADER = "F1F5F9"    # 浅石板表头底色
COLOR_ZEBRA = "F8FAFC"        # 偶数行浅灰底
COLOR_CARD_BG = "F8FAFC"      # 分节标题浅底
COLOR_TOTAL_BG = "EFF6FF"     # 浅蓝合计高亮底
COLOR_BORDER = "E2E8F0"       # 表格细灰边框
COLOR_INK = "1D2939"          # 正文墨字
COLOR_HEADER_INK = "334155"   # 表头灰墨字
COLOR_MUTED = "667085"        # 次级说明字

COLOR_OK_BG, COLOR_OK_FG = "ECFDF5", "079455"
COLOR_WARN_BG, COLOR_WARN_FG = "FFFBEB", "DC6803"
COLOR_FAIL_BG, COLOR_FAIL_FG = "FEF2F2", "D92D20"

FONT_FAMILY = "Arial"

# 预构建不可变样式对象（2,000+ 行复用避免重复构造开销）
THIN_SIDE = Side(border_style="thin", color=COLOR_BORDER)
MED_NAVY_SIDE = Side(border_style="medium", color=COLOR_NAVY)

BORDER_CELL = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
BORDER_TOTAL = Border(left=THIN_SIDE, right=THIN_SIDE, top=MED_NAVY_SIDE, bottom=THIN_SIDE)

FILL_NAVY = PatternFill("solid", fgColor=COLOR_NAVY)
FILL_SUBHEADER = PatternFill("solid", fgColor=COLOR_SUBHEADER)
FILL_ZEBRA = PatternFill("solid", fgColor=COLOR_ZEBRA)
FILL_CARD = PatternFill("solid", fgColor=COLOR_CARD_BG)
FILL_TOTAL = PatternFill("solid", fgColor=COLOR_TOTAL_BG)
FILL_OK = PatternFill("solid", fgColor=COLOR_OK_BG)
FILL_WARN = PatternFill("solid", fgColor=COLOR_WARN_BG)
FILL_FAIL = PatternFill("solid", fgColor=COLOR_FAIL_BG)

FONT_TITLE = Font(name=FONT_FAMILY, size=14, bold=True, color="FFFFFF")
FONT_SECTION = Font(name=FONT_FAMILY, size=11, bold=True, color="0F172A")
FONT_HEADER = Font(name=FONT_FAMILY, size=10, bold=True, color=COLOR_HEADER_INK)
FONT_BODY = Font(name=FONT_FAMILY, size=10, color=COLOR_INK)
FONT_BODY_BOLD = Font(name=FONT_FAMILY, size=10, bold=True, color="0F172A")
FONT_MUTED = Font(name=FONT_FAMILY, size=9, color=COLOR_MUTED)
FONT_OK = Font(name=FONT_FAMILY, size=10, bold=True, color=COLOR_OK_FG)
FONT_WARN = Font(name=FONT_FAMILY, size=10, bold=True, color=COLOR_WARN_FG)
FONT_FAIL = Font(name=FONT_FAMILY, size=10, bold=True, color=COLOR_FAIL_FG)

ALIGN_LEFT = Alignment(horizontal="left", vertical="center", wrap_text=False)
ALIGN_LEFT_WRAP = Alignment(horizontal="left", vertical="center", wrap_text=True)
ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=False)
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=False)

# 常用数字格式
FMT_INT = "#,##0"
FMT_DEC2 = "#,##0.00"
FMT_DEC3 = "0.000"
FMT_PCT1 = "0.0%"


def status_style(status: str) -> tuple[PatternFill, Font]:
    """根据 PASS/CHECK/FAIL/SHORT 等状态返回红绿灯填充与字体。"""
    code = str(status or "").upper()
    if code in ("PASS", "OK"):
        return FILL_OK, FONT_OK
    if code in ("CHECK", "WARN", "SHORT"):
        return FILL_WARN, FONT_WARN
    return FILL_FAIL, FONT_FAIL


def style_header_row(ws: Worksheet, row_idx: int, col_count: int, height: float = 24.0) -> None:
    """将指定行渲染为前端同源浅石板 #F1F5F9 表头样式。"""
    ws.row_dimensions[row_idx].height = height
    for ci in range(1, col_count + 1):
        cell = ws.cell(row_idx, ci)
        cell.fill = FILL_SUBHEADER
        cell.font = FONT_HEADER
        cell.border = BORDER_CELL
        cell.alignment = ALIGN_CENTER


def style_section_banner(ws: Worksheet, row_idx: int, title: str, col_count: int) -> None:
    """渲染分节标题行并合并跨列。"""
    ws.merge_cells(start_row=row_idx, start_column=1, end_row=row_idx, end_column=col_count)
    cell = ws.cell(row_idx, 1, title)
    cell.font = FONT_SECTION
    cell.fill = FILL_CARD
    cell.alignment = ALIGN_LEFT
    ws.row_dimensions[row_idx].height = 22.0
    for ci in range(1, col_count + 1):
        ws.cell(row_idx, ci).border = BORDER_CELL


def apply_freeze_panes(ws: Worksheet, cell_ref: str = "A2") -> None:
    """冻结窗格辅助（默认冻结首行）。"""
    ws.freeze_panes = cell_ref


def configure_print_landscape(ws: Worksheet, *, repeat_header_row: Optional[int] = 1) -> None:
    """配置 A4 横向一页宽自适应打印属性。"""
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = 0.35
    ws.page_margins.right = 0.35
    ws.page_margins.top = 0.4
    ws.page_margins.bottom = 0.4
    if repeat_header_row and repeat_header_row >= 1:
        ws.print_title_rows = f"{repeat_header_row}:{repeat_header_row}"


def set_column_widths(ws: Worksheet, widths: Dict[int, float] | Iterable[float]) -> None:
    """按显式映射或顺序列表设置列宽（避免对 2,000+ 行全表扫描测宽耗时）。"""
    if isinstance(widths, dict):
        items = widths.items()
    else:
        items = enumerate(widths, start=1)
    for col_idx, width in items:
        ws.column_dimensions[get_column_letter(col_idx)].width = max(6.0, float(width))
