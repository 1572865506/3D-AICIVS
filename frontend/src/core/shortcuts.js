/**
 * shortcuts.js — 全局键盘快捷键与速查卡管理器
 *
 * 用途：注册/注销/列表/分发快捷键；在输入框/可编辑元素中忽略单键（放行 Escape 与 Ctrl/Meta 组合）；
 * 按 ? 切换快捷键速查卡（var(--z-modal, 500)）。UMD 挂载 window.ShortcutManager。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ShortcutManager = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const HELP_ID = 'shortcut-help-modal';
  const EDITABLE_TAGS = { INPUT: true, TEXTAREA: true, SELECT: true };

  function escHtml(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function normalizeCombo(combo) {
    if (!combo || typeof combo !== 'string') return '';
    const raw = combo.trim();
    if (raw === '?') return '?';
    const parts = raw.split('+').map(function (p) { return p.trim().toLowerCase(); }).filter(Boolean);
    const mods = { ctrl: false, meta: false, alt: false, shift: false };
    let key = '';
    for (let i = 0; i < parts.length; i++) {
      const p = parts[i];
      if (p === 'ctrl' || p === 'control') mods.ctrl = true;
      else if (p === 'meta' || p === 'cmd' || p === 'command') mods.meta = true;
      else if (p === 'alt' || p === 'option') mods.alt = true;
      else if (p === 'shift') mods.shift = true;
      else key = p === 'esc' ? 'escape' : (p === ' ' ? 'space' : p);
    }
    if (!key) return '';
    const out = [];
    if (mods.ctrl) out.push('ctrl');
    if (mods.meta) out.push('meta');
    if (mods.alt) out.push('alt');
    if (mods.shift) out.push('shift');
    out.push(key);
    return out.join('+');
  }

  function eventToCombo(e) {
    if (!e || !e.key) return '';
    if (e.key === '?' && !e.ctrlKey && !e.metaKey && !e.altKey) return '?';
    const key = e.key === ' ' ? 'space' : String(e.key).toLowerCase();
    const out = [];
    if (e.ctrlKey) out.push('ctrl');
    if (e.metaKey) out.push('meta');
    if (e.altKey) out.push('alt');
    if (e.shiftKey) out.push('shift');
    out.push(key);
    return out.join('+');
  }

  function isEditableTarget(target) {
    if (!target || typeof target !== 'object') return false;
    const tag = target.tagName ? String(target.tagName).toUpperCase() : '';
    if (EDITABLE_TAGS[tag] || target.isContentEditable === true) return true;
    const ce = typeof target.getAttribute === 'function' ? target.getAttribute('contenteditable') : null;
    return ce === '' || ce === 'true';
  }

  function createShortcutManager(win, doc) {
    const w = win || root || null;
    const d = doc || (w && w.document) || null;
    const registry = new Map();
    let helpOpen = false;

    function register(combo, desc, handler) {
      const key = normalizeCombo(combo);
      if (!key || typeof handler !== 'function') return false;
      registry.set(key, { combo: combo.trim(), normalized: key, desc: desc || '', handler });
      return true;
    }

    function unregister(combo) {
      const key = normalizeCombo(combo);
      return key ? registry.delete(key) : false;
    }

    function list() {
      const items = [];
      registry.forEach(function (v) { items.push({ combo: v.combo, desc: v.desc }); });
      return items;
    }

    function renderHelp() {
      if (!d || typeof d.createElement !== 'function' || !d.body) return null;
      const existing = typeof d.getElementById === 'function' ? d.getElementById(HELP_ID) : null;
      if (existing && existing.parentNode) existing.parentNode.removeChild(existing);
      if (!helpOpen) return null;

      const overlay = d.createElement('div');
      overlay.id = HELP_ID;
      if (overlay.style) {
        overlay.style.cssText = 'position:fixed;inset:0;display:flex;align-items:center;justify-content:center;background:rgba(15,23,42,0.55);z-index:var(--z-modal, 500);';
      }
      const card = d.createElement('div');
      if (card.style) {
        card.style.cssText = 'background:#fff;color:#0f172a;border-radius:12px;padding:18px 20px;width:420px;max-width:92vw;box-shadow:0 16px 40px rgba(15,23,42,0.25);';
      }
      const rows = list().concat([{ combo: '?', desc: '显示 / 隐藏快捷键速查卡' }]);
      card.innerHTML = '<div style="font-weight:600;margin-bottom:10px;">快捷键速查</div>' +
        rows.map(function (r) {
          return '<div style="display:flex;justify-content:space-between;padding:4px 0;font-size:13px;">' +
            '<kbd style="background:#f1f5f9;padding:2px 6px;border-radius:4px;">' + escHtml(r.combo) + '</kbd>' +
            '<span>' + escHtml(r.desc) + '</span></div>';
        }).join('');
      overlay.appendChild(card);
      if (typeof overlay.addEventListener === 'function') {
        overlay.addEventListener('click', function (e) { if (e && e.target === overlay) toggleHelp(false); });
      }
      d.body.appendChild(overlay);
      return overlay;
    }

    function toggleHelp(force) {
      helpOpen = typeof force === 'boolean' ? force : !helpOpen;
      renderHelp();
      return helpOpen;
    }

    function handleKeydown(e) {
      if (!e || !e.key) return false;
      const combo = eventToCombo(e);
      if (!combo) return false;
      const isEscape = combo === 'escape';
      const hasCtrlMeta = Boolean(e.ctrlKey || e.metaKey);

      if (isEditableTarget(e.target) && !isEscape && !hasCtrlMeta) return false;
      if (isEscape && helpOpen) {
        if (typeof e.preventDefault === 'function') e.preventDefault();
        toggleHelp(false);
        return true;
      }
      if (combo === '?' && !registry.has('?')) {
        if (typeof e.preventDefault === 'function') e.preventDefault();
        toggleHelp();
        return true;
      }
      const entry = registry.get(combo);
      if (!entry) return false;
      if (typeof e.preventDefault === 'function') e.preventDefault();
      entry.handler(e);
      return true;
    }

    if (d && typeof d.addEventListener === 'function') d.addEventListener('keydown', handleKeydown);

    return { HELP_ID, register, unregister, list, toggleHelp, handleKeydown, createShortcutManager };
  }

  return createShortcutManager(root, root && root.document);
});
