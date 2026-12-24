/**
 * orthoViews.js — 实时 2D 工程正交三视图画布（顶 · 俯视 / 后 · 箱门 / 侧 · 纵深）
 *
 * 用途：在右侧三视图轨道中按真实集装箱净空与装柜坐标实时绘制 2D 正交投影图，
 *       支持高亮/孤立过滤联动、悬停识别与点击切换主 3D 视角或选中 SKU。
 * 被谁调用：index.html 主工作台渲染循环与选箱回调；挂载 window.OrthoViews。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.OrthoViews = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const VIEW_DEFS = {
    top: { axisX: 'L', axisY: 'W', emptyLabel: '顶视投影 · 待计算装柜' },
    rear: { axisX: 'W', axisY: 'H', emptyLabel: '箱门正视 · 待计算装柜' },
    side: { axisX: 'L', axisY: 'H', emptyLabel: '纵深侧视 · 待计算装柜' },
  };

  let canvases = {};
  let callbacks = {};
  let latestPayload = { boxes: [], spec: null, selectedSkus: new Set(), hoveredSku: null };
  let resizeObserver = null;
  const hitRects = { top: [], rear: [], side: [] };

  function cssVar(name, fallback) {
    try {
      const val = root.getComputedStyle(root.document.documentElement).getPropertyValue(name);
      return (val && val.trim()) || fallback;
    } catch (_) {
      return fallback;
    }
  }

  function palette() {
    return {
      bg: cssVar('--ui-bg-subtle', 'whitesmoke'),
      cardBg: cssVar('--ui-bg-surface', 'white'),
      grid: cssVar('--ui-border-subtle', 'gainsboro'),
      frame: cssVar('--ui-border-strong', 'silver'),
      text: cssVar('--ui-text-muted', 'gray'),
      accent: cssVar('--ui-accent', 'black'),
      stroke: cssVar('--ui-slate-800', 'dimgray'),
    };
  }

  function colorToCss(c) {
    if (typeof c === 'string' && c.trim()) return c;
    if (typeof c === 'number') {
      const r = (c >> 16) & 255, g = (c >> 8) & 255, b = c & 255;
      return 'rgb(' + r + ',' + g + ',' + b + ')';
    }
    if (c && typeof c.getStyle === 'function') return c.getStyle();
    return palette().accent;
  }

  function boxMetrics(boxes, spec) {
    const intL = Number(spec && spec.intL) || 12.032;
    const intW = Number(spec && spec.intW) || 2.352;
    const intH = Number(spec && spec.intH) || 2.698;
    const items = [];
    (boxes || []).forEach((b) => {
      if (!b || b.visible === false) return;
      const u = b.userData || b;
      const rawW = Number(u.rawW || 0);
      const rawH = Number(u.rawH || 0);
      const rawD = Number(u.rawD || 0);
      if (!(rawW > 0 && rawH > 0 && rawD > 0)) return;
      items.push({
        sku: String(u.sku || ''),
        color: colorToCss(u.color),
        x: Number(u.rawX || 0),
        w: rawW,
        y: Number(u.rawY || 0),
        h: rawH,
        z: Number(u.rawZ || 0),
        d: rawD,
      });
    });
    return { intL, intW, intH, items };
  }

  function projectItem(viewKey, it) {
    if (viewKey === 'top') {
      return { rx: it.x, ry: it.z, rw: it.w, rh: it.d, depth: it.y + it.h, flipY: false };
    }
    if (viewKey === 'rear') {
      return { rx: it.z, ry: it.y, rw: it.d, rh: it.h, depth: it.x + it.w, flipY: true };
    }
    return { rx: it.x, ry: it.y, rw: it.w, rh: it.h, depth: it.z + it.d, flipY: true };
  }

  function drawOneView(viewKey) {
    const canvas = canvases[viewKey];
    if (!canvas) return;
    const cw = canvas.clientWidth || 0;
    const ch = canvas.clientHeight || 0;
    if (cw < 20 || ch < 20) return;

    const dpr = Math.min(root.devicePixelRatio || 1, 2);
    const targetW = Math.round(cw * dpr);
    const targetH = Math.round(ch * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const pal = palette();
    ctx.clearRect(0, 0, cw, ch);
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, cw, ch);

    const { intL, intW, intH, items } = boxMetrics(latestPayload.boxes, latestPayload.spec);
    const worldW = viewKey === 'rear' ? intW : intL;
    const worldH = viewKey === 'top' ? intW : intH;

    const padX = 10, padTop = Math.min(8, Math.max(4, Math.round(ch * 0.05))), padBottom = 14;
    const availW = Math.max(20, cw - padX * 2);
    const availH = Math.max(20, ch - padTop - padBottom);
    const scale = Math.min(availW / worldW, availH / worldH);
    const drawW = worldW * scale;
    const drawH = worldH * scale;
    const ox = (cw - drawW) / 2;
    const oy = padTop + (availH - drawH) / 2;

    ctx.fillStyle = pal.cardBg;
    ctx.fillRect(ox, oy, drawW, drawH);

    // 工程标尺网格（4 等分浅灰参考线）
    ctx.strokeStyle = pal.grid;
    ctx.lineWidth = 1;
    for (let i = 1; i < 4; i++) {
      const gx = ox + (drawW * i) / 4;
      const gy = oy + (drawH * i) / 4;
      ctx.beginPath(); ctx.moveTo(gx, oy); ctx.lineTo(gx, oy + drawH); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(ox, gy); ctx.lineTo(ox + drawW, gy); ctx.stroke();
    }

    // 箱体投影绘制（按深度排序）
    const selected = latestPayload.selectedSkus instanceof Set ? latestPayload.selectedSkus : new Set();
    const hovered = latestPayload.hoveredSku || null;
    const hasFilter = selected.size > 0 || Boolean(hovered);

    const projected = items.map((it) => ({ it, p: projectItem(viewKey, it) }))
      .sort((a, b) => a.p.depth - b.p.depth);

    const rects = [];
    for (let i = 0; i < projected.length; i++) {
      const { it, p } = projected[i];
      const px = ox + p.rx * scale;
      const pw = Math.max(1.5, p.rw * scale);
      const ph = Math.max(1.5, p.rh * scale);
      const py = p.flipY ? (oy + drawH - (p.ry + p.rh) * scale) : (oy + p.ry * scale);

      const isActive = (hovered && it.sku === hovered) || selected.has(it.sku);
      ctx.globalAlpha = hasFilter ? (isActive ? 1 : 0.16) : 0.92;
      ctx.fillStyle = it.color;
      ctx.fillRect(px, py, pw, ph);

      ctx.globalAlpha = hasFilter && !isActive ? 0.2 : 0.72;
      ctx.strokeStyle = isActive ? pal.accent : pal.stroke;
      ctx.lineWidth = isActive ? 1.5 : 0.75;
      ctx.strokeRect(px + 0.25, py + 0.25, Math.max(0.5, pw - 0.5), Math.max(0.5, ph - 0.5));
      rects.push({ x: px, y: py, w: pw, h: ph, sku: it.sku });
    }
    ctx.globalAlpha = 1;
    hitRects[viewKey] = rects;

    // 集装箱净空外框与尺度标注
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = pal.frame;
    ctx.lineWidth = 1;
    ctx.strokeRect(ox, oy, drawW, drawH);
    ctx.restore();

    ctx.fillStyle = pal.text;
    ctx.font = '600 10px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'center';
    ctx.fillText(worldW.toFixed(2) + 'm × ' + worldH.toFixed(2) + 'm', cw / 2, ch - 5);

    if (items.length === 0) {
      ctx.fillStyle = pal.text;
      ctx.font = '600 11px sans-serif';
      ctx.fillText(VIEW_DEFS[viewKey].emptyLabel, cw / 2, oy + drawH / 2 + 4);
    }
  }

  function render(payload) {
    if (payload && typeof payload === 'object') {
      latestPayload = {
        boxes: Array.isArray(payload.boxes) ? payload.boxes : latestPayload.boxes,
        spec: payload.spec || latestPayload.spec,
        selectedSkus: payload.selectedSkus || latestPayload.selectedSkus,
        hoveredSku: payload.hoveredSku !== undefined ? payload.hoveredSku : latestPayload.hoveredSku,
      };
    }
    Object.keys(VIEW_DEFS).forEach(drawOneView);
  }

  function hitTest(viewKey, clientX, clientY) {
    const canvas = canvases[viewKey];
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    const list = hitRects[viewKey] || [];
    for (let i = list.length - 1; i >= 0; i--) {
      const r = list[i];
      if (x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) return r.sku;
    }
    return null;
  }

  function bindCanvasEvents(viewKey, canvas) {
    if (!canvas || canvas.dataset.orthoBound === '1') return;
    canvas.dataset.orthoBound = '1';
    canvas.addEventListener('mousemove', (e) => {
      const sku = hitTest(viewKey, e.clientX, e.clientY);
      canvas.style.cursor = sku ? 'pointer' : 'default';
      if (typeof callbacks.onHoverSku === 'function') callbacks.onHoverSku(sku);
    });
    canvas.addEventListener('mouseleave', () => {
      canvas.style.cursor = 'default';
      if (typeof callbacks.onHoverSku === 'function') callbacks.onHoverSku(null);
    });
    canvas.addEventListener('click', (e) => {
      const sku = hitTest(viewKey, e.clientX, e.clientY);
      if (sku && typeof callbacks.onSelectSku === 'function') {
        callbacks.onSelectSku(sku, e);
      } else if (!sku && typeof callbacks.onFocusCamera === 'function') {
        callbacks.onFocusCamera(viewKey === 'rear' ? 'front' : viewKey);
      }
    });
  }

  function init(opts) {
    const o = opts || {};
    canvases = o.canvases || {};
    callbacks = {
      onSelectSku: o.onSelectSku || null,
      onHoverSku: o.onHoverSku || null,
      onFocusCamera: o.onFocusCamera || null,
    };
    if (resizeObserver) resizeObserver.disconnect();
    if (typeof root.ResizeObserver === 'function') {
      resizeObserver = new root.ResizeObserver(() => render());
    }
    Object.keys(VIEW_DEFS).forEach((key) => {
      const c = canvases[key];
      if (!c) return;
      bindCanvasEvents(key, c);
      if (resizeObserver && c.parentElement) resizeObserver.observe(c.parentElement);
    });
    render();
  }

  return { init, render, resize: () => render() };
});
