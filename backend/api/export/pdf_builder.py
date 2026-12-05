"""全矢量多页 PDF 组装与输出入口（PyMuPDF Native Vector v3.0）。

用途：串联 build_fleet_report_model → pdf_manifest_pages（Page 1 货柜清单）→
逐柜 pdf_pages（总览签发页 + 分步 3D 作业页 + 按需附录页）→ 两阶段页码回填 →
doc.subset_fonts() 字体子集化 → doc.tobytes(garbage=4, deflate=True)。
输入：payload (dict), locale ("zh-CN"|"en-US"), options (ExportOptions|dict|None)
输出：100% 全矢量多页 PDF 二进制字节流 (bytes)
调用方：backend/api/export_report.py、backend/server.py 与单元测试。
"""
from __future__ import annotations

from typing import Any, List, Mapping, Optional, Tuple

import fitz

from .i18n import tr
from .options import ExportOptions
from .pdf_manifest_pages import render_manifest_pages
from .pdf_pages import (
    render_container_overview_page,
    render_vector_appendix_page,
    render_vector_step_pages,
    stamp_footers,
)
from .report_model import (
    ContainerManifestRow,
    FleetReportModel,
    MasterSkuSummary,
    ReportModel,
    build_fleet_report_model,
)


class _VectorPageList(List[fitz.Page]):
    """持有底层 fitz.Document 引用的页面列表，防止单测遍历页面时文档被提前回收。"""

    def __init__(self, doc: fitz.Document) -> None:
        super().__init__([doc[i] for i in range(len(doc))])
        self._doc = doc


def _wrap_single_model(model: ReportModel) -> FleetReportModel:
    """将单柜 ReportModel 零开销包装为单柜 FleetReportModel。"""
    c, m, loc = model.container, model.metrics, model.locale
    stops_cnt = len({b.stop_index for b in model.boxes} or {1})
    row = ContainerManifestRow(
        1, "#C01", c.code, model.options.container_no, "",
        c.length_mm, c.width_mm, c.height_mm,
        m.placed_count, m.total_weight_kg, m.weight_util_pct, m.volume_util_pct,
        m.cog_offset_x_pct, m.cog_offset_y_pct, m.status, m.pallet_count, stops_cnt,
    )
    master_skus = [
        MasterSkuSummary(
            s.sku_index, s.sku, s.l_mm, s.w_mm, s.h_mm, s.unit_weight_kg,
            list(s.constraints), s.requested_qty, s.placed_qty, s.shortage_qty,
            "#C01", s.total_weight_kg, s.volume_m3, s.volume_share_pct,
        )
        for s in model.skus
    ]
    return FleetReportModel(
        loc, model.options, model.generated_at, False,
        model.options.order_no, "", tr("fleet_single", loc, code=c.code),
        0.0, "USD", m.status, m.requested_count, m.placed_count,
        sum(s.shortage_qty for s in master_skus), m.total_weight_kg,
        m.used_vol_m3, m.container_vol_m3, m.volume_util_pct,
        [row], master_skus, [model], [],
    )


def build_fleet_pdf_doc(fleet: FleetReportModel) -> fitz.Document:
    """根据 FleetReportModel 渲染全矢量多页 PyMuPDF Document。"""
    doc = fitz.open()
    breadcrumbs: List[str] = []
    breadcrumbs.extend(render_manifest_pages(doc, fleet))

    for rm, row in zip(fleet.containers, fleet.manifest_rows):
        breadcrumbs.append(render_container_overview_page(doc, rm, fleet, row))
        if fleet.options.edition == "full" and rm.steps:
            for step_idx in range(len(rm.steps)):
                breadcrumbs.extend(render_vector_step_pages(doc, rm, row, step_idx))
        if rm.pallets or rm.metrics.alerts or row.stop_count > 1:
            breadcrumbs.append(render_vector_appendix_page(doc, rm, row))

    stamp_footers(doc, breadcrumbs, fleet.locale, remark=fleet.options.remark)
    return doc


def build_pdf_pages(model: ReportModel | FleetReportModel) -> List[fitz.Page]:
    """根据 ReportModel 或 FleetReportModel 渲染全部全矢量 PDF 页面列表（向后兼容）。"""
    fleet = model if isinstance(model, FleetReportModel) else _wrap_single_model(model)
    doc = build_fleet_pdf_doc(fleet)
    return _VectorPageList(doc)


def build_pdf_bytes(
    payload: Mapping[str, Any],
    locale: str = "zh-CN",
    *,
    options: Optional[ExportOptions | Mapping[str, Any]] = None,
) -> bytes:
    """生成 100% 全矢量多页 A4 横版装柜作业指导书 PDF 字节流（单柜 & 多柜同构）。"""
    fleet = build_fleet_report_model(payload, locale=locale, options=options)
    doc = build_fleet_pdf_doc(fleet)
    try:
        doc.subset_fonts()
        return doc.tobytes(garbage=4, deflate=True)
    finally:
        doc.close()
