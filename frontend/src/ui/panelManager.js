/**
 * panelManager.js
 * 3D 视口互斥工具浮层管理器（剖面切片 / 人工编辑 / 空洞 / 体检 / 动态权重 / 专家评审等）
 * 挂载 window.PanelManager，保证同时仅激活一个互斥工具并支持 Escape 键退出。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.PanelManager = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  function isEditableTarget(target) {
    if (!target) return false;
    const tag = String(target.tagName || '').toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (target.isContentEditable) return true;
    return false;
  }

  function createPanelManager(win) {
    const panels = new Map();
    let lastActiveId = null;
    let escBound = false;

    function safeIsOpen(entry) {
      if (!entry || typeof entry.isOpen !== 'function') return false;
      try {
        return Boolean(entry.isOpen());
      } catch (_) {
        return false;
      }
    }

    function register(panelId, handlers) {
      if (!panelId || !handlers || typeof handlers !== 'object') return false;
      panels.set(String(panelId), {
        open: typeof handlers.open === 'function' ? handlers.open : function () {},
        close: typeof handlers.close === 'function' ? handlers.close : function () {},
        isOpen: typeof handlers.isOpen === 'function' ? handlers.isOpen : function () { return false; },
      });
      return true;
    }

    function syncBodyToolState() {
      const doc = win && win.document;
      if (doc && doc.body && doc.body.classList) doc.body.classList.toggle('right-tool-open', Boolean(activePanel()));
    }

    function close(panelId) {
      const id = String(panelId || ''), entry = panels.get(id);
      if (!entry) return false;
      if (safeIsOpen(entry)) { try { entry.close(); } catch (_) {} }
      if (lastActiveId === id) lastActiveId = null;
      syncBodyToolState();
      return true;
    }

    function closeAll(exceptId) {
      const skip = exceptId ? String(exceptId) : null;
      let closedCount = 0;
      panels.forEach(function (entry, id) {
        if (skip && id === skip) return;
        if (safeIsOpen(entry)) { try { entry.close(); closedCount += 1; } catch (_) {} }
      });
      if (!skip || lastActiveId !== skip) lastActiveId = skip && panels.has(skip) && safeIsOpen(panels.get(skip)) ? skip : null;
      syncBodyToolState();
      return closedCount;
    }

    function open(panelId) {
      const id = String(panelId || ''), entry = panels.get(id);
      if (!entry) return false;
      closeAll(id);
      if (win && win.RightInspector && typeof win.RightInspector.collapse === 'function') {
        try { win.RightInspector.collapse(); } catch (_) {}
      }
      if (!safeIsOpen(entry)) { try { entry.open(); } catch (_) {} }
      lastActiveId = safeIsOpen(entry) ? id : null;
      syncBodyToolState();
      return Boolean(lastActiveId === id);
    }

    function toggle(panelId) {
      const id = String(panelId || '');
      const entry = panels.get(id);
      if (!entry) return false;
      if (safeIsOpen(entry)) {
        close(id);
        return false;
      }
      return open(id);
    }

    function activePanel() {
      if (lastActiveId && panels.has(lastActiveId) && safeIsOpen(panels.get(lastActiveId))) {
        return lastActiveId;
      }
      for (const pair of panels.entries()) {
        if (safeIsOpen(pair[1])) {
          lastActiveId = pair[0];
          return pair[0];
        }
      }
      lastActiveId = null;
      return null;
    }

    function handleKeydown(e) {
      if (!e || e.key !== 'Escape') return;
      if (isEditableTarget(e.target)) return;
      if (activePanel()) {
        closeAll();
      }
    }

    function bindEscapeListener() {
      if (escBound || !win || typeof win.addEventListener !== 'function') return;
      win.addEventListener('keydown', handleKeydown);
      escBound = true;
    }

    bindEscapeListener();

    return {
      register,
      open,
      close,
      toggle,
      closeAll,
      activePanel,
      createPanelManager,
    };
  }

  return createPanelManager(root);
});
