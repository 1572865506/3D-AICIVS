"""设计系统、组件库与 1920x1080 多分辨率缩放引擎静态契约测试。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.api.security import is_allowed_static_path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
SRC = FRONTEND / "src"

NEW_FILES = [
    SRC / "core" / "viewportScale.js",
    SRC / "design" / "tokens.css",
    SRC / "design" / "base.css",
    SRC / "design" / "components.css",
    SRC / "design" / "overlays.css",
    SRC / "design" / "uiKit.js",
    SRC / "design" / "playground.js",
    FRONTEND / "design-system.html",
]

FORBIDDEN_CDNS = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_new_design_system_files_exist_and_under_500_lines():
    for path in NEW_FILES:
        assert path.exists(), f"缺少设计系统文件: {path}"
        lines = len(_read(path).splitlines())
        assert lines < 500, f"{path.name} 行数 {lines} 超过 500 行上限"


def test_new_files_have_no_cdn_and_no_bare_z_index():
    for path in NEW_FILES:
        text = _read(path)
        for host in FORBIDDEN_CDNS:
            assert host not in text, f"{path.name} 不得引入外部 CDN: {host}"
        if path.name != "tokens.css":
            matches = re.findall(r"z-index\s*:\s*\d+", text)
            assert not matches, f"{path.name} 不得出现裸数字 z-index: {matches[:5]}"


def test_pages_wire_viewport_scale_and_tokens():
    for page in (ROOT / "index.html", ROOT / "admin.html"):
        html = _read(page)
        assert "/frontend/src/core/viewportScale.js" in html, f"{page.name} 未引入 viewportScale.js"
        assert "/frontend/src/design/tokens.css" in html, f"{page.name} 未引入 design/tokens.css"
        assert "/frontend/src/design/uiKit.js" in html, f"{page.name} 未引入 design/uiKit.js"

    ds_html = _read(FRONTEND / "design-system.html")
    assert "./src/core/viewportScale.js" in ds_html, "design-system.html 未以相对路径引入 viewportScale.js"
    assert "./src/design/tokens.css" in ds_html, "design-system.html 未以相对路径引入 design/tokens.css"
    assert "./src/design/uiKit.js" in ds_html, "design-system.html 未以相对路径引入 design/uiKit.js"
    assert "./src/design/playground.js" in ds_html, "design-system.html 未以相对路径引入 design/playground.js"

    assert is_allowed_static_path("/frontend/design-system.html", str(ROOT)) is True
    assert is_allowed_static_path("/frontend/src/design/tokens.css", str(ROOT)) is True


def test_dynamic_style_modules_converged():
    op_styles = _read(SRC / "orderPlannerStyles.js")
    assert "z-index:10000" not in op_styles
    assert "#0d9488" not in op_styles
    assert "var(--z-modal" in op_styles

    for js_path in (
        SRC / "ui" / "stepper.js",
        SRC / "ui" / "deliveryCard.js",
        SRC / "ui" / "jobProgress.js",
        SRC / "ui" / "boxTooltip.js",
        SRC / "ui" / "toastManager.js",
        SRC / "ui" / "rightInspector.js",
        SRC / "ui" / "exportOptionsModal.js",
        SRC / "core" / "viewportMode.js",
        SRC / "saasClient.js",
        SRC / "issueAnnotator.js",
    ):
        matches = re.findall(r"z-index\s*:\s*\d+", _read(js_path))
        assert not matches, f"{js_path.name} 仍存在裸数字 z-index: {matches}"


def test_js_syntax_for_all_new_and_updated_modules():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 语法校验")

    js_files = [
        SRC / "core" / "viewportScale.js",
        SRC / "core" / "modalKit.js",
        SRC / "core" / "viewportMode.js",
        SRC / "design" / "uiKit.js",
        SRC / "design" / "playground.js",
        SRC / "ui" / "stepper.js",
        SRC / "ui" / "deliveryCard.js",
        SRC / "ui" / "jobProgress.js",
        SRC / "ui" / "boxTooltip.js",
        SRC / "ui" / "toastManager.js",
        SRC / "ui" / "rightInspector.js",
        SRC / "ui" / "exportOptionsModal.js",
        SRC / "orderPlannerStyles.js",
        SRC / "saasClient.js",
        SRC / "issueAnnotator.js",
        SRC / "i18n.js",
        SRC / "admin" / "app.js",
    ]
    for path in js_files:
        res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"{path.name} 语法错误:\n{res.stderr}"
