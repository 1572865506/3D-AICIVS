"""工业级装柜导出报告包（全矢量 PDF v3.0 + 多柜 Fleet 同构模型 + 原生公式 Excel）。

用途：对外统一暴露 ExportOptions、safe_excel_text、ReportModel、FleetReportModel、
build_report_model、build_fleet_report_model、render_overview_triptych_png 与 build_pdf_bytes。
调用方：Excel 导出器、API 导出路由及测试套件。
"""
from .options import ExportOptions, clean_text, normalize_options, safe_excel_text
from .pdf_builder import build_fleet_pdf_doc, build_pdf_bytes, build_pdf_pages
from .pdf_diagrams import (
    draw_isometric_step,
    draw_orthographic_view,
    draw_vector_isometric_step,
    draw_vector_orthographic_view,
    render_overview_triptych_png,
)
from .report_model import (
    ContainerInfo,
    ContainerManifestRow,
    FleetReportModel,
    MasterSkuSummary,
    PalletSummary,
    PlacedBox,
    ReportMetrics,
    ReportModel,
    SkuSummary,
    StepPlan,
    build_fleet_report_model,
    build_report_model,
)

__all__ = [
    "ContainerInfo",
    "ContainerManifestRow",
    "ExportOptions",
    "FleetReportModel",
    "MasterSkuSummary",
    "PalletSummary",
    "PlacedBox",
    "ReportMetrics",
    "ReportModel",
    "SkuSummary",
    "StepPlan",
    "build_fleet_pdf_doc",
    "build_fleet_report_model",
    "build_pdf_bytes",
    "build_pdf_pages",
    "build_report_model",
    "clean_text",
    "draw_isometric_step",
    "draw_orthographic_view",
    "draw_vector_isometric_step",
    "draw_vector_orthographic_view",
    "normalize_options",
    "render_overview_triptych_png",
    "safe_excel_text",
]
