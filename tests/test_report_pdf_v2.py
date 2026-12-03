"""工业级导出报告 Phase 1（共享模型 + 瑞士工业风多页 PDF）单元测试。"""
from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest

from backend.api.export import (
    ExportOptions,
    build_pdf_bytes,
    build_pdf_pages,
    build_report_model,
    render_overview_triptych_png,
    safe_excel_text,
)


def _make_payload(
    count: int = 300,
    *,
    with_pallets: bool = False,
    with_alerts: bool = False,
    with_seq: bool = False,
) -> Dict[str, Any]:
    """构造均匀分布全柜的装柜 payload（单位：米 / kg）。"""
    nx, ny, nz = (25, 10, 8) if count > 500 else (10, 6, 5)
    dx, dy, dz = 11.5 / nx, 2.30 / ny, 2.50 / nz
    boxes: List[Dict[str, Any]] = []
    for idx in range(count):
        ix = idx % nx
        iy = (idx // nx) % ny
        iz = (idx // (nx * ny)) % nz
        sku_num = (idx % 12) + 1
        item: Dict[str, Any] = {
            "skuId": f"SKU-{sku_num:02d}",
            "position": {"x": ix * dx, "y": iy * dy, "z": iz * dz},
            "dimensions": {"L": dx - 0.01, "W": dy - 0.01, "H": dz - 0.01},
            "weightKg": 10.0 + (sku_num % 4) * 4.0,
            "orientation": "LWH",
            "fragile": sku_num == 3,
            "upright": sku_num == 5,
        }
        if with_pallets:
            item["palletId"] = f"PLT-{(ix // 3) + 1:02d}"
        if with_seq:
            item["loadingSequence"] = idx + 1
        boxes.append(item)
    return {
        "container": {"code": "40HQ", "L": 12.032, "W": 2.352, "H": 2.698, "maxPayloadKg": 26500.0, "doorZoneLengthM": 1.2},
        "placements": boxes,
        "metrics": {"collisions": 1 if with_alerts else 0, "violations": 0, "doorSafetyFactor": 1.1 if with_alerts else 1.65},
    }


def test_safe_excel_text_sanitization() -> None:
    assert safe_excel_text("=SUM(A1:A5)") == "'=SUM(A1:A5)"
    assert safe_excel_text("+1234") == "'+1234"
    assert safe_excel_text("@cmd") == "'@cmd"
    assert safe_excel_text("-100") == "'-100"
    assert safe_excel_text("ORD\x00-\x1f100\nOK") == "ORD-100 OK"
    assert safe_excel_text("NORMAL-01") == "NORMAL-01"


@pytest.mark.parametrize("with_seq", [False, True])
def test_steps_partition_exact_and_disjoint(with_seq: bool) -> None:
    model = build_report_model(_make_payload(300, with_seq=with_seq), locale="zh-CN")
    assert 3 <= len(model.steps) <= 8
    seen: set[int] = set()
    for st in model.steps:
        idx_set = set(st.box_indices)
        assert len(idx_set) == len(st.box_indices)
        assert seen.isdisjoint(idx_set)
        seen.update(idx_set)
        assert st.notes
    assert seen == set(range(len(model.boxes)))


def test_full_vs_client_edition_and_blank_metadata() -> None:
    payload = _make_payload(300)
    model_full = build_report_model(payload, options=ExportOptions(edition="full"))
    model_client = build_report_model(payload, options=ExportOptions(edition="client"))
    assert model_client.metrics.status == "PASS"
    assert len(build_pdf_pages(model_client)) == 2
    assert len(build_pdf_pages(model_full)) == 2 + len(model_full.steps)

    pdf_bytes = build_pdf_bytes(payload, locale="zh-CN", options=ExportOptions())
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 20_000


@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
@pytest.mark.parametrize("unit_system", ["metric", "imperial"])
def test_locale_and_unit_combinations(locale: str, unit_system: str) -> None:
    opts = ExportOptions(order_no="SO-2026-001", container_no="MSCU1234567", customer="ACME", edition="client", unit_system=unit_system)
    data = build_pdf_bytes(_make_payload(120), locale=locale, options=opts)
    assert data.startswith(b"%PDF-")
    assert len(data) > 15_000


def test_triptych_png_valid_header() -> None:
    png = render_overview_triptych_png(build_report_model(_make_payload(180)), width=1200, height=420)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png) > 5_000


def test_appendix_triggered_by_pallets_or_alerts() -> None:
    m_pal = build_report_model(_make_payload(120, with_pallets=True), options=ExportOptions(edition="client"))
    assert len(m_pal.pallets) > 0 and len(build_pdf_pages(m_pal)) == 3
    m_al = build_report_model(_make_payload(120, with_alerts=True), options=ExportOptions(edition="client"))
    assert m_al.metrics.status == "FAIL" and len(m_al.metrics.alerts) >= 1 and len(build_pdf_pages(m_al)) == 3


def test_performance_2000_boxes_under_3s() -> None:
    payload = _make_payload(2000)
    assert len(payload["placements"]) == 2000
    t0 = time.perf_counter()
    pdf_bytes = build_pdf_bytes(payload, locale="zh-CN", options=ExportOptions(edition="full", dpi=150))
    elapsed = time.perf_counter() - t0
    assert pdf_bytes.startswith(b"%PDF-") and len(pdf_bytes) > 50_000
    assert elapsed <= 3.0, f"2000-box PDF generation too slow: {elapsed:.2f}s"
