/**
 * viewportMode.js — 3D 视口互斥交互模式管理器
 *
 * 用途：
 * - 管理 'section' | 'manual' | 'demo' 三种互斥视口模式；
 * - 切换模式时先优雅退出旧模式，再派发 viewport:modechange 自定义事件；
 * - 在顶部安全区渲染 #viewport-mode-banner 横幅，绝不遮挡左右侧边栏。
 *
 * 导出：UMD 挂载 window.ViewportMode（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ViewportMode = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const VALID_MODES = Object.freeze(['section', 'manual', 'demo']);
  const DEFAULT_LABELS = Object.freeze({
    section: '剖面切片模式',
    manual: '手动编辑模式',
    demo: '装箱演示模式',
  });
  const BANNER_ID = 'viewport-mode-banner';
  const BANNER_STYLE = [
    'position: fixed',
    'top: var(--header-bottom, 4.125rem)',
    'left: var(--canvas-left, 1.25rem)',
    'right: var(--canvas-right, 1.25rem)',
    'margin: 0 auto',
    'width: fit-content',
    'z-index: var(--z-popover, 300)',
    'display: flex',
    'align-items: center',
    'gap: 0.625rem',
    'padding: 0.5rem 0.875rem',
    'border-radius: 999px',
    'background: var(--ui-hud-bg, rgba(10, 14, 22, 0.74))',
    'backdrop-filter: var(--ui-blur-hud, blur(1.125rem) saturate(170%))',
    '-webkit-backdrop-filter: var(--ui-blur-hud, blur(1.125rem) saturate(170%))',
    'color: var(--ui-hud-text, #f8fafc)',
    'border: 1px solid var(--ui-hud-border, rgba(255, 255, 255, 0.16))',
    'font-size: var(--ui-text-md, 0.8125rem)',
    'box-shadow: var(--ui-shadow-hud, 0 0.75rem 2rem -0.375rem rgba(2, 6, 23, 0.48))',
  ].join('; ');

  function createViewportMode(win, doc) {
    const w = win || root || null;
    const d = doc || (w && w.document) || null;
    let active = null;

    function dispatchModeChange(from, to, reason) {
      if (!w || typeof w.dispatchEvent !== 'function') return;
      const detail = { from, to, reason };
      const Ctor = (w && typeof w.CustomEvent === 'function' && w.CustomEvent) ||
        (typeof CustomEvent === 'function' ? CustomEvent : null);
      const evt = Ctor ? new Ctor('viewport:modechange', { detail }) : { type: 'viewport:modechange', detail };
      w.dispatchEvent(evt);
    }

    function removeBanner() {
      if (!d || typeof d.getElementById !== 'function') return;
      const el = d.getElementById(BANNER_ID);
      if (el && el.parentNode && typeof el.parentNode.removeChild === 'function') {
        el.parentNode.removeChild(el);
      } else if (el && typeof el.remove === 'function') {
        el.remove();
      }
    }

    function makeBtn(text, onClick, bg) {
      const btn = d.createElement('button');
      btn.type = 'button';
      btn.textContent = text;
      if (btn.style) {
        btn.style.cssText = 'border:none;border-radius:999px;padding:0.25rem 0.625rem;cursor:pointer;font-size:var(--ui-text-sm,0.75rem);font-weight:700;color:#fff;background:' + bg;
      }
      if (typeof btn.addEventListener === 'function') btn.addEventListener('click', onClick);
      return btn;
    }

    function renderBanner(state) {
      if (!d || typeof d.createElement !== 'function' || !d.body) return null;
      removeBanner();
      const banner = d.createElement('div');
      banner.id = BANNER_ID;
      if (typeof banner.setAttribute === 'function') {
        banner.setAttribute('role', 'status');
        banner.setAttribute('data-mode', state.mode);
      }
      if (banner.style) banner.style.cssText = BANNER_STYLE;

      const labelEl = d.createElement('span');
      labelEl.textContent = state.label;
      banner.appendChild(labelEl);

      if (typeof state.onReset === 'function') {
        banner.appendChild(makeBtn('重置', function () {
          try { state.onReset(); } catch (_) { /* 忽略回调异常 */ }
        }, 'var(--ui-slate-600, #475569)'));
      }
      if (typeof state.onPrimary === 'function') {
        banner.appendChild(makeBtn('完成', function () {
          try { state.onPrimary(); } catch (_) { /* 忽略回调异常 */ }
          exit('primary');
        }, 'var(--ui-accent, #2563eb)'));
      }
      banner.appendChild(makeBtn(typeof state.onPrimary === 'function' ? '退出' : '退出 / 完成', function () {
        exit('banner');
      }, 'var(--ui-danger, #dc2626)'));

      d.body.appendChild(banner);
      return banner;
    }

    function enter(mode, opts) {
      if (VALID_MODES.indexOf(mode) === -1) return false;
      const cfg = opts || {};
      const prev = active;
      const from = prev ? prev.mode : null;
      const reason = prev ? (from === mode ? 'reenter' : 'switch') : 'enter';

      if (prev) {
        active = null;
        if (typeof prev.onExit === 'function') {
          try { prev.onExit({ from, to: mode, reason }); } catch (_) { /* 忽略旧模式退出异常 */ }
        }
      }

      active = {
        mode,
        label: cfg.label || DEFAULT_LABELS[mode],
        onExit: typeof cfg.onExit === 'function' ? cfg.onExit : null,
        onPrimary: typeof cfg.onPrimary === 'function' ? cfg.onPrimary : null,
        onReset: typeof cfg.onReset === 'function' ? cfg.onReset : null,
      };
      renderBanner(active);
      dispatchModeChange(from, mode, reason);
      return true;
    }

    function exit(reason) {
      if (!active) return false;
      const prev = active;
      const exitReason = reason || 'user';
      active = null;
      removeBanner();
      if (typeof prev.onExit === 'function') {
        try { prev.onExit({ from: prev.mode, to: null, reason: exitReason }); } catch (_) { /* 忽略退出异常 */ }
      }
      dispatchModeChange(prev.mode, null, exitReason);
      return true;
    }

    function current() {
      return active ? active.mode : null;
    }

    return {
      MODES: VALID_MODES,
      BANNER_ID,
      enter,
      exit,
      current,
      createViewportMode,
    };
  }

  return createViewportMode(root, root && root.document);
});
