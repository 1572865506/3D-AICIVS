"""Sprint 1 Track 2 UI 门禁契约测试（B1 本地化 / B2 首屏 i18n / B3 z-index 清零 / B4 空状态布局）。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
I18N_JS = ROOT / "frontend" / "src" / "i18n.js"

FORBIDDEN_CDNS = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "cdnjs.cloudflare.com",
    "cdn.jsdelivr.net",
    "unpkg.com",
)

REQUIRED_LOCAL_SCRIPTS = (
    "/frontend/vendor/three.min.js",
    "/frontend/vendor/OrbitControls.js",
    "/frontend/vendor/xlsx.full.min.js",
    "/frontend/vendor/html2canvas.min.js",
    "/frontend/src/core/errorBoundary.js",
    "/frontend/src/core/draftStore.js",
)


def test_b1_local_vendor_and_no_external_cdn():
    html = INDEX.read_text(encoding="utf-8")
    for host in FORBIDDEN_CDNS:
        assert host not in html, f"index.html 仍残留外链域名: {host}"
    for script_path in REQUIRED_LOCAL_SCRIPTS:
        assert f'src="{script_path}"' in html, f"index.html 缺少本地脚本接入: {script_path}"
    assert "ErrorBoundary.install(" in html, "index.html 未调用 ErrorBoundary.install()"
    assert "ErrorBoundary.attachWebGLCanvas(" in html, "index.html 未绑定 ErrorBoundary.attachWebGLCanvas()"


def test_b3_zero_numeric_z_index_literals():
    html = INDEX.read_text(encoding="utf-8")
    matches = re.findall(r"z-index\s*:\s*\d+", html)
    assert len(matches) == 0, f"index.html 仍有 {len(matches)} 处数字 z-index 字面量: {matches[:5]}"


def test_b4_left_drawer_empty_state_compact_layout():
    html = INDEX.read_text(encoding="utf-8")
    assert "#left-drawer{display:flex;flex-direction:column;}" in html
    assert "#left-drawer-scroll-body{flex:1 1 0;min-height:0;overflow-y:auto;}" in html
    empty_block = re.search(r"\.sku-empty-card\s*\{([^}]*)\}", html)
    assert empty_block is not None
    assert "padding: 14px 12px" in empty_block.group(1)


def test_b2_i18n_coverage_and_runtime():
    html = INDEX.read_text(encoding="utf-8")
    keys = set(re.findall(r'data-i18n="([^"]+)"', html))
    title_keys = set(re.findall(r'data-i18n-title="([^"]+)"', html))
    placeholder_keys = set(re.findall(r'data-i18n-placeholder="([^"]+)"', html))
    assert len(keys) >= 25, f"index.html 中 data-i18n 数量不足 25: {len(keys)}"
    all_keys = sorted(keys | title_keys | placeholder_keys)

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 校验")

    runtime_check = r"""
    const assert = require('assert');
    const keys = JSON.parse(process.argv[1]);
    const i18n = require('./frontend/src/i18n.js');
    assert.strictEqual(typeof i18n.applyI18n, 'function', '缺少 applyI18n');
    const zh = i18n.DICT['zh-CN'] || {};
    const en = i18n.DICT['en-US'] || {};
    const missingZh = keys.filter(k => !zh[k] || !String(zh[k]).trim());
    const missingEn = keys.filter(k => !en[k] || !String(en[k]).trim());
    assert.deepStrictEqual(missingZh, [], 'zh-CN 缺失词条: ' + missingZh.join(', '));
    assert.deepStrictEqual(missingEn, [], 'en-US 缺失词条: ' + missingEn.join(', '));

    let fired = [];
    globalThis.CustomEvent = function(type, init) { this.type = type; this.detail = init && init.detail; };
    globalThis.dispatchEvent = (ev) => fired.push(ev);
    const el = { textContent: '', attrs: { 'data-i18n': 'header.export', 'data-i18n-title': 'header.exportTitle' },
      getAttribute(a) { return this.attrs[a]; }, setAttribute(a, v) { this.attrs[a] = v; }, hasAttribute(a) { return a in this.attrs; } };
    globalThis.document = {
      documentElement: { lang: 'zh-CN' },
      querySelectorAll(sel) {
        if (sel === '[data-i18n]' || sel === '[data-i18n-title]') return [el];
        return [];
      },
      querySelector() { return null; },
      getElementById() { return null; },
    };
    i18n.setLocale('en-US');
    assert.strictEqual(globalThis.document.documentElement.lang, 'en-US');
    assert.strictEqual(el.textContent, en['header.export']);
    assert.strictEqual(el.attrs.title, en['header.exportTitle']);
    assert(fired.some(e => e.type === 'aicivs:localechange' && e.detail && e.detail.locale === 'en-US'), '未派发 aicivs:localechange');
    console.log('I18N_OK');
    """
    res = subprocess.run([node, "-e", runtime_check, json.dumps(all_keys)], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"i18n 校验失败:\n{res.stderr}\n{res.stdout}"
    assert "I18N_OK" in res.stdout


def test_syntax_i18n_and_inline_scripts():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过语法校验")
    res = subprocess.run([node, "--check", str(I18N_JS)], capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"i18n.js 语法错误:\n{res.stderr}"

    html = INDEX.read_text(encoding="utf-8")
    blocks = [m.group(1) for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html)]
    assert blocks, "未找到 index.html 内联脚本"
    for idx, code in enumerate(blocks):
        chk = subprocess.run([node, "--check"], input=code, capture_output=True, text=True, timeout=20)
        assert chk.returncode == 0, f"index.html 内联脚本 #{idx} 语法错误:\n{chk.stderr}"
