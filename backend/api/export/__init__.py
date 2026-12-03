"""工业级装柜导出报告包（Phase 1 共享模型 + 瑞士工业风多页 PDF）。

用途：对外统一暴露 ExportOptions、safe_excel_text、ReportModel、build_report_model、
render_overview_triptych_png 与 build_pdf_bytes。
调用方：Phase 2 Excel 导出器、API 导出路由及测试套件。
"""
from .options import ExportOptions, clean_text, normalize_options, safe_excel_text
from .pdf_builder import build_pdf_bytes, build_pdf_pages
from .pdf_diagrams import (
    draw_isometric_step,
    draw_orthographic_view,
    render_overview_triptych_png,
)
from .report_model import (
    ContainerInfo,
    PalletSummary,
    PlacedBox,
    ReportMetrics,
    ReportModel,
    SkuSummary,
    StepPlan,
    build_report_model,
)

__all__ = [
    "ContainerInfo",
    "ExportOptions",
    "PalletSummary",
    "PlacedBox",
    "ReportMetrics",
    "ReportModel",
    "SkuSummary",
    "StepPlan",
    "build_pdf_bytes",
    "build_pdf_pages",
    "build_report_model",
    "clean_text",
    "draw_isometric_step",
    "draw_orthographic_view",
    "normalize_options",
    "render_overview_triptych_png",
    "safe_excel_text",
]
