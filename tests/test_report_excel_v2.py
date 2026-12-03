"""工业级 5-Sheet 原生公式 Excel 导出与端到端性能单元测试（Phase 2）。"""
from __future__ import annotations

import io
import time
from typing import Any, Dict, List

from openpyxl import load_workbook

from backend.api.export import ExportOptions
from backend.api.export_report import build_loading_excel, build_loading_pdf


def _make_payload(count: int = 120, *, with_pallets: bool = True) -> Dict[str, Any]:
    nx, ny, nz = (25, 10, 8) if count > 500 else (10, 6, 4)
    dx, dy, dz = 11.5 / nx, 2.30 / ny, 2.50 / nz
    boxes: List[Dict[str, Any]] = []
    for idx in range(count):
        ix = idx % nx
        iy = (idx // nx) % ny
        iz = (idx // (nx * ny)) % nz
        sku_num = (idx % 8) + 1
        item: Dict[str, Any] = {
            "skuId": f"SKU-{sku_num:02d}",
            "position": {"x": ix * dx, "y": iy * dy, "z": iz * dz},
            "dimensions": {"L": dx - 0.01, "W": dy - 0.01, "H": dz - 0.01},
            "weightKg": 12.0 + (sku_num % 3) * 5.0,
            "orientation": "LWH",
            "fragile": sku_num == 2,
            "upright": sku_num == 4,
            "loadingSequence": idx + 1,
        }
        if with_pallets:
            item["palletId"] = f"PLT-{(ix // 4) + 1:02d}"
        boxes.append(item)
    return {
        "container": {"code": "40HQ", "L": 12.032, "W": 2.352, "H": 2.698, "maxPayloadKg": 26500.0, "doorZoneLengthM": 1.2},
        "placements": boxes,
        "metrics": {"collisions": 0, "violations": 0, "doorSafetyFactor": 1.75, "delivery_gate": {"verdict": "PASS"}},
    }


def test_excel_5_sheets_full_and_2_sheets_client() -> None:
    payload = _make_payload(60, with_pallets=True)
    full_wb = load_workbook(io.BytesIO(build_loading_excel(payload, locale="zh-CN", options=ExportOptions(edition="full"))))
    assert full_wb.sheetnames == ["总览与安全签发", "SKU 装柜总清单", "分步装柜作业表", "托盘与安全明细", "3D 坐标明细"]

    client_wb = load_workbook(io.BytesIO(build_loading_excel(payload, locale="zh-CN", options=ExportOptions(edition="client"))))
    assert client_wb.sheetnames == ["总览与安全签发", "SKU 装柜总清单"]

    en_client = load_workbook(io.BytesIO(build_loading_excel(payload, locale="en-US", options={"edition": "client"})))
    assert en_client.sheetnames == ["Overview & Safety", "SKU Packing List"]


def test_sku_sheet_native_formulas_and_totals() -> None:
    payload = _make_payload(40, with_pallets=False)
    wb = load_workbook(io.BytesIO(build_loading_excel(payload, locale="zh-CN")))
    ws = wb["SKU 装柜总清单"]
    assert ws.freeze_panes == "A2"
    assert ws.max_row >= 3

    # 数据行：缺口(H=8)、总重(I=9)、总体积(J=10)、体积占比(K=11)、状态(L=12) 全为原生公式
    for r in range(2, ws.max_row):
        for col in (8, 9, 10, 11, 12):
            cell = ws.cell(r, col)
            assert cell.data_type == "f", f"Row {r} Col {col} expected formula, got {cell.data_type}: {cell.value!r}"
        assert str(ws.cell(r, 8).value).startswith("=MAX(0,")
        assert str(ws.cell(r, 9).value).startswith("=D")
        assert str(ws.cell(r, 12).value).startswith("=IF(H")

    # 底部合计行：F..L（6..12）全为原生公式（SUM / IF）
    tr_idx = ws.max_row
    for col in (6, 7, 8, 9, 10, 11, 12):
        cell = ws.cell(tr_idx, col)
        assert cell.data_type == "f", f"Total col {col} expected formula, got {cell.data_type}: {cell.value!r}"
    assert str(ws.cell(tr_idx, 7).value).startswith("=SUM(")


def test_formula_injection_defense_in_remark_and_sku() -> None:
    payload = _make_payload(8, with_pallets=False)
    payload["placements"][0]["skuId"] = '=CMD|" /C calc"!A0'
    evil_remark = '=HYPERLINK("http://evil","x")'
    opts = ExportOptions(order_no="=1+1", customer="+EVIL", remark=evil_remark)
    wb = load_workbook(io.BytesIO(build_loading_excel(payload, locale="zh-CN", options=opts)))

    ws1 = wb["总览与安全签发"]
    remark_cell = ws1["F4"]
    assert remark_cell.data_type != "f", f"Formula injection not neutralized: {remark_cell.value!r}"
    assert "HYPERLINK" in str(remark_cell.value)
    assert ws1["B3"].data_type != "f"
    assert ws1["B4"].data_type != "f"

    ws2 = wb["SKU 装柜总清单"]
    for r in range(2, ws2.max_row):
        assert ws2.cell(r, 2).data_type != "f"


def test_overview_embeds_triptych_image() -> None:
    payload = _make_payload(48, with_pallets=True)
    wb = load_workbook(io.BytesIO(build_loading_excel(payload, locale="zh-CN")))
    ws1 = wb["总览与安全签发"]
    assert len(ws1._images) >= 1, "Sheet 1 must embed at least 1 engineering triptych image"


def test_2000_boxes_pdf_and_excel_total_under_3s() -> None:
    payload = _make_payload(2000, with_pallets=True)
    assert len(payload["placements"]) == 2000

    t0 = time.perf_counter()
    pdf_bytes = build_loading_pdf(payload, locale="zh-CN", options=ExportOptions(edition="full", dpi=150))
    xlsx_bytes = build_loading_excel(payload, locale="zh-CN", options=ExportOptions(edition="full", dpi=150))
    elapsed = time.perf_counter() - t0

    assert pdf_bytes.startswith(b"%PDF-") and len(pdf_bytes) > 50_000
    assert len(xlsx_bytes) > 20_000
    assert elapsed <= 3.0, f"2,000-box PDF + Excel total too slow: {elapsed:.2f}s"
