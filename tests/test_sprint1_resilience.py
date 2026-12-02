"""Sprint 1 Track 1 验收测试：本地化 Vendor 校验 + 错误边界 / 草稿防丢单测。"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = ROOT / "frontend" / "vendor"
CORE_DIR = ROOT / "frontend" / "src" / "core"
EXPECTED_VENDORS = ("three.min.js", "OrbitControls.js", "xlsx.full.min.js", "html2canvas.min.js")


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 校验")
    return node


def _run_node(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([_node(), "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=30)


class TestVendorLocalization:
    def test_vendor_files_and_manifest_sha256(self):
        manifest_path = VENDOR_DIR / "MANIFEST.json"
        assert manifest_path.exists(), "缺少 frontend/vendor/MANIFEST.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for name in EXPECTED_VENDORS:
            path = VENDOR_DIR / name
            assert path.exists(), f"缺少 vendor 文件: {name}"
            data = path.read_bytes()
            assert len(data) > 1000 and name in manifest
            entry = manifest[name]
            assert entry["bytes"] == len(data)
            assert entry["sha256"] == hashlib.sha256(data).hexdigest()
            assert entry.get("version") and entry.get("source")

    def test_sheetjs_version_is_patched(self):
        manifest = json.loads((VENDOR_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
        version = str(manifest["xlsx.full.min.js"]["version"])
        assert version != "0.18.5"
        assert tuple(int(x) for x in version.split(".")[:3]) >= (0, 20, 3)
        raw = (VENDOR_DIR / "xlsx.full.min.js").read_text(encoding="utf-8", errors="ignore")
        assert "0.18.5" not in raw[:4000]


class TestCoreResilienceModules:
    def test_line_limits_and_node_syntax(self):
        eb, ds = CORE_DIR / "errorBoundary.js", CORE_DIR / "draftStore.js"
        assert eb.exists() and ds.exists()
        assert len(eb.read_text(encoding="utf-8").splitlines()) <= 180
        assert len(ds.read_text(encoding="utf-8").splitlines()) <= 120
        res = subprocess.run([_node(), "--check", str(eb), str(ds)], capture_output=True, text=True, timeout=30)
        assert res.returncode == 0, f"JS 语法错误:\n{res.stderr}"

    def test_error_boundary_runtime(self):
        script = r"""
const assert = require('assert');
const mod = require('./frontend/src/core/errorBoundary.js');
const winEv = {}, cvsEv = {}, toasts = [], dismissed = [];
const mockWin = {
  addEventListener: (k, fn) => { winEv[k] = fn; },
  removeEventListener: (k) => { delete winEv[k]; },
  ToastManager: { notify: (o) => { toasts.push(o); return 'id-' + toasts.length; }, dismiss: (id) => dismissed.push(id) },
};
const eb = mod.createErrorBoundary(mockWin).install({});
assert.strictEqual(eb.isInstalled(), true);
winEv.error({ message: 'boom', filename: 'a.js', lineno: 10, colno: 2 });
assert.strictEqual(toasts.at(-1).type, 'error');
assert.ok(toasts.at(-1).message.includes('boom'));
winEv.unhandledrejection({ reason: new Error('async-fail') });
assert.strictEqual(toasts.at(-1).type, 'error');
assert.ok(toasts.at(-1).message.includes('async-fail'));
const mockCanvas = { addEventListener: (k, fn) => { cvsEv[k] = fn; }, removeEventListener: (k) => { delete cvsEv[k]; } };
let restored = 0, prevented = false;
eb.attachWebGLCanvas(mockCanvas, () => { restored += 1; });
cvsEv.webglcontextlost({ preventDefault: () => { prevented = true; } });
assert.strictEqual(prevented, true);
assert.ok(toasts.at(-1).message.includes('3D 视图上下文中断'));
cvsEv.webglcontextrestored();
assert.strictEqual(restored, 1);
assert.strictEqual(toasts.at(-1).type, 'success');
winEv.offline();
assert.strictEqual(toasts.at(-1).duration, 0);
winEv.online();
assert.strictEqual(dismissed.length, 1);
assert.strictEqual(toasts.at(-1).type, 'success');
eb.uninstall();
assert.strictEqual(eb.isInstalled(), false);
"""
        res = _run_node(script)
        assert res.returncode == 0, f"errorBoundary 运行时失败:\n{res.stderr}"

    def test_draft_store_runtime(self):
        script = r"""
const assert = require('assert');
const mod = require('./frontend/src/core/draftStore.js');
assert.strictEqual(mod.STORAGE_KEY, 'aicivs_workspace_draft_v1');
assert.strictEqual(mod.DEBOUNCE_MS, 500);
const mem = new Map();
const storage = { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, String(v)), removeItem: (k) => mem.delete(k) };
const store = mod.createDraftStore({ storage, debounceMs: 30 });
assert.strictEqual(store.hasDraft(), false);
const sample = { manifest: [{ sku: 'A', qty: 2 }], containerType: '40HQ', palletMode: true, tolerancePreset: 'strict' };
assert.strictEqual(store.saveImmediate(sample), true);
assert.strictEqual(store.hasDraft(), true);
const loaded = store.load();
assert.strictEqual(loaded.containerType, '40HQ');
assert.strictEqual(loaded.palletMode, true);
assert.strictEqual(typeof loaded.savedAt, 'number');
assert.strictEqual(store.clear(), true);
assert.strictEqual(store.hasDraft(), false);
const broken = mod.createDraftStore({ storage: { getItem: () => { throw 1; }, setItem: () => { throw 1; }, removeItem: () => { throw 1; } } });
assert.strictEqual(broken.saveImmediate(sample), false);
assert.strictEqual(broken.load(), null);
assert.strictEqual(broken.hasDraft(), false);
assert.strictEqual(broken.clear(), false);
store.save({ ...sample, containerType: '20GP' });
assert.strictEqual(store.hasDraft(), false);
setTimeout(() => { assert.strictEqual(store.hasDraft(), true); assert.strictEqual(store.load().containerType, '20GP'); }, 60);
"""
        res = _run_node(script)
        assert res.returncode == 0, f"draftStore 运行时失败:\n{res.stderr}"
