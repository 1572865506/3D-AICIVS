"""前端 UX 整改 P0（结构归位）静态与运行时契约测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
SRC = ROOT / "frontend" / "src"

NEW_MODULES = {
    SRC / "workflow" / "workflowStore.js": 160,
    SRC / "ui" / "panelManager.js": 140,
    SRC / "ui" / "stepper.js": 180,
}

PRESERVED_IDS = [
    "btn-export-excel-report", "btn-export-pdf-report", "hud-algo-select",
    "opt-pallet-mode", "opt-industrial-tolerance", "btn-toggle-slicer",
    "btn-manual-edit", "btn-toggle-left",
]


def test_p0_modules_exist_and_within_line_limits():
    for path, limit in NEW_MODULES.items():
        assert path.exists(), f"缺少 P0 模块: {path}"
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= limit, f"{path.name} 行数 {lines} 超过上限 {limit}"


def test_index_html_p0_structure_and_preserved_ids():
    html = INDEX.read_text(encoding="utf-8")
    for dom_id in PRESERVED_IDS:
        assert f'id="{dom_id}"' in html, f"既有 DOM ID 丢失: {dom_id}"

    scripts = [
        "/frontend/src/workflow/workflowStore.js",
        "/frontend/src/ui/panelManager.js",
        "/frontend/src/ui/stepper.js",
        "/frontend/src/loadingReportExport.js",
    ]
    positions = [html.find(s) for s in scripts]
    assert all(p >= 0 for p in positions), "index.html 未完整引入 P0 脚本"
    assert positions == sorted(positions), "P0 脚本加载顺序错误"

    assert 'id="ux-workflow-stepper"' in html
    assert 'id="ux-export-dropdown"' in html
    assert 'id="btn-export-delivery-menu"' in html
    assert 'id="ux-export-stale-badge"' in html
    assert '<details id="ux-advanced-settings">' in html
    assert "body:not(.dev-mode) .dev-only{display:none !important;}" in html
    assert "同品集中（便于清点卸货）" in html
    assert "紧密装满（0 间隙）" in html
    assert "留缝 1cm（防摩擦）" in html


def test_js_syntax_and_runtime_behavior():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 校验")

    check_files = list(NEW_MODULES.keys()) + [SRC / "loadingReportExport.js"]
    for path in check_files:
        res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=20)
        assert res.returncode == 0, f"{path.name} 语法错误:\n{res.stderr}"

    runtime_script = r"""
    const assert = require('assert');
    const store = require('./frontend/src/workflow/workflowStore.js');
    const pmMod = require('./frontend/src/ui/panelManager.js');
    const exp = require('./frontend/src/loadingReportExport.js');

    store.reset();
    let events = [];
    const off = store.on('plan:computed', () => events.push('computed'));
    store.on('plan:invalidated', () => events.push('invalidated'));
    store.on('step:change', (e) => events.push('step:' + e.step));

    assert.strictEqual(store.getState().step, 1);
    store.setHasManifest(true);
    globalThis.WorkflowStore = store;
    assert.strictEqual(exp.checkExportGate({ placements: [{ sku: 'A' }] }).code, 'NO_RESULT');

    store.markComputed({ verdictLevel: 'PASS' });
    assert.strictEqual(store.getState().hasResult, true);
    assert.strictEqual(store.getState().resultStale, false);
    assert.strictEqual(store.getState().step, 3);
    assert.strictEqual(exp.checkExportGate({ placements: [{ sku: 'A' }] }).ok, true);

    store.invalidateResult('EDIT');
    assert.strictEqual(store.getState().resultStale, true);
    assert.strictEqual(exp.checkExportGate({ placements: [{ sku: 'A' }] }).code, 'RESULT_STALE');
    assert.strictEqual(exp.checkExportGate({ placements: [{ sku: 'A' }] }, { allowStale: true }).ok, true);
    off();
    assert(events.includes('computed') && events.includes('invalidated'));

    let keyHandler = null;
    const pm = pmMod.createPanelManager({ addEventListener: (ev, fn) => { if (ev === 'keydown') keyHandler = fn; } });
    const opened = { a: false, b: false };
    pm.register('a', { open: () => { opened.a = true; }, close: () => { opened.a = false; }, isOpen: () => opened.a });
    pm.register('b', { open: () => { opened.b = true; }, close: () => { opened.b = false; }, isOpen: () => opened.b });
    pm.open('a');
    assert.strictEqual(pm.activePanel(), 'a');
    pm.open('b');
    assert.strictEqual(opened.a, false);
    assert.strictEqual(pm.activePanel(), 'b');
    keyHandler({ key: 'Escape', target: { tagName: 'DIV' } });
    assert.strictEqual(pm.activePanel(), null);
    console.log('RUNTIME_OK');
    """
    res = subprocess.run([node, "-e", runtime_script], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"运行时契约失败:\n{res.stderr}\n{res.stdout}"
    assert "RUNTIME_OK" in res.stdout
