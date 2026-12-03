"""双语词典（zh-CN / en-US）与公/英制单位格式化模块。

用途：为共享报告模型与 PDF/Excel 渲染层提供统一的双语文案与度量衡换算。
输入：文案键、locale（zh-CN|en-US）、mm/kg/m³ 数值与单位制；输出：本地化文本。
调用方：report_model.py、pdf_diagrams.py、pdf_pages.py、pdf_builder.py。
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

M_TO_FT, MM_TO_IN, KG_TO_LB, M3_TO_FT3 = 3.2808399, 1.0 / 25.4, 2.20462262, 35.3146667


def normalize_locale(locale: str | None) -> str:
    return "en-US" if (locale and str(locale).strip().lower().startswith("en")) else "zh-CN"


# 格式：key -> (zh-CN, en-US)
_BI: Dict[str, Tuple[str, str]] = {
    "doc_title": ("集装箱装柜作业指导书", "CONTAINER LOADING WORK ORDER"),
    "doc_subtitle": ("3D-AICIVS 工业级装柜方案与安全签发单", "3D-AICIVS Industrial Loading Plan & Safety Release"),
    "edition_full": ("完整作业版", "FULL OPS EDITION"),
    "edition_client": ("客户精简版", "CLIENT EDITION"),
    "order_no": ("订单号", "Order No."),
    "container_no": ("柜号", "Container No."),
    "customer": ("客户", "Customer"),
    "remark": ("备注", "Remark"),
    "container_spec": ("柜型规格", "Container"),
    "status_PASS": ("PASS 合规放行", "PASS RELEASE"),
    "status_CHECK": ("CHECK 复核放行", "CHECK REVIEW"),
    "status_FAIL": ("FAIL 禁止放行", "FAIL HOLD"),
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
    "audit_title": ("合规审计摘要", "Compliance Audit Summary"),
    "audit_ok": ("碰撞 0 · 违规 0 · 物理与业务约束全项通过，允许按序装柜。", "0 collisions · 0 violations · All physical & business rules passed."),
    "audit_summary": ("碰撞: {collisions} | 违规: {violations} | 告警: {alerts} | 托盘: {pallets}", "Collisions: {collisions} | Violations: {violations} | Alerts: {alerts} | Pallets: {pallets}"),
    "sign_loader": ("装柜员签字", "Loader Sign"),
    "sign_inspector": ("监装员签字", "Inspector Sign"),
    "sign_seal": ("铅封号", "Seal No."),
    "sign_date": ("日期", "Date"),
    "p2_title": ("SKU 颜色纹理图例与装柜总清单", "SKU Legend (Color + Pattern) & Loading Manifest"),
    "col_swatch": ("图例", "Legend"),
    "col_code": ("编号", "Code"),
    "col_sku": ("SKU 名称", "SKU"),
    "col_dim": ("外尺寸", "Dimensions"),
    "col_uwt": ("单重", "Unit Wt"),
    "col_const": ("约束标签", "Constraints"),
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
    "step_title": ("分步装柜作业页 · 第 {step}/{total} 步", "Step-by-Step Loading · Step {step}/{total}"),
    "step_x_range": ("X 纵深区间: {x0} ~ {x1}", "X Depth: {x0} ~ {x1}"),
    "step_subtotal": ("本步 {count} 件 · {weight}", "{count} boxes · {weight}"),
    "step_tbl_title": ("本步作业指令表", "Step Instruction Table"),
    "col_orient": ("主朝向", "Orient"),
    "col_qty": ("件数", "Qty"),
    "notes_title": ("现场注意事项", "Field Notes"),
    "note_heavy": ("含重货（≥25kg/件），务必底层贴地摆放，防止压溃下层。", "Heavy cargo (>=25kg): place on container floor first."),
    "note_fragile": ("含易碎件，严禁重压，优先置于顶层并做好缓冲。", "Fragile cargo: top layer only, do not stack heavy load on top."),
    "note_upright": ("含竖放件，保持箭头朝上，禁止侧放或倒置。", "Upright only: keep arrows up, no tipping or inversion."),
    "note_door": ("靠近箱门区域，逐层降台阶防滑落，封门前加装挡板/绑带。", "Door zone: step down height to prevent fall-out; brace & strap."),
    "note_default": ("紧贴箱壁与前排货墙，底部找平、错缝互锁码放。", "Keep tight against walls and prior wall; interlock layers."),
    "app_title": ("重心轴荷分布与托盘 / 告警明细", "CoG / Axle Load Distribution & Pallets / Alerts"),
    "axle_title": ("重心位置与前后轴荷分布", "Center of Gravity & Axle Load"),
    "axle_front": ("前轴载荷", "Front Axle"),
    "axle_rear": ("后轴载荷", "Rear Axle"),
    "alerts_title": ("安全告警清单", "Safety Alerts"),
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


def fmt_weight(kg: float, unit: str = "metric") -> str:
    return f"{kg * KG_TO_LB:,.1f} lb" if unit == "imperial" else f"{kg:,.1f} kg"


def fmt_vol(vol_m3: float, unit: str = "metric") -> str:
    return f"{vol_m3 * M3_TO_FT3:.1f} ft³" if unit == "imperial" else f"{vol_m3:.2f} m³"
