"""瑞士工业风多页 PDF 组装与输出入口。

用途：串联共享报告模型 build_report_model 与多页渲染器 pdf_pages，
按 edition（full / client）与告警/托盘状态动态拼装多页 A4 横版 PDF 字节流。
输入：payload (dict), locale ("zh-CN"|"en-US"), options (ExportOptions|dict|None)
输出：标准多页 PDF 二进制字节流 (bytes)
调用方：Phase 2 API 路由桥接层与单元测试。
"""
from __future__ import annotations

import io
from typing import Any, List, Mapping, Optional

from PIL import Image

from .options import ExportOptions
from .pdf_pages import (
    render_appendix_page,
    render_cover_page,
    render_sku_legend_page,
    render_step_page,
)
from .pdf_theme import PdfTheme
from .report_model import ReportModel, build_report_model

# A4 横版标准像素尺寸 (297mm × 210mm)
_PAGE_SIZES = {
    150: (1754, 1240),
    200: (2339, 1654),
}


def build_pdf_pages(model: ReportModel) -> List[Image.Image]:
    """根据 ReportModel 渲染全部 PDF 页面（PIL.Image 列表）。"""
    dpi = model.options.dpi
    w, h = _PAGE_SIZES.get(dpi, _PAGE_SIZES[150])
    theme = PdfTheme(locale=model.locale, dpi=dpi)

    include_steps = model.options.edition == "full" and len(model.steps) > 0
    include_appendix = bool(model.pallets or model.metrics.alerts)

    total_pages = 2 + (len(model.steps) if include_steps else 0) + (1 if include_appendix else 0)
    pages: List[Image.Image] = []
    page_no = 1

    pages.append(render_cover_page(model, theme, w, h, page_no, total_pages))
    page_no += 1

    pages.append(render_sku_legend_page(model, theme, w, h, page_no, total_pages))
    page_no += 1

    if include_steps:
        for step_idx in range(len(model.steps)):
            pages.append(render_step_page(model, step_idx, theme, w, h, page_no, total_pages))
            page_no += 1

    if include_appendix:
        pages.append(render_appendix_page(model, theme, w, h, page_no, total_pages))

    return pages


def build_pdf_bytes(
    payload: Mapping[str, Any],
    locale: str = "zh-CN",
    *,
    options: Optional[ExportOptions | Mapping[str, Any]] = None,
) -> bytes:
    """生成工业级瑞士风多页装柜作业指导书 PDF 字节流。"""
    model = build_report_model(payload, locale=locale, options=options)
    pages = build_pdf_pages(model)
    buf = io.BytesIO()
    pages[0].save(
        buf,
        format="PDF",
        save_all=True,
        append_images=pages[1:],
        resolution=float(model.options.dpi),
    )
    return buf.getvalue()
