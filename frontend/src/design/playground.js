/**
 * playground.js — frontend/design-system.html 组件库预览页交互驱动脚本
 *
 * 用途：
 * - 渲染色卡、字阶、圆角、Z-Index、分辨率档位表与 Rem 实时标尺；
 * - 绑定倍率切换器、Tabs、分段器、进度条、ModalKit、Toast 栈与下拉菜单交互。
 */
(function (root) {
  'use strict';

  const doc = root.document;
  if (!doc) return;

  const SWATCHES = [
    { name: 'Accent Primary', token: '--ui-accent', hex: '#2563eb' },
    { name: 'Accent Hover', token: '--ui-accent-hover', hex: '#1d4ed8' },
    { name: 'Slate 900', token: '--ui-slate-900', hex: '#0f172a' },
    { name: 'Slate 500', token: '--ui-slate-500', hex: '#64748b' },
    { name: 'Success', token: '--ui-success', hex: '#059669' },
    { name: 'Warning', token: '--ui-warning', hex: '#d97706' },
    { name: 'Danger', token: '--ui-danger', hex: '#dc2626' },
    { name: 'Info', token: '--ui-info', hex: '#0284c7' },
    { name: 'Canvas BG', token: '--ui-bg-canvas', hex: '#dce5ef' },
    { name: 'HUD Surface', token: '--ui-hud-bg', hex: 'rgba(15,23,42,.92)' },
  ];

  const TYPE_LEVELS = [
    { name: '2xl (1.5rem / 24px)', cls: 'font-size:var(--ui-text-2xl);font-weight:800;', sample: '3D-AICIVS 88.4%' },
    { name: 'xl (1.25rem / 20px)', cls: 'font-size:var(--ui-text-xl);font-weight:800;', sample: '弹窗标题与主标题' },
    { name: 'lg (1rem / 16px)', cls: 'font-size:var(--ui-text-lg);font-weight:700;', sample: '卡片标题与区块标题' },
    { name: 'md (0.875rem / 14px)', cls: 'font-size:var(--ui-text-md);font-weight:600;', sample: '正文、输入框与检查器内容' },
    { name: 'sm (0.8125rem / 13px)', cls: 'font-size:var(--ui-text-sm);font-weight:600;', sample: '标准按钮、表单与表格正文' },
    { name: 'xs (0.75rem / 12px)', cls: 'font-size:var(--ui-text-xs);font-weight:700;', sample: '标签、徽章与辅助说明' },
  ];

  function renderScaleMeter() {
    const vs = root.ViewportScale;
    const state = vs ? vs.getState() : { vw: root.innerWidth, vh: root.innerHeight, scale: 1, tier: '1x', rootFontPx: 16, mode: 'auto', layout: 'wide', layoutH: 'normal', layoutW: root.innerWidth, layoutHeight: root.innerHeight };
    const meter = doc.getElementById('ds-scale-meter');
    if (meter) {
      meter.textContent = '视口: ' + state.vw + '×' + state.vh + ' · 模式: ' + state.mode + ' · 倍率: ' + state.scale + 'x · 1rem = ' + state.rootFontPx + 'px';
    }
    const badge = doc.getElementById('ds-tier-badge');
    if (badge) badge.textContent = '当前档位: ' + state.tier + ' (' + state.scale + 'x)';
    const layoutMeter = ensureLayoutMeter();
    if (layoutMeter) {
      layoutMeter.textContent = '布局档位: ' + (state.layout || '-') + ' / ' + (state.layoutH || '-') +
        ' · 设计像素: ' + (state.layoutW || '-') + '×' + (state.layoutHeight || '-') +
        '（视口 ÷ 倍率，供 :root[data-layout] 选择器收紧布局）';
    }
    renderTierTable(state);
    renderRemRuler(state);
  }

  /** 布局档位读数行：优先复用页面上的 #ds-layout-meter，缺失时紧邻倍率读数行动态插入 */
  function ensureLayoutMeter() {
    const existing = doc.getElementById('ds-layout-meter');
    if (existing) return existing;
    const anchor = doc.getElementById('ds-scale-meter');
    if (!anchor || !anchor.parentNode) return null;
    const row = doc.createElement('div');
    row.id = 'ds-layout-meter';
    row.className = anchor.className || '';
    anchor.parentNode.insertBefore(row, anchor.nextSibling);
    return row;
  }

  function renderTierTable(state) {
    const tbody = doc.querySelector('#ds-tier-table tbody');
    const vs = root.ViewportScale;
    if (!tbody || !vs) return;
    tbody.innerHTML = '';
    vs.TIER_TABLE.forEach(function (row) {
      const tr = doc.createElement('tr');
      const active = row.tier === state.tier;
      if (active) tr.style.background = 'var(--ui-accent-subtle)';
      const ratioText = row.maxRatio === Infinity ? ('≥ ' + row.minRatio) : (row.minRatio + ' ~ ' + row.maxRatio);
      const pxVal = (16 * parseFloat(row.scale)) + 'px';
      [row.tier + (active ? ' (当前)' : ''), row.label, ratioText, row.scale, pxVal].forEach(function (val, idx) {
        const td = doc.createElement('td');
        if (idx >= 2) td.className = 'ui-mono';
        if (active && idx === 0) td.style.fontWeight = '800';
        td.textContent = val;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  function renderRemRuler(state) {
    const host = doc.getElementById('ds-rem-ruler');
    if (!host) return;
    host.innerHTML = '';
    [1, 2, 4, 8, 16].forEach(function (rems) {
      const row = doc.createElement('div');
      row.className = 'ds-ruler-row';
      const label = doc.createElement('span');
      label.className = 'ui-mono ui-hint';
      label.style.width = '9.5rem';
      label.textContent = rems + 'rem = ' + Number((rems * state.rootFontPx).toFixed(1)) + 'px';
      const bar = doc.createElement('div');
      bar.className = 'ds-ruler-bar';
      bar.style.width = rems + 'rem';
      row.appendChild(label);
      row.appendChild(bar);
      host.appendChild(row);
    });
  }

  function renderTokensSection() {
    const swatchHost = doc.getElementById('ds-swatch-host');
    if (swatchHost) {
      SWATCHES.forEach(function (sw) {
        const card = doc.createElement('div');
        card.className = 'ds-swatch';
        const chip = doc.createElement('div');
        chip.className = 'ds-swatch-chip';
        chip.style.background = 'var(' + sw.token + ')';
        const meta = doc.createElement('div');
        meta.innerHTML = '<div class="ui-label">' + sw.name + '</div><div class="ui-mono ui-hint">' + sw.token + ' · ' + sw.hex + '</div>';
        card.appendChild(chip);
        card.appendChild(meta);
        swatchHost.appendChild(card);
      });
    }

    const typeHost = doc.getElementById('ds-type-scale');
    if (typeHost) {
      typeHost.innerHTML = '<div class="ui-label" style="margin-bottom:0.5rem;">6 级字阶样板</div>';
      TYPE_LEVELS.forEach(function (item) {
        const row = doc.createElement('div');
        row.style.cssText = 'display:flex;align-items:baseline;justify-content:space-between;gap:0.5rem;padding:0.25rem 0;border-bottom:1px dashed var(--ui-border-subtle);';
        const left = doc.createElement('span');
        left.style.cssText = item.cls;
        left.textContent = item.sample;
        const right = doc.createElement('span');
        right.className = 'ui-mono ui-hint';
        right.textContent = item.name;
        row.appendChild(left);
        row.appendChild(right);
        typeHost.appendChild(row);
      });
    }

    const rzHost = doc.getElementById('ds-radius-z-scale');
    if (rzHost) {
      rzHost.innerHTML =
        '<div class="ui-label" style="margin-bottom:0.5rem;">圆角 & Z-Index 层级规范</div>' +
        '<div class="ds-row" style="margin-bottom:0.75rem;">' +
          '<span class="ui-badge" style="border-radius:var(--ui-radius-sm)">sm 6px</span>' +
          '<span class="ui-badge" style="border-radius:var(--ui-radius-md)">md 8px</span>' +
          '<span class="ui-badge" style="border-radius:var(--ui-radius-lg)">lg 12px</span>' +
          '<span class="ui-badge" style="border-radius:var(--ui-radius-pill)">pill</span>' +
        '</div>' +
        '<div class="ui-kv">' +
          '<div class="ui-kv-cell"><div class="ui-kv-k">--z-canvas / --z-dock</div><div class="ui-kv-v ui-mono">0 / 100</div></div>' +
          '<div class="ui-kv-cell"><div class="ui-kv-k">--z-inspector / --z-popover</div><div class="ui-kv-v ui-mono">200 / 300</div></div>' +
          '<div class="ui-kv-cell"><div class="ui-kv-k">--z-toast / --z-modal</div><div class="ui-kv-v ui-mono">400 / 500</div></div>' +
          '<div class="ui-kv-cell"><div class="ui-kv-k">--z-tooltip</div><div class="ui-kv-v ui-mono">600</div></div>' +
        '</div>';
    }
  }

  function bindInteractiveDemos() {
    const slot = doc.getElementById('ds-scale-switcher-slot');
    if (slot && root.UIKit) {
      slot.appendChild(root.UIKit.createScaleSwitcher({ onChange: renderScaleMeter }));
    }

    const emptyHost = doc.getElementById('ds-empty-host');
    if (emptyHost && root.UIKit) {
      emptyHost.appendChild(root.UIKit.createEmptyState({
        title: '尚未导入装柜货单',
        description: '支持拖拽或点击上传 Excel / CSV 清单，系统将自动识别尺寸、重量与约束规则。',
        action: root.UIKit.createButton({ label: '加载演示货单', variant: 'primary', size: 'sm' }),
      }));
    }

    const progHost = doc.getElementById('ds-prog-host');
    const progSlider = doc.getElementById('ds-prog-slider');
    const progVal = doc.getElementById('ds-prog-val');
    function drawProgress(val) {
      if (!progHost || !root.UIKit) return;
      progHost.innerHTML = '';
      const tone = val >= 80 ? 'success' : (val >= 50 ? 'warning' : 'danger');
      progHost.appendChild(root.UIKit.createProgress({ value: val, tone }));
      if (progVal) progVal.textContent = val + '%';
    }
    drawProgress(84);
    if (progSlider) progSlider.addEventListener('input', function () { drawProgress(Number(progSlider.value)); });

    const tabs = doc.getElementById('ds-tabs-demo');
    const tabPanel = doc.getElementById('ds-tab-panel');
    if (tabs) {
      tabs.addEventListener('click', function (e) {
        const btn = e.target && e.target.closest('.ui-tab');
        if (!btn) return;
        tabs.querySelectorAll('.ui-tab').forEach(function (b) { b.classList.toggle('is-active', b === btn); });
        if (tabPanel) tabPanel.textContent = '当前激活页签：' + btn.textContent;
      });
    }

    const seg = doc.getElementById('ds-seg-demo');
    if (seg) {
      seg.addEventListener('click', function (e) {
        const btn = e.target && e.target.closest('.ui-seg-btn');
        if (!btn) return;
        seg.querySelectorAll('.ui-seg-btn').forEach(function (b) { b.classList.toggle('is-active', b === btn); });
      });
    }

    doc.querySelectorAll('[data-ds-modal]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        const size = btn.getAttribute('data-ds-modal');
        const title = doc.getElementById('ds-modal-title');
        if (title) title.textContent = '模态框预览 · 尺寸档位 ' + String(size).toUpperCase();
        if (root.ModalKit) root.ModalKit.open('ds-modal', { size });
      });
    });
    ['ds-modal-x', 'ds-modal-cancel', 'ds-modal-ok'].forEach(function (id) {
      const el = doc.getElementById(id);
      if (el) el.addEventListener('click', function () { if (root.ModalKit) root.ModalKit.close('ds-modal'); });
    });

    const toastStack = doc.getElementById('ds-toast-stack');
    doc.querySelectorAll('[data-ds-toast]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        if (!toastStack) return;
        const tone = btn.getAttribute('data-ds-toast');
        const item = doc.createElement('div');
        item.className = 'ui-toast ui-toast--' + tone;
        item.textContent = '通知示例 (' + tone.toUpperCase() + ') · 所有浮层均遵循 var(--z-toast) 与等比缩放';
        toastStack.appendChild(item);
        setTimeout(function () { if (item.parentNode) item.parentNode.removeChild(item); }, 2600);
      });
    });

    const bannerHost = doc.getElementById('ds-banner-host');
    const toggleBanner = doc.getElementById('ds-toggle-banner');
    const closeBanner = doc.getElementById('ds-close-banner');
    if (toggleBanner && bannerHost) toggleBanner.addEventListener('click', function () { bannerHost.hidden = !bannerHost.hidden; });
    if (closeBanner && bannerHost) closeBanner.addEventListener('click', function () { bannerHost.hidden = true; });

    const ddBtn = doc.getElementById('ds-dropdown-btn');
    const ddMenu = doc.getElementById('ds-dropdown-menu');
    if (ddBtn && ddMenu) {
      ddBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        ddMenu.classList.toggle('open');
      });
      doc.addEventListener('click', function () { ddMenu.classList.remove('open'); });
    }

    const iconsGrid = doc.getElementById('ds-icons-grid');
    const iconSizeSeg = doc.getElementById('ds-icon-size-seg');
    let iconSize = 'sm';
    function drawIcons() {
      if (!iconsGrid || !root.UIIcons) return;
      iconsGrid.innerHTML = '';
      root.UIIcons.NAMES.forEach(function (name) {
        const card = doc.createElement('button');
        card.type = 'button';
        card.className = 'ds-icon-card';
        const iconNode = root.UIIcons.createIcon(name, { size: iconSize }, doc);
        const label = doc.createElement('span');
        label.className = 'ui-mono ui-hint';
        label.textContent = name;
        if (iconNode) card.appendChild(iconNode);
        card.appendChild(label);
        card.addEventListener('click', function () {
          if (root.navigator && root.navigator.clipboard && root.navigator.clipboard.writeText) {
            root.navigator.clipboard.writeText(name).catch(function () {});
          }
          if (toastStack) {
            const t = doc.createElement('div');
            t.className = 'ui-toast ui-toast--info';
            t.textContent = '已复制图标名：' + name + ' (' + iconSize + ')';
            toastStack.appendChild(t);
            setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, 1800);
          }
        });
        iconsGrid.appendChild(card);
      });
    }
    drawIcons();
    if (iconSizeSeg) {
      iconSizeSeg.addEventListener('click', function (e) {
        const btn = e.target && e.target.closest('.ui-seg-btn');
        if (!btn) return;
        iconSize = btn.getAttribute('data-icon-size') || 'sm';
        iconSizeSeg.querySelectorAll('.ui-seg-btn').forEach(function (b) { b.classList.toggle('is-active', b === btn); });
        drawIcons();
      });
    }
  }

  root.addEventListener('aicivs:scalechange', renderScaleMeter);
  root.addEventListener('resize', renderScaleMeter);
  doc.addEventListener('DOMContentLoaded', function () {
    renderTokensSection();
    bindInteractiveDemos();
    if (root.UIIcons && typeof root.UIIcons.hydrate === 'function') root.UIIcons.hydrate(doc);
    renderScaleMeter();
  });
})(window);
