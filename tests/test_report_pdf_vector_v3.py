"""Carbon 全矢量装柜作业指导书 v3.0 自动化验收测试（9 项硬门禁全覆盖）。"""
from __future__ import annotations

import time
from typing import Any, Dict, List

import fitz
import pytest

from backend.api.export import ExportOptions, build_report_model, render_overview_triptych_png
from backend.api.export_report import build_loading_excel, build_loading_pdf


def _single_payload(count: int = 120, *, n_skus: int = 8, code: str = "40HQ") -> Dict[str, Any]:
    nx, ny, nz = (25, 10, 8) if count > 500 else (10, 6, 5)
    L, W, H = (5.898, 2.352, 2.393) if code == "20GP" else (12.032, 2.352, 2.698)
    dx, dy, dz = (L - 0.3) / nx, (W - 0.05) / ny, (H - 0.15) / nz
    boxes: List[Dict[str, Any]] = []
    for i in range(count):
        ix, iy, iz = i % nx, (i // nx) % ny, (i // (nx * ny)) % nz
        s_num = (i % n_skus) + 1
        boxes.append({
            "skuId": f"SKU-{s_num:02d}",
            "position": {"x": ix * dx, "y": iy * dy, "z": iz * dz},
            "dimensions": {"L": dx - 0.01, "W": dy - 0.01, "H": dz - 0.01},
            "weightKg": 12.0 + (s_num % 4) * 5.0,
            "orientation": "LWH",
            "fragile": s_num == 2,
            "upright": s_num == 3,
        })
    return {
        "container": {"code": code, "L": L, "W": W, "H": H, "maxPayloadKg": 26500.0, "doorZoneLengthM": 1.2},
        "placements": boxes,
        "metrics": {"collisions": 0, "violations": 0, "doorSafetyFactor": 1.75},
    }


def _multi_payload(per_cntr: int = 80) -> Dict[str, Any]:
    return {
        "orderId": "SO-MULTI-2026",
        "summary": {"byType": {"40HQ": 2, "20GP": 1}, "totalCost": 8200, "currency": "USD"},
        "containers": [
            {"index": 1, **_single_payload(per_cntr, n_skus=6, code="40HQ")},
            {"index": 2, **_single_payload(per_cntr, n_skus=6, code="40HQ")},
            {"index": 3, **_single_payload(max(20, per_cntr // 2), n_skus=4, code="20GP")},
        ],
        "unplaced": [{"sku": "SKU-01", "shortage": 3}],
    }


def _rgb_close(c1: tuple[float, ...], c2: tuple[float, float, float], tol: float = 0.03) -> bool:
    return len(c1) >= 3 and all(abs(c1[i] - c2[i]) <= tol for i in range(3))


def test_gate1_2_3_vector_only_text_and_drawings() -> None:
    opts = ExportOptions(order_no="SO-VEC-001", customer="ACME", edition="full")
    pdf = build_loading_pdf(_single_payload(150, n_skus=6), locale="zh-CN", options=opts)
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        assert len(doc) >= 4
        # 门禁 1: 0 位图整页/图片
        for page in doc:
            assert len(page.get_images(full=True)) == 0
        # 门禁 2: 真文本可提取 & 无重影粗体
        p1_txt = doc[0].get_text("text")
        assert len(p1_txt.strip()) > 200
        for kw in ("SO-VEC-001", "40HQ", "SKU-01", "SKU-06", "PASS"):
            assert kw in p1_txt
        assert p1_txt.count("集装箱装柜作业指导书 · 货柜清单") == 1  # 主标题仅出现 1 次（无重影双写）
        step_txt = doc[2].get_text("text")
        assert len(step_txt.strip()) > 150
        # 门禁 3: 矢量路径数
        assert len(doc[0].get_drawings()) >= 20
        assert len(doc[2].get_drawings()) >= 50


def test_gate4_manifest_page1_single_and_multi_container() -> None:
    # 单柜
    single_pdf = build_loading_pdf(_single_payload(90, n_skus=5), locale="zh-CN")
    with fitz.open(stream=single_pdf, filetype="pdf") as doc:
        p1 = doc[0].get_text("text")
        for kw in ("货柜清单", "1×40HQ", "#C01", "#01"):
            assert kw in p1
    # 多柜 (2×40HQ + 1×20GP + 缺口 3)
    multi_pdf = build_loading_pdf(_multi_payload(60), locale="zh-CN", options=ExportOptions(edition="full"))
    with fitz.open(stream=multi_pdf, filetype="pdf") as doc:
        p1 = doc[0].get_text("text")
        for kw in ("3", "2×40HQ", "1×20GP", "#C01", "#C02", "#C03"):
            assert kw in p1
        full_txt = "\n".join(p.get_text("text") for p in doc[1:])
        for cid in ("#C01", "#C02", "#C03"):
            assert cid in full_txt


def test_gate5_45_skus_auto_pagination_zero_drop() -> None:
    pdf = build_loading_pdf(_single_payload(180, n_skus=45), locale="zh-CN", options=ExportOptions(edition="client"))
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        assert len(doc) >= 3  # Page 1 + 至少 1 续页 + 总览页
        manifest_txt = "\n".join(doc[i].get_text("text") for i in range(len(doc) - 1))
        for i in range(1, 46):
            assert f"#{i:02d}" in manifest_txt, f"Missing SKU #{i:02d}"
        assert "合计" in manifest_txt and "TOTAL" in manifest_txt


@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
@pytest.mark.parametrize("unit", ["metric", "imperial"])
def test_gate6_bilingual_units_and_subset_font(locale: str, unit: str) -> None:
    opts = ExportOptions(order_no="SO-BI-99", edition="client", unit_system=unit)
    pdf = build_loading_pdf(_single_payload(60), locale=locale, options=opts)
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        txt = doc[0].get_text("text")
        assert ("CONTAINER MANIFEST" if locale == "en-US" else "货柜清单") in txt
        fonts = doc[0].get_fonts()
        assert any("+" in str(f[3]) for f in fonts), f"Expected subset embedded font, got {fonts}"


def test_gate7_frontend_aligned_light_palette() -> None:
    pdf = build_loading_pdf(_single_payload(60), locale="zh-CN", options=ExportOptions(edition="client"))
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        fills = [tuple(d["fill"]) for d in doc[0].get_drawings() if d.get("fill")]
        light_tokens = [(0.973, 0.980, 0.988), (0.945, 0.961, 0.976), (0.937, 0.965, 1.0), (0.145, 0.388, 0.922)]
        assert any(any(_rgb_close(f, t) for t in light_tokens) for f in fills)
        legacy_navy = (0.075, 0.192, 0.361)  # #13315C
        assert not any(_rgb_close(f, legacy_navy, tol=0.02) for f in fills)


def test_gate8_performance_2000_single_and_3000_fleet() -> None:
    t0 = time.perf_counter()
    pdf_2k = build_loading_pdf(_single_payload(2000, n_skus=12), locale="zh-CN", options=ExportOptions(edition="full"))
    dt_2k = time.perf_counter() - t0
    assert pdf_2k.startswith(b"%PDF-") and len(pdf_2k) <= 900_000
    assert dt_2k <= 1.5, f"2000-box vector PDF too slow: {dt_2k:.2f}s"

    t1 = time.perf_counter()
    pdf_3k = build_loading_pdf(_multi_payload(1200), locale="zh-CN", options=ExportOptions(edition="full"))
    dt_3k = time.perf_counter() - t1
    assert pdf_3k.startswith(b"%PDF-")
    assert dt_3k <= 2.5, f"3-container 3000-box vector PDF too slow: {dt_3k:.2f}s"


def test_gate9_backward_compat_empty_and_triptych() -> None:
    empty = {"container": {"code": "40HQ", "L": 12.032, "W": 2.352, "H": 2.698}, "placements": []}
    assert build_loading_pdf(empty, locale="zh-CN").startswith(b"%PDF-")
    assert len(build_loading_excel(empty, locale="zh-CN")) > 500
    png = render_overview_triptych_png(build_report_model(_single_payload(80)), width=1080, height=340)
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 5_000
