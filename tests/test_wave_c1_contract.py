"""Opus 5.5 全站组件整改 Wave C1（顶栏单行瘦身 + 底栏重组 + 设计令牌统一）契约测试。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
SRC = ROOT / "frontend" / "src"
TOKENS_CSS = SRC / "styles" / "designTokens.css"
ORDER_PLANNER_JS = SRC / "orderPlanner.js"

PRESERVED_IDS = [
    "btn-toggle-left", "btn-export-delivery-menu", "btn-export-excel-report",
    "btn-export-pdf-report", "btn-i18n-locale", "btn-i18n-unit", "btn-saas-account",
    "btn-toggle-slicer", "btn-manual-edit", "kpi-util", "kpi-count", "kpi-gate",
    "kpi-cog-lat", "kpi-cog-long", "hud-container-badge", "slice-depth-slider",
    "ux-workflow-stepper", "order-planner-slot", "ux-prefs-dropdown",
]

REQUIRED_TOKENS = [
    "--c-accent:", "--c-accent-subtle:", "--c-border:", "--c-text:",
    "--c-text-muted:", "--c-danger:", "--c-success:", "--c-warning:",
    "--radius-sm:", "--radius-md:", "--h-sm:", "--h-md:", "--h-lg:",
]


def test_design_tokens_css_and_protected_line_limits():
    assert TOKENS_CSS.exists(), "缺少 designTokens.css"
    css = TOKENS_CSS.read_text(encoding="utf-8")
    assert len(css.splitlines()) <= 120, f"designTokens.css 超出 120 行上限: {len(css.splitlines())}"
    for token in REQUIRED_TOKENS:
        assert token in css, f"designTokens.css 缺少令牌: {token}"
    for rule in (
        "color: #ffffff !important;",
        "white-space: nowrap;",
        "flex-wrap: nowrap;",
        "max-height: 58px;",
        "#slicing-timeline-dock { display: none; }",
        "bottom: var(--dock-clearance);",
        "@media (max-width: 1440px)",
        "@media (max-width: 1400px)",
    ):
        assert rule in css, f"designTokens.css 缺少关键约束: {rule}"

    assert len((SRC / "styles" / "layers.css").read_text(encoding="utf-8").splitlines()) <= 80
    assert len((SRC / "ui" / "panelManager.js").read_text(encoding="utf-8").splitlines()) <= 140
    assert len((SRC / "ui" / "rightInspector.js").read_text(encoding="utf-8").splitlines()) <= 240


def test_index_html_wave_c1_structure_and_preserved_ids():
    html = INDEX.read_text(encoding="utf-8")
    assert "/frontend/src/styles/designTokens.css" in html, "index.html 未引入 designTokens.css"
    for dom_id in PRESERVED_IDS:
        assert f'id="{dom_id}"' in html, f"既有/新增 DOM ID 丢失: {dom_id}"

    # 顶栏瘦身：重复 KPI 标记 .dev-only；#btn-toggle-slicer 与 #btn-manual-edit 迁出顶栏进入底栏
    header_m = re.search(r"<header class=\"top-header\">([\s\S]*?)</header>", html)
    assert header_m is not None, "未找到 top-header"
    header = header_m.group(1)
    assert 'id="btn-toggle-left"' in header
    assert 'id="ux-prefs-dropdown"' in header
    assert 'class="kpi-item dev-only" id="kpi-gate-item"' in header
    assert 'class="kpi-item dev-only" id="kpi-cog-item"' in header
    assert 'id="btn-toggle-slicer"' not in header, "btn-toggle-slicer 应移入底栏工具模式组"
    assert 'id="btn-manual-edit"' not in header, "btn-manual-edit 应移入底栏工具模式组"

    # 底栏 4 组重组：包含 btn-toggle-slicer、btn-manual-edit 与截图下拉
    dock_m = re.search(r"<div class=\"glass-card bottom-island interactive\">([\s\S]*?)<!-- Right Anchor Dock", html)
    assert dock_m is not None, "未找到 bottom-island"
    dock = dock_m.group(1)
    for dock_id in ("btn-cam-iso", "btn-door-toggle", "btn-orientation-mode", "btn-anim-load",
                    "btn-toggle-slicer", "btn-manual-edit", "btn-screenshot"):
        assert f'id="{dock_id}"' in dock, f"bottom-island 缺少控件: {dock_id}"

    # 左侧底部栏包含 #order-planner-slot
    footer_m = re.search(r"<div class=\"left-drawer-footer\">([\s\S]*?)</aside>", html)
    assert footer_m is not None and 'id="order-planner-slot"' in footer_m.group(1)


def test_order_planner_slot_mounting_and_js_syntax():
    js = ORDER_PLANNER_JS.read_text(encoding="utf-8")
    assert "getElementById('order-planner-slot')" in js, "orderPlanner.js 未优先挂载 #order-planner-slot"
    assert "querySelector('.header-actions')" in js, "orderPlanner.js 缺少 .header-actions 回退"

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 语法校验")

    res = subprocess.run([node, "--check", str(ORDER_PLANNER_JS)], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"orderPlanner.js 语法错误:\n{res.stderr}"

    html = INDEX.read_text(encoding="utf-8")
    inline_blocks = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html)]
    assert inline_blocks, "未找到 index.html 内联脚本"
    for idx, code in enumerate(inline_blocks):
        chk = subprocess.run([node, "--check"], input=code, capture_output=True, text=True, timeout=20)
        assert chk.returncode == 0, f"index.html 内联脚本 #{idx} 语法错误:\n{chk.stderr}"
