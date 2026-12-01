"""工业级 Excel / PDF 装柜作业指导书导出引擎单元测试。"""
from __future__ import annotations

import io
import re
import time

from openpyxl import load_workbook

from backend.api.export_report import build_loading_excel, build_loading_pdf


def _sample_payload(count: int = 12, with_pallets: bool = True) -> dict:
    placements = []
    skus = ["SKU-ALPHA", "SKU-BETA", "SKU-GAMMA"]
    for i in range(count):
        sku = skus[i % len(skus)]
        col = i % 6
        row = (i // 6) % 4
        layer = i // 24
        placements.append({
            "skuId": sku,
            "position": {"x": round(col * 0.8, 3), "y": round(row * 0.55, 3), "z": round(layer * 0.5, 3)},
            "dimensions": {"L": 0.78, "W": 0.52, "H": 0.48},
            "weightKg": 22.5 if i % 2 == 0 else 15.0,
            "orientation": "LWH",
            "palletId": f"PAL-{(i // 4) + 1}" if with_pallets else "",
            "stopIndex": 1 if i < count // 2 else 2,
            "loadingSequence": i + 1,
            "fragile": (i % 3 == 2),
            "upright": (i % 2 == 0),
        })
    pallets = [{"id": f"PAL-{k + 1}"} for k in range((count + 3) // 4)] if with_pallets else []
    return {
        "container": {
            "code": "40HQ",
            "usable": {"L": 12.032, "W": 2.352, "H": 2.698},
            "maxPayloadKg": 26500,
            "doorZoneLengthM": 1.2,
        },
        "placements": placements,
        "pallets": pallets,
        "metrics": {
            "collisions": 0,
            "violations": 0,
            "door_safety_factor": 1.85,
            "delivery_gate": {"verdict": "PASS"},
        },
    }


def _alias_payload() -> dict:
    """使用 containerSpec / boxes / summary 别名字段的兼容 payload。"""
    return {
        "containerSpec": {"type": "20GP", "intL": 5.898, "intW": 2.352, "intH": 2.393, "maxPayloadTons": 21.7},
        "boxes": [
            {"sku": "BOX-1", "x": 0.0, "y": 0.0, "z": 0.0, "l": 1.0, "w": 0.8, "h": 0.6, "weight": 30.0},
            {"sku": "BOX-2", "x": 1.0, "y": 0.0, "z": 0.0, "l": 1.0, "w": 0.8, "h": 0.6, "weight": 45.0, "pallet_id": "P1"},
        ],
        "summary": {"collisionCount": 0, "violationCount": 0},
    }


def test_excel_zh_sheets_and_consistency():
    payload = _sample_payload(count=12, with_pallets=True)
    raw = build_loading_excel(payload, locale="zh-CN")
    assert isinstance(raw, bytes) and len(raw) > 1000

    wb = load_workbook(io.BytesIO(raw))
    assert wb.sheetnames == ["总览与安全审计", "分步装柜作业表", "SKU 装柜汇总", "3D 坐标明细"]

    ws_sum = wb["总览与安全审计"]
    summary_map = {ws_sum.cell(r, 1).value: ws_sum.cell(r, 2).value for r in range(2, ws_sum.max_row + 1)}
    assert summary_map["总装入件数"] == 12
    assert summary_map["托盘数"] == 3

    ws_sku = wb["SKU 装柜汇总"]
    sku_qty_total = sum(ws_sku.cell(r, 6).value for r in range(2, ws_sku.max_row + 1))
    sku_wt_total = sum(ws_sku.cell(r, 7).value for r in range(2, ws_sku.max_row + 1))

    ws_3d = wb["3D 坐标明细"]
    detail_rows = ws_3d.max_row - 1
    detail_wt_total = sum(ws_3d.cell(r, 9).value for r in range(2, ws_3d.max_row + 1))

    assert detail_rows == 12
    assert sku_qty_total == detail_rows == summary_map["总装入件数"]
    assert abs(sku_wt_total - detail_wt_total) < 1e-4
    assert abs(summary_map["总重量 (kg)"] - detail_wt_total) < 1e-4


def test_excel_en_locale_and_alias_payload():
    raw = build_loading_excel(_alias_payload(), locale="en-US")
    wb = load_workbook(io.BytesIO(raw))
    assert wb.sheetnames == ["Summary & Safety", "Step-by-Step Waves", "SKU Summary", "3D Placements"]

    ws_sum = wb["Summary & Safety"]
    summary_map = {ws_sum.cell(r, 1).value: ws_sum.cell(r, 2).value for r in range(2, ws_sum.max_row + 1)}
    assert summary_map["Container Type"] == "20GP"
    assert summary_map["Total Boxes"] == 2
    assert summary_map["Total Weight (kg)"] == 75.0
    assert summary_map["Pallet Count"] == 1
    assert wb["3D Placements"].max_row - 1 == 2


def test_pdf_structure_multipage_and_bilingual():
    payload = _sample_payload(count=24, with_pallets=True)
    for loc in ("zh-CN", "en-US"):
        pdf_bytes = build_loading_pdf(payload, locale=loc)
        assert isinstance(pdf_bytes, bytes)
        assert pdf_bytes.startswith(b"%PDF-")
        assert len(pdf_bytes) > 10_000
        # PIL 保存多页 PDF 时每页都会生成一个 /Type /Page 对象
        page_hits = re.findall(rb"/Type\s*/Page\b", pdf_bytes)
        assert len(page_hits) >= 2


def test_pdf_500_boxes_performance():
    payload = _sample_payload(count=500, with_pallets=True)
    t0 = time.perf_counter()
    pdf_bytes = build_loading_pdf(payload, locale="zh-CN")
    elapsed = time.perf_counter() - t0
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 10_000
    assert elapsed < 3.0, f"500-box PDF generation too slow: {elapsed:.2f}s"


def test_empty_and_pallet_edge_cases():
    empty_payload = {"container": {"code": "40GP", "L": 12.0, "W": 2.35, "H": 2.39}, "placements": []}
    xlsx = build_loading_excel(empty_payload, locale="zh-CN")
    pdf = build_loading_pdf(empty_payload, locale="zh-CN")
    assert len(xlsx) > 500
    assert pdf.startswith(b"%PDF-")

    wb = load_workbook(io.BytesIO(xlsx))
    assert wb["3D 坐标明细"].max_row == 1

    pallet_only = _sample_payload(count=6, with_pallets=True)
    pallet_pdf = build_loading_pdf(pallet_only, locale="en-US")
    assert pallet_pdf.startswith(b"%PDF-")
