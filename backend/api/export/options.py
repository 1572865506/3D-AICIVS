"""导出配置选项与文本安全清洗模块。

用途：定义 ExportOptions，提供控制字符清洗与防 Excel 公式注入 safe_excel_text。
输入：原始字符串/配置字典；输出：安全文本或归一化 ExportOptions。
调用方：report_model.py、pdf_builder.py、Phase 2 Excel 导出器及 API 路由。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_FORMULA_PREFIXES = ("=", "+", "@", "-")


def clean_text(val: Any, *, max_len: int = 200) -> str:
    """移除 ASCII 控制字符并规整首尾空白。"""
    if val is None:
        return ""
    text = _CTRL_RE.sub("", str(val)).replace("\r\n", " ").replace("\r", " ").replace("\n", " ").strip()
    return text[:max_len] if max_len > 0 else text


def safe_excel_text(val: Any, *, max_len: int = 500) -> str:
    """清洗文本并防止 Excel 公式注入（以 = + @ - 开头时加前导单引号）。"""
    text = clean_text(val, max_len=max_len)
    if not text:
        return ""
    stripped = text.lstrip(" \t")
    return ("'" + text) if (stripped and stripped[0] in _FORMULA_PREFIXES) else text


@dataclass(frozen=True)
class ExportOptions:
    """报告导出共享配置选项。"""

    order_no: str = ""
    container_no: str = ""
    customer: str = ""
    remark: str = ""
    edition: str = "full"  # "full" | "client"
    dpi: int = 150  # 150 | 200
    unit_system: str = "metric"  # "metric" | "imperial"


def normalize_options(options: Optional[ExportOptions | Mapping[str, Any]] = None) -> ExportOptions:
    """将 None / dict / ExportOptions 归一化为合法的 ExportOptions 实例。"""
    if options is None:
        return ExportOptions()
    raw: Mapping[str, Any] = options.__dict__ if isinstance(options, ExportOptions) else options
    edition = str(raw.get("edition", "full")).strip().lower()
    edition = edition if edition in ("full", "client") else "full"
    try:
        dpi = 200 if int(raw.get("dpi", 150)) >= 180 else 150
    except (TypeError, ValueError):
        dpi = 150
    unit = str(raw.get("unit_system", "metric")).strip().lower()
    unit = unit if unit in ("metric", "imperial") else "metric"
    return ExportOptions(
        order_no=clean_text(raw.get("order_no", ""), max_len=64),
        container_no=clean_text(raw.get("container_no", ""), max_len=64),
        customer=clean_text(raw.get("customer", ""), max_len=80),
        remark=clean_text(raw.get("remark", ""), max_len=160),
        edition=edition,
        dpi=dpi,
        unit_system=unit,
    )
