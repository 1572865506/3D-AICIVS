/**
 * modalKit.js — 统一弹窗管理与无障碍焦点控制模块
 *
 * 用途：
 * - 统一管理弹窗层级（var(--z-modal, 500)）、尺寸档位（sm:420px / md:560px / lg:760px）；
 * - 支持多弹窗栈式管理：打开时记录触发元素并将焦点移入弹窗，按 Escape 或点击遮罩关闭最顶层弹窗并恢复焦点。
 *
 * 导出：UMD 挂载 window.ModalKit（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ModalKit = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const Z_MODAL = 'var(--z-modal, 500)';
  const SIZES = Object.freeze({ sm: '26.25rem', md: '35rem', lg: '47.5rem' });
  const FOCUSABLE_SEL = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function createModalKit(doc, win) {
    const d = doc || (root && root.document) || null;
    const w = win || root || null;
    const stack = [];
    const meta = new Map();
    let keydownBound = false;

    function resolveEl(elOrId) {
      if (!elOrId) return null;
      if (typeof elOrId === 'string') {
        return d && typeof d.getElementById === 'function' ? d.getElementById(elOrId) : null;
      }
      return typeof elOrId === 'object' ? elOrId : null;
    }

    function applySize(el, size) {
      const width = SIZES[size];
      if (!width) return;
      const target = (typeof el.querySelector === 'function' &&
        el.querySelector('[data-modal-dialog], .modal-dialog, .modal-content, .modal-card')) || el;
      if (target && target.style) {
        target.style.maxWidth = width;
        target.style.width = '100%';
      }
      if (el.setAttribute) el.setAttribute('data-modal-size', size);
    }

    function focusInside(el) {
      try {
        const first = typeof el.querySelector === 'function' ? el.querySelector(FOCUSABLE_SEL) : null;
        if (first && typeof first.focus === 'function') {
          first.focus();
          return;
        }
        if (el.setAttribute && el.tabIndex == null) el.setAttribute('tabindex', '-1');
        if (typeof el.focus === 'function') el.focus();
      } catch (_) {
        // 忽略受限宿主环境中的焦点异常
      }
    }

    function restoreFocus(prevEl) {
      try {
        if (prevEl && typeof prevEl.focus === 'function') prevEl.focus();
      } catch (_) {
        // 忽略已卸载元素的焦点恢复异常
      }
    }

    function onGlobalKeydown(e) {
      if (!e || e.key !== 'Escape' || stack.length === 0) return;
      if (typeof e.preventDefault === 'function') e.preventDefault();
      closeTop();
    }

    function ensureKeydownListener() {
      if (keydownBound) return;
      const target = d || w;
      if (target && typeof target.addEventListener === 'function') {
        target.addEventListener('keydown', onGlobalKeydown);
        keydownBound = true;
      }
    }

    function enhance(elOrId, opts) {
      const el = resolveEl(elOrId);
      if (!el) return null;
      const prev = meta.get(el) || {};
      const cfg = Object.assign({ closeOnBackdrop: true, display: 'flex' }, prev.cfg, opts || {});
      if (el.style) el.style.zIndex = Z_MODAL;
      if (typeof el.setAttribute === 'function') {
        el.setAttribute('role', 'dialog');
        el.setAttribute('aria-modal', 'true');
      }
      if (cfg.size) applySize(el, cfg.size);

      if (!prev.backdropBound && typeof el.addEventListener === 'function') {
        el.addEventListener('click', function (e) {
          const cur = meta.get(el);
          if (!cur || cur.cfg.closeOnBackdrop === false) return;
          if (e && e.target === el) close(el);
        });
        prev.backdropBound = true;
      }
      meta.set(el, { cfg, backdropBound: Boolean(prev.backdropBound) });
      return el;
    }

    function open(elOrId, opts) {
      const el = enhance(elOrId, opts);
      if (!el) return false;
      ensureKeydownListener();
      const cfg = (meta.get(el) || {}).cfg || {};
      const idx = stack.findIndex(function (item) { return item.el === el; });
      let entry;
      if (idx >= 0) {
        entry = stack.splice(idx, 1)[0];
        entry.cfg = cfg;
      } else {
        const prevFocus = d && d.activeElement ? d.activeElement : null;
        entry = { el, prevFocus, cfg };
      }
      stack.push(entry);

      if (el.style) el.style.display = cfg.display || 'flex';
      if (el.classList && typeof el.classList.add === 'function') el.classList.add('open');
      if (typeof el.setAttribute === 'function') el.setAttribute('aria-hidden', 'false');
      focusInside(el);
      if (typeof cfg.onOpen === 'function') {
        try { cfg.onOpen(el); } catch (_) { /* 回调异常不阻断打开 */ }
      }
      return true;
    }

    function close(elOrId) {
      const el = elOrId == null ? top() : resolveEl(elOrId);
      if (!el) return false;
      const idx = stack.findIndex(function (item) { return item.el === el; });
      const entry = idx >= 0 ? stack.splice(idx, 1)[0] : null;
      if (el.style) el.style.display = 'none';
      if (el.classList && typeof el.classList.remove === 'function') el.classList.remove('open');
      if (typeof el.setAttribute === 'function') el.setAttribute('aria-hidden', 'true');
      if (entry) {
        restoreFocus(entry.prevFocus);
        if (entry.cfg && typeof entry.cfg.onClose === 'function') {
          try { entry.cfg.onClose(el); } catch (_) { /* 回调异常不阻断关闭 */ }
        }
        return true;
      }
      return false;
    }

    function closeTop() {
      if (stack.length === 0) return false;
      return close(stack[stack.length - 1].el);
    }

    function top() {
      return stack.length > 0 ? stack[stack.length - 1].el : null;
    }

    return {
      SIZES,
      Z_MODAL,
      open,
      close,
      closeTop,
      top,
      enhance,
      createModalKit,
    };
  }

  return createModalKit(root && root.document, root);
});
