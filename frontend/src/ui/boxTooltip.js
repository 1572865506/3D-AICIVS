/**
 * boxTooltip.js — 3D 视口极简 2 行悬停气泡（150ms 防抖 + 旋转/拖拽零闪烁 + transform 定位）
 * 挂载 window.BoxTooltip。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.BoxTooltip = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STYLE_ID = 'ux-box-tooltip-style', SHOW_DEBOUNCE_MS = 150, ORBIT_COOLDOWN_MS = 300;
  const CSS = `
    #box-tooltip.bt-minimal{position:fixed;top:0;left:0;right:auto;bottom:auto;width:auto;min-width:10.5rem;max-width:16.25rem;padding:var(--ui-space-2) var(--ui-space-3);border-radius:var(--ui-radius-md);background:var(--ui-hud-bg);backdrop-filter:var(--ui-blur-hud);-webkit-backdrop-filter:var(--ui-blur-hud);color:var(--ui-hud-text);border:1px solid var(--ui-hud-border);box-shadow:var(--ui-shadow-hud);pointer-events:none;z-index:var(--z-tooltip);will-change:transform;display:none;}
    #box-tooltip.bt-minimal.visible{display:block;opacity:1;}
    .bt-row1{display:flex;align-items:center;gap:var(--ui-space-1);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);line-height:var(--ui-leading-tight);color:var(--ui-hud-text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .bt-dot{width:0.5rem;height:0.5rem;border-radius:50%;flex:0 0 0.5rem;}
    .bt-sku{color:var(--ui-hud-accent);font-family:var(--ui-font-mono);font-size:var(--ui-text-xs);}
    .bt-name{color:var(--ui-hud-text);font-weight:var(--ui-weight-semibold);overflow:hidden;text-overflow:ellipsis;}
    .bt-row2{margin-top:var(--ui-space-1);font-size:var(--ui-text-xs);color:var(--ui-hud-muted);font-family:var(--ui-font-mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
  `;

  function isTouchDevice(win) {
    if (!win) return false;
    try { if (win.matchMedia && win.matchMedia('(pointer: coarse)').matches) return true; } catch (_e) {}
    return Boolean(win.navigator && win.navigator.maxTouchPoints > 0 && win.matchMedia && !win.matchMedia('(pointer: fine)').matches);
  }

  function createBoxTooltip(win) {
    const doc = win && win.document;
    let el = null, showTimer = null, cooldownTimer = null;
    let interacting = false, coolingDown = false, visible = false;
    let currentKey = null, pendingKey = null, pointerX = 0, pointerY = 0, isSelectedFn = null;
    const touchDisabled = isTouchDevice(win);

    function ensureEl() {
      if (!doc || !doc.body || typeof doc.createElement !== 'function') return null;
      if (doc.head && !doc.getElementById(STYLE_ID)) {
        const st = doc.createElement('style'); st.id = STYLE_ID; st.textContent = CSS; doc.head.appendChild(st);
      }
      if (!el) {
        el = doc.getElementById('box-tooltip');
        if (el) {
          el.classList.add('bt-minimal', 'box-tooltip-layer');
          el.innerHTML = '<div class="bt-row1"><span class="bt-dot"></span><span class="bt-sku"></span><span class="bt-name"></span></div><div class="bt-row2"></div>';
        }
      }
      return el;
    }

    function updatePosition(x, y) {
      pointerX = Number(x || 0); pointerY = Number(y || 0);
      if (!el || !visible) return;
      const vw = (win && win.innerWidth) || 1280, vh = (win && win.innerHeight) || 720;
      const tx = Math.max(12, Math.min(vw - (el.offsetWidth || 220) - 12, pointerX + 14));
      const ty = Math.max(12, Math.min(vh - (el.offsetHeight || 50) - 12, pointerY + 14));
      el.style.transform = 'translate3d(' + Math.round(tx) + 'px,' + Math.round(ty) + 'px,0)';
    }

    function hide() {
      if (showTimer) { clearTimeout(showTimer); showTimer = null; }
      pendingKey = null; visible = false;
      if (el) { el.classList.remove('visible', 'active'); el.style.display = 'none'; }
    }

    function renderContent(info) {
      const node = ensureEl();
      if (!node) return;
      const dot = node.querySelector('.bt-dot'), sku = node.querySelector('.bt-sku'), name = node.querySelector('.bt-name'), row2 = node.querySelector('.bt-row2');
      if (dot) dot.style.background = info.color || '#38bdf8';
      if (sku) sku.textContent = info.sku || '';
      if (name) name.textContent = info.name ? ('· ' + info.name) : '';
      if (row2) row2.textContent = [info.dim, info.weight].filter(Boolean).join(' · ');
    }

    function hover(key, info, clientX, clientY) {
      if (touchDisabled) return;
      if (clientX !== undefined && clientY !== undefined) { pointerX = clientX; pointerY = clientY; }
      if (interacting || coolingDown || !key || !info || (typeof isSelectedFn === 'function' && isSelectedFn(info))) { hide(); return; }
      if (visible && currentKey === key) { updatePosition(pointerX, pointerY); return; }
      if (pendingKey === key && showTimer) return;
      if (showTimer) { clearTimeout(showTimer); showTimer = null; }
      pendingKey = key;
      showTimer = setTimeout(function () {
        showTimer = null;
        if (interacting || coolingDown || pendingKey !== key || (typeof isSelectedFn === 'function' && isSelectedFn(info))) { hide(); return; }
        const node = ensureEl();
        if (!node) return;
        if (currentKey !== key) { renderContent(info); currentKey = key; }
        visible = true; node.style.display = 'block'; node.classList.add('visible');
        updatePosition(pointerX, pointerY);
      }, SHOW_DEBOUNCE_MS);
    }

    function setInteracting(active) {
      interacting = Boolean(active);
      if (interacting) {
        if (cooldownTimer) { clearTimeout(cooldownTimer); cooldownTimer = null; }
        coolingDown = false; hide();
      } else {
        coolingDown = true;
        if (cooldownTimer) clearTimeout(cooldownTimer);
        cooldownTimer = setTimeout(function () { coolingDown = false; cooldownTimer = null; }, ORBIT_COOLDOWN_MS);
      }
    }

    function bindInteractions(opts) {
      const o = opts || {};
      if (typeof o.isSelected === 'function') isSelectedFn = o.isSelected;
      if (o.controls && typeof o.controls.addEventListener === 'function') {
        o.controls.addEventListener('start', function () { setInteracting(true); });
        o.controls.addEventListener('end', function () { setInteracting(false); });
      }
      if (o.canvas && typeof o.canvas.addEventListener === 'function') {
        o.canvas.addEventListener('pointerdown', function () { setInteracting(true); }, { passive: true });
        o.canvas.addEventListener('wheel', function () { setInteracting(true); setInteracting(false); }, { passive: true });
      }
      if (win && typeof win.addEventListener === 'function') {
        win.addEventListener('pointerup', function () { if (interacting) setInteracting(false); }, { passive: true });
      }
    }

    return { hover, move: updatePosition, hide, setInteracting, bindInteractions, isVisible: function () { return visible; }, createBoxTooltip };
  }

  return createBoxTooltip(root);
});
