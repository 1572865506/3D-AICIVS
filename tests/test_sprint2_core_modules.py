"""Sprint 2 Track 1 验收测试：4 大核心交互模块语法、行数、z-index 与运行时单测。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "frontend" / "src" / "core"
MODULE_LIMITS = {"modalKit.js": 180, "viewportMode.js": 170, "shortcuts.js": 160, "history.js": 140}
NODE_DOM_HELPER = r"""
function makeDoc() {
  const nodes = new Map();
  function mk(tag) {
    const n = { tag, id: '', textContent: '', innerHTML: '', style: {}, children: [], attrs: {}, ev: {}, parentNode: null };
    n.setAttribute = (k, v) => { n.attrs[k] = v; };
    n.addEventListener = (k, fn) => { n.ev[k] = fn; };
    n.appendChild = (c) => { c.parentNode = n; n.children.push(c); if (c.id) nodes.set(c.id, c); return c; };
    n.removeChild = (c) => { n.children = n.children.filter((x) => x !== c); if (c.id) nodes.delete(c.id); };
    return n;
  }
  return { body: mk('body'), createElement: mk, getElementById: (id) => nodes.get(id) || null };
}
"""


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过 JS 测试")
    return node


def _run_node(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([_node(), "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=30)


def test_syntax_line_limits_and_z_index_cap():
    paths = [CORE / name for name in MODULE_LIMITS]
    for name, limit in MODULE_LIMITS.items():
        p = CORE / name
        assert p.exists(), f"缺少模块: {name}"
        text = p.read_text(encoding="utf-8")
        assert len(text.splitlines()) <= limit, f"{name} 超过 {limit} 行上限"
        for m in re.finditer(r"z-?index\s*[:=]\s*['\"]?(\d+)", text, re.IGNORECASE):
            assert int(m.group(1)) <= 500, f"{name} 出现超过 500 的 z-index: {m.group(0)}"
    res = subprocess.run([_node(), "--check", *[str(p) for p in paths]], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"node --check 失败:\n{res.stderr}"


def test_modal_kit_runtime():
    script = r"""
const assert = require('assert');
const mod = require('./frontend/src/core/modalKit.js');
function makeEl(id, child) {
  const ev = {}, attrs = {};
  const el = {
    id, style: {}, classList: { s: new Set(), add(c){this.s.add(c);}, remove(c){this.s.delete(c);} },
    focus(){ doc.activeElement = el; }, setAttribute(k, v){ attrs[k] = v; },
    addEventListener(k, fn){ ev[k] = fn; }, trigger(k, e){ ev[k] && ev[k](e); }, querySelector(){ return child || null; },
  };
  return el;
}
const docEv = {}, btn = makeEl('btn'), in1 = makeEl('in1'), in2 = makeEl('in2');
const m1 = makeEl('m1', in1), m2 = makeEl('m2', in2), map = { m1, m2 };
const doc = { activeElement: btn, getElementById: (id) => map[id] || null, addEventListener: (k, fn) => { docEv[k] = fn; } };
const kit = mod.createModalKit(doc, {});
assert.deepStrictEqual(kit.SIZES, { sm: '420px', md: '560px', lg: '760px' });
assert.strictEqual(kit.open('m1', { size: 'sm' }), true);
assert.strictEqual(m1.style.zIndex, 'var(--z-modal, 500)');
assert.strictEqual(in1.style.maxWidth, '420px');
assert.strictEqual(doc.activeElement, in1);
assert.strictEqual(kit.open('m2', { size: 'lg', closeOnBackdrop: false }), true);
assert.strictEqual(in2.style.maxWidth, '760px');
m2.trigger('click', { target: m2 }); assert.strictEqual(kit.top(), m2);
docEv.keydown({ key: 'Escape', preventDefault(){} });
assert.strictEqual(kit.top(), m1); assert.strictEqual(doc.activeElement, in1);
m1.trigger('click', { target: m1 });
assert.strictEqual(kit.top(), null); assert.strictEqual(doc.activeElement, btn);
assert.strictEqual(kit.closeTop(), false);
"""
    res = _run_node(script)
    assert res.returncode == 0, f"modalKit 单测失败:\n{res.stderr}"


def test_viewport_mode_runtime():
    script = NODE_DOM_HELPER + r"""
const assert = require('assert');
const mod = require('./frontend/src/core/viewportMode.js');
const doc = makeDoc(), events = [];
const vm = mod.createViewportMode({ dispatchEvent: (e) => events.push(e) }, doc);
let exited = [], primary = 0, reset = 0;
assert.strictEqual(vm.enter('invalid'), false);
assert.strictEqual(vm.enter('section', { label: '剖面', onExit: (d) => exited.push(d), onReset: () => reset++ }), true);
const b1 = doc.getElementById('viewport-mode-banner');
assert.ok(b1 && b1.style.cssText.includes('var(--header-bottom, 66px)') && b1.style.cssText.includes('var(--z-popover, 300)'));
assert.ok(b1.style.cssText.includes('var(--canvas-left, 20px)') && b1.style.cssText.includes('var(--canvas-right, 20px)'));
b1.children.find((c) => c.textContent === '重置').ev.click(); assert.strictEqual(reset, 1);
assert.strictEqual(vm.enter('manual', { onPrimary: () => primary++ }), true);
assert.strictEqual(exited.length, 1); assert.strictEqual(exited[0].from, 'section');
assert.strictEqual(events.at(-1).detail.from, 'section'); assert.strictEqual(events.at(-1).detail.to, 'manual');
doc.getElementById('viewport-mode-banner').children.find((c) => c.textContent === '完成').ev.click();
assert.strictEqual(primary, 1); assert.strictEqual(vm.current(), null);
assert.strictEqual(doc.getElementById('viewport-mode-banner'), null);
"""
    res = _run_node(script)
    assert res.returncode == 0, f"viewportMode 单测失败:\n{res.stderr}"


def test_shortcuts_and_history_runtime():
    script = NODE_DOM_HELPER + r"""
const assert = require('assert');
const doc = makeDoc();
const sm = require('./frontend/src/core/shortcuts.js').createShortcutManager({}, doc), hits = [];
sm.register('r', '重置视角', () => hits.push('r'));
sm.register('Ctrl+Z', '撤销', () => hits.push('cz'));
sm.register('Escape', '关闭', () => hits.push('esc'));
assert.strictEqual(sm.list().length, 3);
assert.strictEqual(sm.handleKeydown({ key: 'r', target: { tagName: 'INPUT' } }), false);
assert.strictEqual(sm.handleKeydown({ key: 'r', target: { tagName: 'DIV', isContentEditable: true } }), false);
assert.strictEqual(sm.handleKeydown({ key: '?', shiftKey: true, target: { tagName: 'TEXTAREA' } }), false);
assert.strictEqual(sm.handleKeydown({ key: 'Escape', target: { tagName: 'INPUT' } }), true);
assert.strictEqual(sm.handleKeydown({ key: 'z', ctrlKey: true, target: { tagName: 'INPUT' } }), true);
assert.strictEqual(sm.handleKeydown({ key: 'r', target: { tagName: 'BODY' } }), true);
assert.deepStrictEqual(hits, ['esc', 'cz', 'r']);
assert.strictEqual(sm.handleKeydown({ key: '?', shiftKey: true, target: { tagName: 'BODY' } }), true);
const help = doc.getElementById('shortcut-help-modal');
assert.ok(help && help.style.cssText.includes('var(--z-modal, 500)') && help.children[0].innerHTML.includes('重置视角'));
assert.strictEqual(sm.handleKeydown({ key: 'Escape', target: { tagName: 'BODY' } }), true);
assert.strictEqual(doc.getElementById('shortcut-help-modal'), null);
assert.strictEqual(sm.unregister('r'), true);

const hs = require('./frontend/src/core/history.js').createHistoryStack();
let val = 0, changes = 0;
const unsub = hs.onChange(() => changes++);
for (let i = 1; i <= 55; i++) { const p = val, n = i; val = n; hs.push({ label: 's' + i, undo: () => { val = p; }, redo: () => { val = n; } }); }
assert.strictEqual(hs.size(), 50);
assert.strictEqual(hs.undo(), true); assert.strictEqual(val, 54); assert.strictEqual(hs.canRedo(), true);
assert.strictEqual(hs.redo(), true); assert.strictEqual(val, 55);
hs.undo(); hs.push({ label: 'b', undo: () => { val = 54; }, redo: () => { val = 99; } });
assert.strictEqual(hs.canRedo(), false);
unsub(); const c0 = changes; hs.clear();
assert.strictEqual(changes, c0); assert.strictEqual(hs.size(), 0); assert.strictEqual(hs.push({ label: 'bad' }), false);
"""
    res = _run_node(script)
    assert res.returncode == 0, f"shortcuts/history 单测失败:\n{res.stderr}"
