"""工业级 5-Sheet 原生公式 Excel 装柜作业指导书构建器。

用途：复用 Phase 1 共享数据模型 build_report_model 与三视图渲染器
render_overview_triptych_png，生成 5 工作表（full）或 2 工作表（client）的
瑞士工业风装柜 Excel，支持原生公式计算、防公式注入与横向一页宽打印。
输入：payload (dict), locale ("zh-CN"|"en-US"), options (ExportOptions|dict|None)
输出：标准 .xlsx 二进制字节流 (bytes)
调用方：backend/api/export_report.py、API 导出路由及单元测试。
"""
from __future__ import annotations

import io
from typing import Any, Dict, Mapping, Optional, Sequence

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.worksheet.worksheet import Worksheet

from . import excel_theme as T
from .i18n import fmt_dim, fmt_len_m, fmt_vol, fmt_weight, tr
from .options import ExportOptions, safe_excel_text
from .pdf_diagrams import render_overview_triptych_png
from .report_model import ReportModel, build_report_model

_BLANK = "____________"


def _meta_val(raw: str) -> str:
    cleaned = safe_excel_text(raw)
    return cleaned if cleaned else _BLANK


def _style_data_row(
    ws: Worksheet,
    row_idx: int,
    col_count: int,
    *,
    zebra: bool = False,
    center_cols: Sequence[int] = (),
    right_cols: Sequence[int] = (),
    fmts: Optional[Dict[int, str]] = None,
    height: float = 20.0,
) -> None:
    """统一设置数据行边框、斑马纹、对齐与数字格式。"""
    ws.row_dimensions[row_idx].height = height
    fmt_map = fmts or {}
    for ci in range(1, col_count + 1):
        cell = ws.cell(row_idx, ci)
        cell.border, cell.font = T.BORDER_CELL, T.FONT_BODY
        if zebra:
            cell.fill = T.FILL_ZEBRA
        cell.alignment = T.ALIGN_CENTER if ci in center_cols else (T.ALIGN_RIGHT if ci in right_cols else T.ALIGN_LEFT)
        if ci in fmt_map:
            cell.number_format = fmt_map[ci]


def _sheet_overview(ws: Worksheet, model: ReportModel, is_en: bool) -> None:
    """Sheet 1：总览与安全签发 + 嵌入高清三视图工程图。"""
    ws.title = "Overview & Safety" if is_en else "总览与安全签发"
    m, c, opts, loc = model.metrics, model.container, model.options, model.locale
    unit = opts.unit_system

    ws.merge_cells("A1:F1")
    c1 = ws.cell(1, 1, f"{tr('doc_title', loc)}  |  {safe_excel_text(c.code)}")
    c1.fill, c1.font, c1.alignment = T.FILL_NAVY, T.FONT_TITLE, T.ALIGN_LEFT
    ws.row_dimensions[1].height = 30.0

    ed_lbl = tr("edition_client" if opts.edition == "client" else "edition_full", loc)
    ws.merge_cells("A2:D2")
    sub = ws.cell(2, 1, f"{tr('doc_subtitle', loc)}  [{ed_lbl}]")
    sub.font, sub.fill, sub.alignment = T.FONT_MUTED, T.FILL_CARD, T.ALIGN_LEFT
    ws.merge_cells("E2:F2")
    st_fill, st_font = T.status_style(m.status)
    stc = ws.cell(2, 5, tr(f"status_{m.status}", loc))
    stc.fill, stc.font, stc.alignment = st_fill, st_font, T.ALIGN_CENTER
    ws.row_dimensions[2].height = 22.0
    for ci in range(1, 7):
        ws.cell(2, ci).border = T.BORDER_CELL

    meta_rows = [
        (tr("order_no", loc), _meta_val(opts.order_no), tr("container_no", loc), _meta_val(opts.container_no), tr("sign_date", loc), model.generated_at),
        (tr("customer", loc), _meta_val(opts.customer), tr("container_spec", loc), f"{safe_excel_text(c.code)} ({fmt_dim(c.length_mm, c.width_mm, c.height_mm, unit)})", tr("remark", loc), _meta_val(opts.remark)),
    ]
    for ri, vals in enumerate(meta_rows, start=3):
        ws.row_dimensions[ri].height = 20.0
        for ci, val in enumerate(vals, start=1):
            cell = ws.cell(ri, ci, val)
            is_lbl = ci in (1, 3, 5)
            cell.font = T.FONT_BODY_BOLD if is_lbl else T.FONT_BODY
            cell.fill = T.FILL_CARD if is_lbl else T.FILL_ZEBRA
            cell.alignment = T.ALIGN_RIGHT if is_lbl else T.ALIGN_LEFT
            cell.border = T.BORDER_CELL

    T.style_section_banner(ws, 6, "KPI Summary & Compliance Audit" if is_en else "核心装柜指标与合规审计", 6)
    hdrs = ["Metric", "Value", "Note", "Metric", "Value", "Note"] if is_en else ["核心指标", "数值", "说明", "安全与载重指标", "数值", "说明"]
    for ci, h in enumerate(hdrs, start=1):
        ws.cell(7, ci, h)
    T.style_header_row(ws, 7, 6, height=22.0)

    kpi_pairs = [
        (tr("kpi_vol", loc), f"{m.volume_util_pct:.1f}%", f"{fmt_vol(m.used_vol_m3, unit)} / {fmt_vol(m.container_vol_m3, unit)}",
         tr("kpi_wt", loc), f"{m.weight_util_pct:.1f}%", f"Max {fmt_weight(c.max_payload_kg, unit)}"),
        ("Placed / Req Boxes" if is_en else "实装 / 应装件数", f"{m.placed_count} / {m.requested_count}", f"SKU: {len(model.skus)} | Steps: {len(model.steps)}",
         "Total Gross Weight" if is_en else "货物总重量", fmt_weight(m.total_weight_kg, unit), f"{tr('axle_front', loc)} {m.axle_front_pct:.0f}% / {tr('axle_rear', loc)} {m.axle_rear_pct:.0f}%"),
        (tr("kpi_cog", loc), f"ΔX {m.cog_offset_x_pct:+.1f}% / ΔY {m.cog_offset_y_pct:+.1f}%", f"({fmt_len_m(m.cog_mm[0], unit)}, {fmt_len_m(m.cog_mm[1], unit)}, {fmt_len_m(m.cog_mm[2], unit)})",
         tr("kpi_door", loc), f"SF {m.door_sf:.2f} / {fmt_len_m(m.door_gap_mm, unit)}", f"Door Zone {fmt_len_m(c.door_zone_mm, unit)}"),
        ("Collisions / Violations" if is_en else "碰撞 / 违规审计", f"{m.collisions} / {m.violations}", m.status,
         "Pallet Count" if is_en else "托盘数量", m.pallet_count, tr("audit_ok", loc) if not m.alerts else f"{len(m.alerts)} alert(s)"),
    ]
    for idx, vals in enumerate(kpi_pairs):
        ri = 8 + idx
        ws.row_dimensions[ri].height = 20.0
        for ci, val in enumerate(vals, start=1):
            cell = ws.cell(ri, ci, val)
            cell.border = T.BORDER_CELL
            cell.font = T.FONT_BODY_BOLD if ci in (2, 5) else T.FONT_BODY
            if idx % 2 == 1:
                cell.fill = T.FILL_ZEBRA
            cell.alignment = T.ALIGN_CENTER if ci in (2, 5) else T.ALIGN_LEFT

    ws.merge_cells("A12:F12")
    audit_txt = tr("audit_ok", loc) if not m.alerts else " | ".join(safe_excel_text(a) for a in m.alerts[:4])
    ac = ws.cell(12, 1, f"{tr('audit_title', loc)}: {audit_txt}")
    ac.fill, ac.font, ac.alignment = st_fill, st_font, T.ALIGN_LEFT_WRAP
    ws.row_dimensions[12].height = 24.0
    for ci in range(1, 7):
        ws.cell(12, ci).border = T.BORDER_CELL

    T.style_section_banner(ws, 14, "Engineering Orthographic Views (Top / Side / Rear)" if is_en else "装柜三视图工程图纸（俯视 / 侧视 / 门区后视）", 6)
    xl_img = XLImage(io.BytesIO(render_overview_triptych_png(model, width=1080, height=340)))
    xl_img.width, xl_img.height = 900, 283
    ws.add_image(xl_img, "A15")

    T.set_column_widths(ws, [20, 22, 26, 20, 22, 26])
    T.configure_print_landscape(ws, repeat_header_row=None)


def _sheet_sku_manifest(ws: Worksheet, model: ReportModel, is_en: bool) -> None:
    """Sheet 2：SKU 装柜总清单（含原生公式列与底部 SUM 合计行）。"""
    ws.title = "SKU Packing List" if is_en else "SKU 装柜总清单"
    headers = (
        ["Code", "SKU", "Dimensions (L×W×H)", "Unit Wt(kg)", "Constraints", "Req Qty", "Placed Qty", "Shortage", "Total Wt(kg)", "Total Vol(m³)", "Vol Share", "Status"]
        if is_en
        else ["编号", "SKU", "外尺寸 (L×W×H)", "单重(kg)", "约束标签", "应装数", "实装数", "缺口", "总重(kg)", "总体积(m³)", "体积占比", "状态"]
    )
    ws.append(headers)
    T.style_header_row(ws, 1, len(headers))
    T.apply_freeze_panes(ws, "A2")

    n_skus, total_row = len(model.skus), 2 + len(model.skus)
    unit = model.options.unit_system
    fmts = {4: T.FMT_DEC2, 6: T.FMT_INT, 7: T.FMT_INT, 8: T.FMT_INT, 9: T.FMT_DEC2, 10: T.FMT_DEC3, 11: T.FMT_PCT1}

    for idx, s in enumerate(model.skus):
        r = 2 + idx
        uvol = (s.l_mm * s.w_mm * s.h_mm) / 1e9
        ws.append([
            f"#{s.sku_index:02d}", safe_excel_text(s.sku), fmt_dim(s.l_mm, s.w_mm, s.h_mm, unit),
            round(s.unit_weight_kg, 3), " / ".join(s.constraints), int(s.requested_qty), int(s.placed_qty),
            f"=MAX(0,F{r}-G{r})", f"=D{r}*G{r}", f"={uvol:.6f}*G{r}",
            f"=IF($J${total_row}>0,J{r}/$J${total_row},0)", f'=IF(H{r}=0,"PASS","SHORT")',
        ])
        _style_data_row(ws, r, 12, zebra=(idx % 2 == 1), center_cols=(1, 5, 12), right_cols=(4, 6, 7, 8, 9, 10, 11), fmts=fmts)
        st_fill, st_font = T.status_style("PASS" if s.shortage_qty == 0 else "SHORT")
        ws.cell(r, 12).fill, ws.cell(r, 12).font = st_fill, st_font

    last_data = 1 + n_skus
    sum_col = lambda col: f"=SUM({col}2:{col}{last_data})" if n_skus else "=0"
    ws.append([
        tr("row_total", model.locale), "", "", "", "",
        sum_col("F"), sum_col("G"), sum_col("H"), sum_col("I"), sum_col("J"), sum_col("K"),
        f'=IF(H{total_row}=0,"PASS","SHORT")',
    ])
    ws.row_dimensions[total_row].height = 22.0
    for ci in range(1, 13):
        cell = ws.cell(total_row, ci)
        cell.fill, cell.font, cell.border = T.FILL_TOTAL, T.FONT_BODY_BOLD, T.BORDER_TOTAL
        cell.alignment = T.ALIGN_CENTER if ci in (1, 12) else (T.ALIGN_RIGHT if ci >= 6 else T.ALIGN_LEFT)
        if ci in fmts:
            cell.number_format = fmts[ci]

    T.set_column_widths(ws, [8, 22, 20, 12, 16, 10, 10, 10, 14, 14, 11, 10])
    T.configure_print_landscape(ws, repeat_header_row=1)


def _sheet_steps(ws: Worksheet, model: ReportModel, is_en: bool) -> None:
    """Sheet 3：分步装柜作业表（含现场核对勾选列）。"""
    ws.title = "Step-by-Step Guide" if is_en else "分步装柜作业表"
    headers = (
        ["Step", "X Depth Range", "SKU", "Qty", "Orientation", "Subtotal Wt(kg)", "Field Notes", "Check"]
        if is_en
        else ["步骤号", "X 纵深区间", "SKU", "件数", "摆放朝向", "重量小计(kg)", "现场注意事项", "现场核对"]
    )
    ws.append(headers)
    T.style_header_row(ws, 1, len(headers))
    T.apply_freeze_panes(ws, "A2")

    unit = model.options.unit_system
    check_lbl = "[ ] Checked" if is_en else "[ ] 已核对"
    row_no = 1
    for st in model.steps:
        x_range = f"{fmt_len_m(st.x_start_mm, unit)} ~ {fmt_len_m(st.x_end_mm, unit)}"
        note_text = safe_excel_text(("; " if is_en else "；").join(st.notes))
        step_lbl = f"Step {st.step_no}" if is_en else f"第 {st.step_no} 步"
        for sku_idx, sku_name, qty, orient, wt in st.sku_breakdown:
            row_no += 1
            ws.append([step_lbl, x_range, f"#{sku_idx:02d} {safe_excel_text(sku_name)}", int(qty), orient, round(wt, 2), note_text, check_lbl])
            _style_data_row(ws, row_no, 8, zebra=(row_no % 2 == 1), center_cols=(1, 5, 8), right_cols=(4, 6), fmts={4: T.FMT_INT, 6: T.FMT_DEC2})

    T.set_column_widths(ws, [11, 20, 26, 9, 12, 15, 42, 13])
    T.configure_print_landscape(ws, repeat_header_row=1)


def _sheet_pallets_safety(ws: Worksheet, model: ReportModel, is_en: bool) -> None:
    """Sheet 4：托盘与安全明细（重心/门区/告警/托盘汇总）。"""
    ws.title = "Pallets & Safety" if is_en else "托盘与安全明细"
    m, c, unit = model.metrics, model.container, model.options.unit_system

    T.style_section_banner(ws, 1, "Center of Gravity, Door Zone & Safety Audit" if is_en else "重心分布、门区安全与合规明细", 6)
    for ci, h in enumerate(["Check Item", "Value", "Threshold / Target", "Status", "Remark", ""] if is_en else ["核查项", "实测值", "安全阈值", "结论", "说明", ""], start=1):
        ws.cell(2, ci, h)
    T.style_header_row(ws, 2, 6, height=22.0)

    safety_rows = [
        ("Longitudinal CoG ΔX" if is_en else "纵向重心偏移 ΔX", f"{m.cog_offset_x_pct:+.1f}%", "±15.0%", "PASS" if abs(m.cog_offset_x_pct) <= 15.0 else "CHECK", f"Front {m.axle_front_pct:.0f}% / Rear {m.axle_rear_pct:.0f}%"),
        ("Lateral CoG ΔY" if is_en else "横向重心偏移 ΔY", f"{m.cog_offset_y_pct:+.1f}%", "±8.0%", "PASS" if abs(m.cog_offset_y_pct) <= 8.0 else "CHECK", f"CoG ({fmt_len_m(m.cog_mm[0], unit)}, {fmt_len_m(m.cog_mm[1], unit)}, {fmt_len_m(m.cog_mm[2], unit)})"),
        ("Door Safety Factor" if is_en else "门区安全系数", f"SF {m.door_sf:.2f}", "≥ 1.20", "PASS" if m.door_sf >= 1.2 else "CHECK", f"Gap {fmt_len_m(m.door_gap_mm, unit)} / Zone {fmt_len_m(c.door_zone_mm, unit)}"),
        ("Collisions / Violations" if is_en else "碰撞 / 违规数", f"{m.collisions} / {m.violations}", "0 / 0", "PASS" if (m.collisions == 0 and m.violations == 0) else "FAIL", m.status),
    ]
    for ri, (k, v, thr, st, rem) in enumerate(safety_rows, start=3):
        ws.append([k, v, thr, st, rem, ""])
        _style_data_row(ws, ri, 6, zebra=(ri % 2 == 1), center_cols=(2, 3, 4))
        ws.cell(ri, 4).fill, ws.cell(ri, 4).font = T.status_style(st)

    row_cur = 8
    T.style_section_banner(ws, row_cur, tr("alerts_title", model.locale), 6)
    row_cur += 1
    st_fill, st_font = T.status_style(m.status)
    for al in (model.metrics.alerts or [tr("no_alerts", model.locale)]):
        ws.merge_cells(start_row=row_cur, start_column=1, end_row=row_cur, end_column=6)
        cell = ws.cell(row_cur, 1, safe_excel_text(al))
        cell.font = st_font if model.metrics.alerts else T.FONT_BODY
        cell.fill = st_fill if model.metrics.alerts else T.FILL_CARD
        cell.alignment = T.ALIGN_LEFT
        for ci in range(1, 7):
            ws.cell(row_cur, ci).border = T.BORDER_CELL
        row_cur += 1

    row_cur += 1
    T.style_section_banner(ws, row_cur, tr("pallets_title", model.locale), 6)
    row_cur += 1
    p_hdrs = ["Pallet ID", "Boxes", "Weight (kg)", "Pos (X, Y)", "Dims (L×W×H)", "SKUs"] if is_en else ["托盘号", "件数", "重量 (kg)", "位置 (X, Y)", "尺寸 (L×W×H)", "包含 SKU"]
    for ci, h in enumerate(p_hdrs, start=1):
        ws.cell(row_cur, ci, h)
    T.style_header_row(ws, row_cur, 6, height=22.0)
    row_cur += 1

    if not model.pallets:
        ws.merge_cells(start_row=row_cur, start_column=1, end_row=row_cur, end_column=6)
        c0 = ws.cell(row_cur, 1, tr("no_pallets", model.locale))
        c0.font, c0.alignment = T.FONT_MUTED, T.ALIGN_LEFT
    else:
        for idx, pal in enumerate(model.pallets):
            ws.append([
                safe_excel_text(pal.pallet_id), int(pal.box_count), round(pal.total_weight_kg, 2),
                f"({fmt_len_m(pal.x_mm, unit)}, {fmt_len_m(pal.y_mm, unit)})",
                fmt_dim(pal.l_mm, pal.w_mm, pal.h_mm, unit), safe_excel_text(", ".join(pal.skus)),
            ])
            _style_data_row(ws, row_cur, 6, zebra=(idx % 2 == 1), right_cols=(2, 3), fmts={2: T.FMT_INT, 3: T.FMT_DEC2})
            row_cur += 1

    T.set_column_widths(ws, [22, 16, 16, 18, 26, 28])
    T.configure_print_landscape(ws, repeat_header_row=None)


def _sheet_placements_3d(ws: Worksheet, model: ReportModel, is_en: bool) -> None:
    """Sheet 5：3D 坐标明细（2,000+ 箱高性能写入，冻结首行）。"""
    ws.title = "3D Placements" if is_en else "3D 坐标明细"
    headers = (
        ["Box #", "Step", "SKU", "X(m)", "Y(m)", "Z(m)", "L(m)", "W(m)", "H(m)", "Weight(kg)", "Orientation", "Pallet ID", "Stop"]
        if is_en
        else ["箱号", "步骤", "SKU", "X(m)", "Y(m)", "Z(m)", "L(m)", "W(m)", "H(m)", "重量(kg)", "朝向", "托盘ID", "站次"]
    )
    ws.append(headers)
    T.style_header_row(ws, 1, len(headers))
    T.apply_freeze_panes(ws, "A2")

    sku_cache: Dict[str, str] = {}
    pal_cache: Dict[str, str] = {}
    for b in model.boxes:
        s_txt = sku_cache.setdefault(b.sku, safe_excel_text(b.sku))
        p_txt = pal_cache.setdefault(b.pallet_id, safe_excel_text(b.pallet_id) if b.pallet_id else "-")
        ws.append([
            b.idx, b.step_index + 1, s_txt,
            round(b.x_mm / 1000.0, 3), round(b.y_mm / 1000.0, 3), round(b.z_mm / 1000.0, 3),
            round(b.l_mm / 1000.0, 3), round(b.w_mm / 1000.0, 3), round(b.h_mm / 1000.0, 3),
            round(b.weight_kg, 2), b.orientation, p_txt, b.stop_index,
        ])

    num_fmts = {4: T.FMT_DEC3, 5: T.FMT_DEC3, 6: T.FMT_DEC3, 7: T.FMT_DEC3, 8: T.FMT_DEC3, 9: T.FMT_DEC3, 10: T.FMT_DEC2}
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=13):
        for ci, fmt in num_fmts.items():
            row[ci - 1].number_format = fmt

    T.set_column_widths(ws, [8, 7, 22, 9, 9, 9, 9, 9, 9, 11, 11, 13, 7])
    T.configure_print_landscape(ws, repeat_header_row=1)


def build_excel_bytes(
    payload: Mapping[str, Any],
    locale: str = "zh-CN",
    *,
    options: Optional[ExportOptions | Mapping[str, Any]] = None,
) -> bytes:
    """生成工业级 5-Sheet（full）或 2-Sheet（client）原生公式 Excel 字节流。"""
    model = build_report_model(payload, locale=locale, options=options)
    is_en = model.locale == "en-US"

    wb = Workbook()
    _sheet_overview(wb.active, model, is_en)
    _sheet_sku_manifest(wb.create_sheet(), model, is_en)
    if model.options.edition != "client":
        _sheet_steps(wb.create_sheet(), model, is_en)
        _sheet_pallets_safety(wb.create_sheet(), model, is_en)
        _sheet_placements_3d(wb.create_sheet(), model, is_en)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
