/**
 * toolbarOverflow.js — 底栏 narrow/mini 档溢出操作「更多」菜单控制器
 *
 * 用途：
 * - 在 data-layout="narrow" | "mini" 时，将底栏带有 [data-overflow-item] 的次高频操作收纳进 #dock-more-menu；
 * - 点击菜单项时直接代理触发原按钮行为，保留所有原始 DOM ID、快捷键与业务回调。
 *
 * 导出：UMD 挂载 window.ToolbarOverflow（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ToolbarOverflow = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  function initDockOverflow(opts) {
    const doc = (opts && opts.document) || (root && root.document) || null;
    if (!doc) return null;
    const o = opts || {};
    const trigger = doc.getElementById(o.triggerId || 'btn-dock-more');
    const menu = doc.getElementById(o.menuId || 'dock-more-menu');
    const dock = doc.querySelector(o.dockSelector || '.bottom-island');
    if (!trigger || !menu || !dock) return null;

    function closeMenu() {
      menu.classList.remove('open');
      trigger.setAttribute('aria-expanded', 'false');
    }

    function renderItems() {
      const items = dock.querySelectorAll('[data-overflow-item]');
      menu.innerHTML = '';
      for (let i = 0; i < items.length; i++) {
        const src = items[i];
        const targetBtn = src.tagName === 'BUTTON' ? src : (src.querySelector('button') || src);
        const label = String(targetBtn.textContent || '').replace(/\s+/g, ' ').trim();
        const iconName = src.getAttribute('data-overflow-icon') || '';
        const btn = doc.createElement('button');
        btn.type = 'button';
        btn.className = 'ui-menu-item';
        btn.setAttribute('role', 'menuitem');
        if (targetBtn.classList && targetBtn.classList.contains('active')) {
          btn.classList.add('is-active');
        }
        if (iconName && root.UIIcons && typeof root.UIIcons.createIcon === 'function') {
          const iconEl = root.UIIcons.createIcon(iconName, { size: 'sm' }, doc);
          if (iconEl) btn.appendChild(iconEl);
        }
        const span = doc.createElement('span');
        span.textContent = label || targetBtn.id || '操作';
        btn.appendChild(span);
        btn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          closeMenu();
          if (typeof targetBtn.click === 'function') targetBtn.click();
        });
        menu.appendChild(btn);
      }
    }

    trigger.addEventListener('click', function (ev) {
      ev.stopPropagation();
      const willOpen = !menu.classList.contains('open');
      if (willOpen) renderItems();
      menu.classList.toggle('open', willOpen);
      trigger.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });

    doc.addEventListener('click', function (ev) {
      if (!menu.classList.contains('open')) return;
      if (trigger.contains(ev.target) || menu.contains(ev.target)) return;
      closeMenu();
    });

    doc.addEventListener('keydown', function (ev) {
      if (ev && ev.key === 'Escape' && menu.classList.contains('open')) closeMenu();
    });

    return { renderItems, closeMenu };
  }

  if (root && root.document) {
    if (root.document.readyState === 'loading') {
      root.document.addEventListener('DOMContentLoaded', function () { initDockOverflow(); });
    } else {
      initDockOverflow();
    }
  }

  return { initDockOverflow };
});
