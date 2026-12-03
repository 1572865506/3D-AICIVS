"""工业级 PDF / Excel 装柜作业指导书导出薄转调层。

用途：保持历史对外函数签名 100% 向后兼容，统一转调 Phase 1/2 共享导出引擎
（5-Sheet 原生公式 Excel + 瑞士工业风 3D 等距轴测多页 PDF）。
输入：payload (dict), locale ("zh-CN" | "en-US"), options (ExportOptions | dict | None)
输出：标准 .xlsx / .pdf 二进制字节流 (bytes)
调用方：backend/server.py（/api/v1/export/excel, /api/v1/export/pdf）与单测。
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from backend.api.export.excel_builder import build_excel_bytes
from backend.api.export.options import ExportOptions, normalize_options
from backend.api.export.pdf_builder import build_pdf_bytes


def build_loading_excel(
    payload: Mapping[str, Any],
    locale: str = "zh-CN",
    *,
    options: Optional[ExportOptions | Mapping[str, Any]] = None,
) -> bytes:
    """生成工业级 5-Sheet（full）或 2-Sheet（client）原生公式 Excel 字节流。"""
    return build_excel_bytes(payload, locale=locale, options=options)


def build_loading_pdf(
    payload: Mapping[str, Any],
    locale: str = "zh-CN",
    *,
    options: Optional[ExportOptions | Mapping[str, Any]] = None,
) -> bytes:
    """生成瑞士工业风多页 A4 横版 3D 等距轴测装柜 PDF 字节流。"""
    return build_pdf_bytes(payload, locale=locale, options=options)


__all__ = [
    "ExportOptions",
    "build_loading_excel",
    "build_loading_pdf",
    "normalize_options",
]
