"""双语词典（zh-CN / en-US）与公/英制单位格式化模块。

用途：为共享报告模型与全矢量 PDF / Excel 渲染层提供统一的双语文案与度量衡换算。
输入：文案键、locale（zh-CN|en-US）、mm/kg/m³ 数值与单位制；输出：本地化文本。
调用方：report_model.py、pdf_diagrams.py、pdf_manifest_pages.py、pdf_pages.py、pdf_builder.py。
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

M_TO_FT, MM_TO_IN, KG_TO_LB, M3_TO_FT3 = 3.2808399, 1.0 / 25.4, 2.20462262, 35.3146667


def normalize_locale(locale: str | None) -> str:
    return "en-US" if (locale and str(locale).strip().lower().startswith("en")) else "zh-CN"


# 格式：key -> (zh-CN, en-US)
_BI: Dict[str, Tuple[str, str]] = {
    "doc_title": ("集装箱装柜作业指导书", "CONTAINER LOADING WORK ORDER"),
    "doc_subtitle": ("3D-AICIVS 智能装载规划与安全签发单", "3D-AICIVS Smart Loading Plan & Safety Release"),
    "manifest_title": ("集装箱装柜作业指导书 · 货柜清单", "CONTAINER LOADING WORK ORDER · CONTAINER MANIFEST"),
    "manifest_subtitle": (
        "智能装载规划与单证核验主清单 · 生成时间: {ts} · 单位: {unit}",
        "Smart Loading Plan & Manifest · Generated: {ts} · Units: {unit}",
    ),
    "unit_metric": ("公制 (mm/kg/m³)", "Metric (mm/kg/m³)"),
    "unit_imperial": ("英制 (in/lb/ft³)", "Imperial (in/lb/ft³)"),
    "edition_full": ("完整作业版", "FULL OPS"),
    "edition_client": ("客户精简版", "CLIENT"),
    "order_no": ("订单号", "Order No."),
    "container_no": ("柜号", "Container No."),
    "customer": ("客户", "Customer"),
    "remark": ("备注", "Remark"),
    "container_spec": ("柜型规格", "Container"),
    "fleet_scale": ("方案规模", "Fleet Plan"),
    "fleet_single": ("共 1 柜（1×{code}）", "1 Container (1×{code})"),
    "fleet_multi": ("共 {n} 柜：{mix}", "{n} Containers: {mix}"),
    "total_boxes_lbl": ("总箱数", "Total Boxes"),
    "total_weight_lbl": ("总毛重", "Gross Weight"),
    "avg_util_lbl": ("平均空间利用率", "Avg Vol Util."),
    "est_cost_lbl": ("预估总运费", "Est. Freight"),
    "status_PASS": ("PASS 合规放行", "PASS RELEASE"),
    "status_CHECK": ("CHECK 复核放行", "CHECK REVIEW"),
    "status_FAIL": ("FAIL 禁止放行", "FAIL HOLD"),
    "status_short_PASS": ("✓ PASS", "✓ PASS"),
    "status_short_CHECK": ("▲ CHECK", "▲ CHECK"),
    "status_short_FAIL": ("✕ FAIL", "✕ FAIL"),
    "sec_container_schedule": ("一、货柜清单 (Container Schedule)", "1. Container Schedule"),
    "sec_master_manifest": ("二、全单 SKU 装柜汇总表 (Master Cargo Manifest)", "2. Master Cargo Manifest"),
    "sec_master_cont": ("二、全单 SKU 装柜汇总表（续）", "2. Master Cargo Manifest (Cont.)"),
    "schedule_badge": ("共 {n} 柜 · {v} 违规", "{n} Cntr(s) · {v} Viol."),
    "sku_badge": ("共 {n} SKU · 缺口 {s} 件", "{n} SKUs · {s} Short"),
    "col_cntr_seq": ("柜序", "Cntr #"),
    "col_cntr_type": ("柜型", "Type"),
    "col_cntr_seal": ("柜号 / 铅封号", "Cntr / Seal No."),
    "col_dims_int": ("内径净空", "Internal Dims"),
    "col_boxes": ("装箱数", "Boxes"),
    "col_wt_util": ("毛重 / 载重率", "Gross Wt / Util"),
    "col_vol_util": ("空间利用率", "Vol Util."),
    "col_cog_xy": ("重心偏移(X/Y)", "CoG ΔX/ΔY"),
    "col_safety": ("安全门禁", "Safety"),
    "col_plt_stops": ("托盘/站次", "Plt/Stops"),
    "col_containers": ("所属柜号", "Containers"),
    "col_wt_vol": ("总重 / 体积%", "Wt / Vol%"),
    "cntr_overview_title": ("柜 {label} · {code} 装柜总览与安全签发单", "Container {label} · {code} Overview & Safety Release"),
    "single_overview_title": ("{code} 装柜总览与安全签发单", "{code} Loading Overview & Safety Release"),
    "triptych_title": ("矢量正交工程三视图", "Vector Orthographic Engineering Views"),
    "sign_title": ("月台现场手写签收栏", "Dock Handover Sign-Off"),
    "kpi_vol": ("空间利用率", "Volume Util."),
    "kpi_wt": ("载重利用率", "Weight Util."),
    "kpi_boxes": ("实装件数 / 总重", "Placed / Gross Wt"),
    "kpi_cog": ("重心偏移 (X / Y)", "CoG Offset (X / Y)"),
    "kpi_door": ("门区安全 / 门距", "Door SF / Gap"),
    "view_top": ("俯视图 TOP (X-Y)", "TOP VIEW (X-Y)"),
    "view_side": ("侧视图 SIDE (X-Z)", "SIDE VIEW (X-Z)"),
    "view_rear": ("门区后视 REAR (Y-Z)", "REAR DOOR (Y-Z)"),
    "view_iso": ("3D 等距轴测分步视图", "3D ISOMETRIC STEP VIEW"),
    "front_label": ("柜头 Front", "Front"),
    "door_label": ("箱门 Door", "Door"),
    "audit_title": ("合规审计结论", "Compliance Audit"),
    "audit_ok": ("碰撞 0 · 违规 0 · 物理与业务约束全项通过，准予装柜。", "0 collisions · 0 violations · All physical & business rules passed."),
    "audit_summary": ("碰撞: {collisions} | 违规: {violations} | 告警: {alerts} | 托盘: {pallets}", "Collisions: {collisions} | Violations: {violations} | Alerts: {alerts} | Pallets: {pallets}"),
    "sign_loader": ("装柜员", "Loader"),
    "sign_inspector": ("监装员", "Inspector"),
    "sign_seal": ("铅封号", "Seal No."),
    "sign_date": ("日期", "Date"),
    "p2_title": ("SKU 颜色纹理图例与装柜总清单", "SKU Legend (Color + Pattern) & Loading Manifest"),
    "col_swatch": ("图例", "Swatch"),
    "col_code": ("编号", "Code"),
    "col_sku": ("SKU 名称", "SKU"),
    "col_dim": ("外尺寸", "Dimensions"),
    "col_uwt": ("单重", "Unit Wt"),
    "col_const": ("摆放约束", "Constraints"),
    "col_req": ("应装", "Req"),
    "col_placed": ("实装", "Placed"),
    "col_short": ("缺口", "Short"),
    "col_twt": ("总重", "Total Wt"),
    "col_vshare": ("体积占比", "Vol %"),
    "row_total": ("合计", "TOTAL"),
    "tag_fragile": ("易碎", "Fragile"),
    "tag_upright": ("竖放", "Upright"),
    "tag_heavy": ("重货", "Heavy"),
    "tag_std": ("标准", "Std"),
    "step_title": ("柜 {label} · 分步装柜作业 · 第 {step}/{total} 步", "{label} · Step-by-Step Loading · Step {step}/{total}"),
    "step_x_range": ("X 纵深: {x0} ~ {x1}", "X Depth: {x0} ~ {x1}"),
    "step_subtotal": ("本步 {count} 件 · {weight}", "{count} boxes · {weight}"),
    "step_tbl_title": ("本步作业指令表", "Step Instruction Table"),
    "step_check_box": ("□ 本步现场已核对无误", "[ ] Step verified on dock"),
    "col_orient": ("主朝向", "Orient"),
    "col_qty": ("件数", "Qty"),
    "notes_title": ("现场注意事项", "Field Notes"),
    "note_heavy": ("含重货（≥25kg/件），务必底层贴地摆放，防止压溃下层。", "Heavy cargo (>=25kg): place on container floor first."),
    "note_fragile": ("含易碎件，严禁重压，优先置于顶层并做好缓冲。", "Fragile cargo: top layer only, do not stack heavy load on top."),
    "note_upright": ("含竖放件，保持箭头朝上，禁止侧放或倒置。", "Upright only: keep arrows up, no tipping or inversion."),
    "note_door": ("靠近箱门区域，逐层降台阶防滑落，封门前加装挡板/绑带。", "Door zone: step down height to prevent fall-out; brace & strap."),
    "note_default": ("紧贴箱壁与前排货墙，底部找平、错缝互锁码放。", "Keep tight against walls and prior wall; interlock layers."),
    "app_title": ("柜 {label} · 重心轴荷、托盘与安全告警明细", "{label} · Axle Load, Pallets & Safety Alerts"),
    "axle_title": ("重心位置与前后轴荷分布", "Center of Gravity & Axle Load"),
    "axle_front": ("前轴载荷", "Front Axle"),
    "axle_rear": ("后轴载荷", "Rear Axle"),
    "alerts_title": ("安全告警与多站清单", "Safety Alerts & Stops"),
    "stops_title": ("多站卸货顺序区间", "Multi-Stop Zones"),
    "no_alerts": ("无安全告警", "No safety alerts"),
    "pallets_title": ("托盘装柜明细", "Pallet Breakdown"),
    "col_pallet": ("托盘号", "Pallet ID"),
    "col_pos": ("位置 (X, Y)", "Pos (X, Y)"),
    "col_skus": ("包含 SKU", "SKUs"),
    "no_pallets": ("本次方案无托盘化货物", "No palletized cargo in this plan"),
    "alert_collision": ("检测到 {n} 处箱体碰撞，禁止直接装柜。", "{n} box collision(s) detected — loading blocked."),
    "alert_violation": ("检测到 {n} 项硬约束违规，需复核修正。", "{n} hard constraint violation(s) detected."),
    "alert_shortage": ("存在 {n} 件未装缺口，请核对订单履行率。", "{n} box(es) unplaced — verify order fulfillment."),
    "alert_cog_x": ("纵向重心偏移 {v:+.1f}%（超 ±15% 警戒线）。", "Longitudinal CoG offset {v:+.1f}% exceeds +/-15%."),
    "alert_cog_y": ("横向重心偏移 {v:+.1f}%（超 ±8% 警戒线）。", "Lateral CoG offset {v:+.1f}% exceeds +/-8%."),
    "alert_door_sf": ("门区安全系数 SF={v:.2f} 偏低，须加强封门防倾覆。", "Low door safety factor SF={v:.2f} — reinforce bracing."),
    "manifest_breadcrumb": ("货柜清单", "Container Manifest"),
    "overview_breadcrumb": ("柜 {label} ({code}) 总览", "{label} ({code}) Overview"),
    "step_breadcrumb": ("柜 {label} · 第 {step}/{total} 步", "{label} · Step {step}/{total}"),
    "appendix_breadcrumb": ("柜 {label} · 托盘与告警", "{label} · Pallets & Alerts"),
    "page_footer": ("第 {page} / {total} 页 · 3D-AICIVS", "Page {page} / {total} · 3D-AICIVS"),
}


def tr(key: str, locale: str = "zh-CN", **kwargs: Any) -> str:
    """按 locale 获取双语文案并格式化占位符。"""
    pair = _BI.get(key)
    tpl = pair[1 if normalize_locale(locale) == "en-US" else 0] if pair else key
    return tpl.format(**kwargs) if kwargs else tpl


def fmt_len_m(mm: float, unit: str = "metric") -> str:
    return f"{(mm / 1000.0) * M_TO_FT:.2f} ft" if unit == "imperial" else f"{mm / 1000.0:.2f} m"


def fmt_axis_tick(mm: float, unit: str = "metric") -> str:
    return f"{(mm / 1000.0) * M_TO_FT:.1f}ft" if unit == "imperial" else f"{mm / 1000.0:.1f}m"


def fmt_dim(l_mm: float, w_mm: float, h_mm: float, unit: str = "metric") -> str:
    if unit == "imperial":
        return f"{l_mm * MM_TO_IN:.1f}×{w_mm * MM_TO_IN:.1f}×{h_mm * MM_TO_IN:.1f} in"
    return f"{l_mm:.0f}×{w_mm:.0f}×{h_mm:.0f} mm"


def fmt_internal_dims(l_mm: float, w_mm: float, h_mm: float, unit: str = "metric") -> str:
    if unit == "imperial":
        return f"{(l_mm / 1000.0) * M_TO_FT:.2f}×{(w_mm / 1000.0) * M_TO_FT:.2f}×{(h_mm / 1000.0) * M_TO_FT:.2f} ft"
    return f"{l_mm / 1000.0:.2f}×{w_mm / 1000.0:.2f}×{h_mm / 1000.0:.2f} m"


def fmt_weight(kg: float, unit: str = "metric") -> str:
    return f"{kg * KG_TO_LB:,.1f} lb" if unit == "imperial" else f"{kg:,.1f} kg"


def fmt_vol(vol_m3: float, unit: str = "metric") -> str:
    return f"{vol_m3 * M3_TO_FT3:.1f} ft³" if unit == "imperial" else f"{vol_m3:.2f} m³"
