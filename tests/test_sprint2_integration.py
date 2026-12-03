"""Sprint 2 Track 2 集成契约测试：ModalKit / ViewportMode / Shortcuts / History 接入与静态门禁。"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"

SPRINT2_SCRIPTS = (
    "/frontend/src/core/modalKit.js",
    "/frontend/src/core/viewportMode.js",
    "/frontend/src/core/shortcuts.js",
    "/frontend/src/core/history.js",
)
ENHANCED_MODALS = ("#import-modal", "#add-sku-modal", "#sku-settings-modal", "#ux-stale-export-modal")
REQUIRED_SHORTCUTS = ("Ctrl+Enter", "1", "2", "3", "4", "s", "e", "Ctrl+z", "Ctrl+Shift+z")
FORBIDDEN_CDNS = ("fonts.googleapis.com", "fonts.gstatic.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com")


def _read_index() -> str:
    return INDEX.read_text(encoding="utf-8")


def test_sprint2_core_scripts_included_in_order():
    html = _read_index()
    anchor = html.index('src="/frontend/src/core/draftStore.js"')
    for script_path in SPRINT2_SCRIPTS:
        tag = f'src="{script_path}"'
        assert tag in html, f"index.html 缺少 Sprint 2 脚本: {script_path}"
        assert html.index(tag) > anchor, f"{script_path} 应位于 draftStore.js 之后"


def test_modal_kit_and_import_cta_integration():
    html = _read_index()
    assert "ModalKit.enhance(" in html
    for selector in ENHANCED_MODALS:
        assert f"ModalKit.enhance('{selector}'" in html, f"缺少 ModalKit.enhance('{selector}')"
    assert "导入并计算装柜" in html
    assert "applyImportedManifest(true)" in html
    assert "仅导入，稍后计算" in html
    assert "applyImportedManifest(false)" in html


def test_viewport_mode_banners_linked():
    html = _read_index()
    for mode in ("section", "manual", "demo"):
        assert f"ViewportMode.enter('{mode}'" in html, f"缺少 ViewportMode.enter('{mode}')"
    assert html.count("ViewportMode.exit('done')") >= 4


def test_shortcuts_and_history_stack_integration():
    html = _read_index()
    for combo in REQUIRED_SHORTCUTS:
        assert f"ShortcutManager.register('{combo}'" in html, f"缺少快捷键注册: {combo}"
    assert "HistoryStack.push(" in html
    assert "HistoryStack.undo(" in html
    assert "HistoryStack.redo(" in html


def test_zero_numeric_z_index_and_no_external_cdn():
    html = _read_index()
    z_matches = re.findall(r"z-index\s*:\s*\d+", html)
    assert len(z_matches) == 0, f"index.html 存在数字 z-index 字面量: {z_matches[:5]}"
    for host in FORBIDDEN_CDNS:
        assert host not in html, f"index.html 存在外网 CDN: {host}"


def test_inline_scripts_pass_node_syntax_check():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过内联脚本语法检查")
    html = _read_index()
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html, flags=re.IGNORECASE)
    assert len(blocks) >= 1, "未找到内联脚本块"
    for idx, code in enumerate(blocks):
        if not code.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as fp:
            fp.write(code)
            tmp_path = Path(fp.name)
        try:
            res = subprocess.run([node, "--check", str(tmp_path)], capture_output=True, text=True)
            assert res.returncode == 0, f"第 {idx + 1} 段内联脚本语法错误: {res.stderr}"
        finally:
            tmp_path.unlink(missing_ok=True)
