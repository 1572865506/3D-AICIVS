/**
 * viewportScale.js — 1920×1080 基准多分辨率等比缩放引擎 + 布局档位
 *
 * 用途：
 * - 以 1920×1080 为 1x 基准（1rem = 16px），根据当前逻辑视口尺寸与倍率档位动态设置根字号；
 * - 自动阶梯倍率：ratio < 1.25 固定 1x（小屏不缩小）；1.25~1.75 → 1.5x；1.75~2.5 → 2x；
 *   2.5~3.5 → 3x；≥ 3.5 → 4x。另支持手动覆盖（URL ?scale= / localStorage / setMode）；
 * - 布局档位：按"缩放后的设计像素"（lw = vw / scale，lh = vh / scale）给出
 *   layout（wide ≥1760 / regular ≥1440 / narrow ≥1024 / mini <1024）与
 *   layoutH（short = lh <860，否则 normal），写入 <html data-layout> / <html data-layout-h>，
 *   供 CSS 用属性选择器收紧布局，替代 max-width 断点；
 * - 仅驱动 rem UI 体系，绝不缩放 WebGL 画布，确保 Three.js 拾取坐标与渲染清晰度精确无偏。
 *
 * 导出：UMD 挂载 window.ViewportScale（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ViewportScale = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const BASE_WIDTH = 1920;
  const BASE_HEIGHT = 1080;
  const BASE_FONT_PX = 16;
  const STORAGE_KEY = 'aicivs_ui_scale_mode';
  const VALID_MODES = Object.freeze(['auto', '1', '1.5', '2', '3', '4']);
  const TIER_TABLE = Object.freeze([
    { tier: '1x', label: '1080P 基准及以下 (≤1920×1080)', minRatio: 0, maxRatio: 1.25, scale: '1x' },
    { tier: '1.5x', label: '2K 屏 (2560×1440)', minRatio: 1.25, maxRatio: 1.75, scale: '1.5x' },
    { tier: '2x', label: '4K 屏 (3840×2160)', minRatio: 1.75, maxRatio: 2.5, scale: '2x' },
    { tier: '3x', label: '5K/6K 屏 (5760×3240)', minRatio: 2.5, maxRatio: 3.5, scale: '3x' },
    { tier: '4x', label: '8K 超大屏 (7680×4320)', minRatio: 3.5, maxRatio: Infinity, scale: '4x' },
  ]);

  // 布局宽度档阈值：按缩放后的设计像素宽度（vw / scale）判定
  const LAYOUT_WIDE_MIN = 1760;
  const LAYOUT_REGULAR_MIN = 1440;
  const LAYOUT_NARROW_MIN = 1024;
  // 布局高度档阈值：按缩放后的设计像素高度（vh / scale）判定
  const LAYOUT_SHORT_MAX = 860;

  const LAYOUT_TABLE = Object.freeze([
    { layout: 'wide', label: '宽屏 (≥1760 设计像素)', minWidth: LAYOUT_WIDE_MIN, maxWidth: Infinity },
    { layout: 'regular', label: '标准 (1440~1759)', minWidth: LAYOUT_REGULAR_MIN, maxWidth: LAYOUT_WIDE_MIN },
    { layout: 'narrow', label: '窄屏 (1024~1439)', minWidth: LAYOUT_NARROW_MIN, maxWidth: LAYOUT_REGULAR_MIN },
    { layout: 'mini', label: '超窄 (<1024)', minWidth: 0, maxWidth: LAYOUT_NARROW_MIN },
  ]);

  const LAYOUT_H_TABLE = Object.freeze([
    { layoutH: 'short', label: '矮屏 (<860 设计像素)', minHeight: 0, maxHeight: LAYOUT_SHORT_MAX },
    { layoutH: 'normal', label: '常规高度 (≥860)', minHeight: LAYOUT_SHORT_MAX, maxHeight: Infinity },
  ]);

  function normalizeMode(raw) {
    if (raw === undefined || raw === null) return null;
    let s = String(raw).trim().toLowerCase();
    if (s.endsWith('x')) s = s.slice(0, -1);
    return VALID_MODES.indexOf(s) >= 0 ? s : null;
  }

  /**
   * 按缩放后的设计像素宽高计算布局档位。
   * @param {number} lw 设计像素宽（vw / scale）
   * @param {number} lh 设计像素高（vh / scale）
   * @returns {{layout: string, layoutH: string, layoutW: number, layoutHeight: number}}
   */
  function computeLayout(lw, lh) {
    const w = Math.max(1, Number(lw) || 1);
    const h = Math.max(1, Number(lh) || 1);
    let layout = 'mini';
    if (w >= LAYOUT_WIDE_MIN) layout = 'wide';
    else if (w >= LAYOUT_REGULAR_MIN) layout = 'regular';
    else if (w >= LAYOUT_NARROW_MIN) layout = 'narrow';
    return {
      layout,
      layoutH: h < LAYOUT_SHORT_MAX ? 'short' : 'normal',
      layoutW: Math.round(w),
      layoutHeight: Math.round(h),
    };
  }

  function computeScale(vw, vh, mode) {
    const w = Math.max(320, Number(vw) || BASE_WIDTH);
    const h = Math.max(240, Number(vh) || BASE_HEIGHT);
    const ratio = Math.min(w / BASE_WIDTH, h / BASE_HEIGHT);
    const resolvedMode = normalizeMode(mode) || 'auto';

    if (resolvedMode !== 'auto') {
      const fixed = Number(resolvedMode);
      const fixedLayout = computeLayout(w / fixed, h / fixed);
      return {
        mode: resolvedMode,
        scale: fixed,
        tier: resolvedMode + 'x',
        ratio: Number(ratio.toFixed(4)),
        rootFontPx: Number((BASE_FONT_PX * fixed).toFixed(2)),
        vw: w,
        vh: h,
        ...fixedLayout,
      };
    }

    let scale = 1;
    let tier = '1x';
    if (ratio < 1.25) {
      // 小屏固定 1x，不再缩小：放不下的部分交由布局档位收紧
      scale = 1;
      tier = '1x';
    } else if (ratio < 1.75) {
      scale = 1.5;
      tier = '1.5x';
    } else if (ratio < 2.5) {
      scale = 2;
      tier = '2x';
    } else if (ratio < 3.5) {
      scale = 3;
      tier = '3x';
    } else {
      scale = 4;
      tier = '4x';
    }

    return {
      mode: 'auto',
      scale,
      tier,
      ratio: Number(ratio.toFixed(4)),
      rootFontPx: Number((BASE_FONT_PX * scale).toFixed(2)),
      vw: w,
      vh: h,
      ...computeLayout(w / scale, h / scale),
    };
  }

  function createViewportScale(win, doc) {
    const w = win || root || null;
    const d = doc || (w && w.document) || null;
    let currentMode = 'auto';
    let lastState = computeScale(BASE_WIDTH, BASE_HEIGHT, 'auto');
    let rafId = null;
    let bound = false;

    function readInitialMode() {
      try {
        const search = w && w.location && w.location.search ? w.location.search : '';
        if (search && typeof URLSearchParams === 'function') {
          const fromQuery = normalizeMode(new URLSearchParams(search).get('scale'));
          if (fromQuery) return fromQuery;
        }
      } catch (_) {}
      try {
        if (w && w.localStorage && typeof w.localStorage.getItem === 'function') {
          const fromStore = normalizeMode(w.localStorage.getItem(STORAGE_KEY));
          if (fromStore) return fromStore;
        }
      } catch (_) {}
      return 'auto';
    }

    function persistMode(mode) {
      try {
        if (w && w.localStorage && typeof w.localStorage.setItem === 'function') {
          w.localStorage.setItem(STORAGE_KEY, mode);
        }
      } catch (_) {}
    }

    function dispatchScaleChange(state) {
      if (!w || typeof w.dispatchEvent !== 'function') return;
      const detail = Object.assign({}, state);
      const Ctor = (typeof w.CustomEvent === 'function' && w.CustomEvent) ||
        (typeof CustomEvent === 'function' ? CustomEvent : null);
      const evt = Ctor ? new Ctor('aicivs:scalechange', { detail }) : { type: 'aicivs:scalechange', detail };
      w.dispatchEvent(evt);
    }

    function apply(opts) {
      const o = opts || {};
      const vw = Number(o.vw) || (w && w.innerWidth) || (d && d.documentElement && d.documentElement.clientWidth) || BASE_WIDTH;
      const vh = Number(o.vh) || (w && w.innerHeight) || (d && d.documentElement && d.documentElement.clientHeight) || BASE_HEIGHT;
      const prevScale = lastState.scale;
      const prevTier = lastState.tier;
      const prevMode = lastState.mode;
      const prevLayout = lastState.layout;
      const prevLayoutH = lastState.layoutH;
      const next = computeScale(vw, vh, currentMode);
      lastState = next;

      const rootEl = d && d.documentElement;
      if (rootEl) {
        if (rootEl.style) {
          if (typeof rootEl.style.setProperty === 'function') {
            rootEl.style.setProperty('--ui-scale', String(next.scale));
            rootEl.style.setProperty('--ui-base-font', BASE_FONT_PX + 'px');
          }
          rootEl.style.fontSize = next.rootFontPx + 'px';
        }
        if (typeof rootEl.setAttribute === 'function') {
          rootEl.setAttribute('data-scale-tier', next.tier);
          rootEl.setAttribute('data-scale-mode', next.mode);
          rootEl.setAttribute('data-layout', next.layout);
          rootEl.setAttribute('data-layout-h', next.layoutH);
        }
      }

      if (o.forceEvent || prevScale !== next.scale || prevTier !== next.tier || prevMode !== next.mode ||
        prevLayout !== next.layout || prevLayoutH !== next.layoutH) {
        dispatchScaleChange(next);
      }
      return Object.assign({}, next);
    }

    function scheduleApply() {
      if (w && typeof w.requestAnimationFrame === 'function') {
        if (rafId !== null && typeof w.cancelAnimationFrame === 'function') w.cancelAnimationFrame(rafId);
        rafId = w.requestAnimationFrame(function () {
          rafId = null;
          apply();
        });
      } else {
        apply();
      }
    }

    function setMode(mode) {
      const normalized = normalizeMode(mode) || 'auto';
      currentMode = normalized;
      persistMode(normalized);
      return apply({ forceEvent: true });
    }

    function init() {
      currentMode = readInitialMode();
      const state = apply({ forceEvent: false });
      if (!bound && w && typeof w.addEventListener === 'function') {
        w.addEventListener('resize', scheduleApply, { passive: true });
        bound = true;
      }
      return state;
    }

    function getMode() {
      return currentMode;
    }

    function getScale() {
      return lastState.scale;
    }

    function getState() {
      return Object.assign({}, lastState);
    }

    function px(basePx) {
      const n = Number(basePx);
      if (!Number.isFinite(n)) return 0;
      return Number((n * lastState.scale).toFixed(2));
    }

    return {
      BASE_WIDTH,
      BASE_HEIGHT,
      BASE_FONT_PX,
      STORAGE_KEY,
      VALID_MODES,
      TIER_TABLE,
      LAYOUT_TABLE,
      LAYOUT_H_TABLE,
      normalizeMode,
      computeScale,
      computeLayout,
      init,
      apply,
      setMode,
      getMode,
      getScale,
      getState,
      px,
      createViewportScale,
    };
  }

  const instance = createViewportScale(root, root && root.document);
  if (root && root.document && root.document.documentElement) {
    instance.init();
  }
  return instance;
});
