/**
 * rightInspector.js — S3 右侧统一检查器容器（挂载 window.RightInspector）
 * 统一承载“交付体检”与“货物详情”等 Tab，展开/收起同步 --inspector-w 让 S2 Toast 自动贴合左缘。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.RightInspector = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STYLE_ID = 'ux-right-inspector-style', HOST_ID = 'ux-right-inspector', WIDTH_OPEN = '300px', BASE_WIDTH_PX = 300;
  const CSS = `
    #${HOST_ID}{width:var(--inspector-w,18.75rem);max-height:100%;}
    #${HOST_ID}.collapsed{width:auto;}
    .ri-shell{width:100%;max-height:100%;display:flex;flex-direction:column;background:var(--ui-bg-surface-alpha);border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-card);box-shadow:var(--ui-shadow-popover);overflow:hidden;color:var(--ui-text-primary);font-family:inherit;}
    #${HOST_ID}.collapsed .ri-shell{display:none;}
    .ri-rail-btn{display:none;align-items:center;gap:var(--ui-space-1);padding:var(--ui-space-2) var(--ui-space-3);border-radius:var(--ui-radius-pill);border:1px solid var(--ui-border-default);background:var(--ui-bg-surface-alpha);color:var(--ui-text-primary);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);cursor:pointer;box-shadow:var(--ui-shadow-popover);}
    .ri-rail-btn:hover{background:var(--ui-accent-subtle);border-color:var(--ui-accent-border);color:var(--ui-accent-hover);}
    #${HOST_ID}.collapsed .ri-rail-btn{display:inline-flex;}
    .ri-tabs{display:flex;align-items:center;gap:var(--ui-space-1);padding:var(--ui-space-1) var(--ui-space-2);background:var(--ui-bg-subtle);border-bottom:1px solid var(--ui-border-subtle);flex:0 0 auto;}
    .ri-tab-btn{flex:1;min-width:0;display:inline-flex;align-items:center;justify-content:center;gap:var(--ui-space-1);padding:var(--ui-space-1) var(--ui-space-2);border:1px solid transparent;border-radius:var(--ui-radius-control);background:transparent;color:var(--ui-text-secondary);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .ri-tab-btn:hover{background:var(--ui-accent-subtle);color:var(--ui-accent-hover);}
    .ri-tab-btn.active{background:var(--ui-bg-surface);color:var(--ui-accent-hover);border-color:var(--ui-accent-border);box-shadow:var(--ui-shadow-card);}
    .ri-collapse-btn{flex:0 0 auto;border:1px solid var(--ui-border-subtle);background:var(--ui-bg-surface);color:var(--ui-text-muted);border-radius:var(--ui-radius-control);padding:var(--ui-space-1) var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;}
    .ri-collapse-btn:hover{background:var(--ui-bg-muted);color:var(--ui-text-primary);}
    .ri-body{flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;}
    .ri-pane{display:none;flex-direction:column;min-height:0;}
    .ri-pane.active{display:flex;}
    .ri-cargo-wrap{padding:var(--ui-space-2) var(--ui-space-3);display:flex;flex-direction:column;gap:var(--ui-space-2);font-size:var(--ui-text-sm);}
    .ri-cargo-empty{padding:var(--ui-space-3) var(--ui-space-2);border:1px dashed var(--ui-border-default);border-radius:var(--ui-radius-md);background:var(--ui-bg-subtle);color:var(--ui-text-muted);font-size:var(--ui-text-xs);text-align:center;line-height:var(--ui-leading-normal);}
    .ri-cargo-card{border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-md);background:var(--ui-bg-subtle);padding:var(--ui-space-2);display:flex;flex-direction:column;gap:var(--ui-space-1);}
    .ri-cargo-head{display:flex;align-items:center;justify-content:space-between;gap:var(--ui-space-1);}
    .ri-cargo-sku{display:inline-flex;align-items:center;gap:var(--ui-space-1);font-weight:var(--ui-weight-bold);font-size:var(--ui-text-md);color:var(--ui-text-primary);}
    .ri-cargo-dot{width:0.5625rem;height:0.5625rem;border-radius:50%;flex:0 0 0.5625rem;}
    .ri-cargo-name{font-size:var(--ui-text-xs);color:var(--ui-text-secondary);font-weight:var(--ui-weight-semibold);}
    .ri-cargo-grid{display:grid;grid-template-columns:1fr 1fr;gap:var(--ui-space-1);}
    .ri-cargo-kv{background:var(--ui-bg-surface);border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-control);padding:var(--ui-space-1) var(--ui-space-2);}
    .ri-cargo-k{font-size:var(--ui-text-xs);color:var(--ui-text-muted);}
    .ri-cargo-v{font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);color:var(--ui-text-primary);margin-top:1px;word-break:break-all;}
    .ri-cargo-clear{border:1px solid var(--ui-border-default);background:var(--ui-bg-surface);color:var(--ui-text-secondary);border-radius:var(--ui-radius-control);padding:2px var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;}
    .ri-cargo-clear:hover{background:var(--ui-accent-subtle);color:var(--ui-accent-hover);border-color:var(--ui-accent-border);}
  `;

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function createRightInspector(win) {
    const doc = win && win.document;
    const tabs = [];
    const tabMap = new Map();
    let host = null, tabBar = null, bodyEl = null, activeId = null, previousId = null, collapsed = false, cargoDetailNode = null, cargoAnchorSlot = null;

    function resolveOpenWidth() {
      const scaled = (win && win.ViewportScale && typeof win.ViewportScale.px === 'function') ? Math.round(win.ViewportScale.px(BASE_WIDTH_PX)) : 0;
      return scaled > 0 ? (scaled + 'px') : WIDTH_OPEN;
    }

    function syncCssWidth() {
      if (!doc || !doc.documentElement) return;
      if (doc.documentElement.style && typeof doc.documentElement.style.setProperty === 'function') {
        doc.documentElement.style.setProperty('--inspector-w', collapsed ? '0px' : resolveOpenWidth());
      }
      if (doc.body && doc.body.classList) doc.body.classList.toggle('inspector-collapsed', collapsed);
      if (host && host.classList) host.classList.toggle('collapsed', collapsed);
    }

    function ensureHost() {
      if (!doc || !doc.body || typeof doc.createElement !== 'function') return null;
      if (doc.head && !doc.getElementById(STYLE_ID)) {
        const st = doc.createElement('style');
        st.id = STYLE_ID;
        st.textContent = CSS;
        doc.head.appendChild(st);
      }
      if (!host) {
        host = doc.getElementById(HOST_ID);
        if (!host) {
          host = doc.createElement('aside');
          host.id = HOST_ID;
          host.className = 'slot-s3-inspector';
          host.setAttribute('aria-label', '右侧检查器');
          host.innerHTML =
            '<button type="button" class="ri-rail-btn" data-ri-expand="1">◂ 检查器</button>' +
            '<div class="ri-shell">' +
              '<div class="ri-tabs" data-ri-tabs="1"></div>' +
              '<div class="ri-body" data-ri-body="1"></div>' +
            '</div>';
          doc.body.appendChild(host);
          host.addEventListener('click', function (e) {
            const t = e && e.target;
            if (!t || typeof t.closest !== 'function') return;
            if (t.closest('[data-ri-expand]')) { expand(); return; }
            if (t.closest('[data-ri-collapse]')) { collapse(); return; }
            const tabBtn = t.closest('[data-ri-tab]');
            if (tabBtn) activate(tabBtn.getAttribute('data-ri-tab'));
          });
        }
        tabBar = host.querySelector('[data-ri-tabs]');
        bodyEl = host.querySelector('[data-ri-body]');
        syncCssWidth();
    if (win && typeof win.addEventListener === 'function') win.addEventListener('aicivs:scalechange', syncCssWidth);
      }
      return host;
    }

    function renderTabs() {
      if (!ensureHost() || !tabBar) return;
      tabBar.innerHTML = tabs.map(function (t) {
        const devCls = t.devOnly ? ' dev-only' : '';
        const actCls = t.id === activeId ? ' active' : '';
        return '<button type="button" class="ri-tab-btn' + actCls + devCls + '" data-ri-tab="' + esc(t.id) + '">' +
          (t.icon ? '<span>' + esc(t.icon) + '</span>' : '') + '<span>' + esc(t.title) + '</span></button>';
      }).join('') + '<button type="button" class="ri-collapse-btn" data-ri-collapse="1" title="收起检查器">▸</button>';
      tabs.forEach(function (t) {
        if (t.paneEl && t.paneEl.classList) t.paneEl.classList.toggle('active', t.id === activeId);
      });
    }

    function registerTab(cfg) {
      if (!cfg || !cfg.id) return null;
      const existing = tabMap.get(cfg.id);
      if (existing) {
        existing.title = cfg.title || existing.title;
        existing.icon = cfg.icon !== undefined ? cfg.icon : existing.icon;
        renderTabs();
        return existing.paneEl;
      }
      let paneEl = null;
      if (ensureHost() && bodyEl) {
        paneEl = doc.createElement('div');
        paneEl.className = 'ri-pane' + (cfg.devOnly ? ' dev-only' : '');
        paneEl.setAttribute('data-ri-pane', cfg.id);
        bodyEl.appendChild(paneEl);
      }
      const entry = { id: cfg.id, title: cfg.title || cfg.id, icon: cfg.icon || '', devOnly: Boolean(cfg.devOnly), paneEl };
      tabs.push(entry);
      tabMap.set(cfg.id, entry);
      if (typeof cfg.mount === 'function' && paneEl) cfg.mount(paneEl);
      if (!activeId) activeId = cfg.id;
      renderTabs();
      return paneEl;
    }

    function activate(id, opts) {
      if (!tabMap.has(id)) return false;
      const o = opts || {};
      if (o.rememberPrevious && activeId && activeId !== id) previousId = activeId;
      activeId = id;
      if (o.expand !== false && collapsed) { collapsed = false; syncCssWidth(); }
      renderTabs();
      return true;
    }

    function restorePreviousTab() {
      if (previousId && tabMap.has(previousId)) { const target = previousId; previousId = null; return activate(target, { expand: false }); }
      return false;
    }

    function expand() {
      if (win && win.PanelManager && typeof win.PanelManager.closeAll === 'function') { try { win.PanelManager.closeAll(); } catch (_) {} }
      collapsed = false; syncCssWidth();
    }
    function collapse() { collapsed = true; syncCssWidth(); }
    function toggle() { collapsed ? expand() : collapse(); }

    function ensureCargoTab() {
      if (tabMap.has('cargo')) return tabMap.get('cargo').paneEl;
      return registerTab({
        id: 'cargo', title: '货物详情', icon: '📦',
        mount: function (pane) {
          const wrap = doc.createElement('div');
          wrap.className = 'ri-cargo-wrap';
          cargoDetailNode = doc.createElement('div');
          cargoDetailNode.innerHTML = '<div class="ri-cargo-empty">点击 3D 货箱或下方货物锚点，查看该货物规格、装载进度与空间坐标。</div>';
          cargoAnchorSlot = doc.createElement('div');
          cargoAnchorSlot.id = 'ri-cargo-anchor-slot';
          wrap.appendChild(cargoDetailNode);
          wrap.appendChild(cargoAnchorSlot);
          pane.appendChild(wrap);
        },
      });
    }

    function attachAnchorPanel(panelEl) {
      ensureCargoTab();
      if (!panelEl || !cargoAnchorSlot) return false;
      panelEl.classList.add('in-inspector');
      cargoAnchorSlot.appendChild(panelEl);
      return true;
    }

    function renderCargoDetail(info) {
      ensureCargoTab();
      if (!cargoDetailNode) return;
      if (!info) {
        cargoDetailNode.innerHTML = '<div class="ri-cargo-empty">点击 3D 货箱或下方货物锚点，查看该货物规格、装载进度与空间坐标。</div>';
        return;
      }
      cargoDetailNode.innerHTML =
        '<div class="ri-cargo-card">' +
          '<div class="ri-cargo-head">' +
            '<span class="ri-cargo-sku"><span class="ri-cargo-dot" style="background:' + esc(info.color || '#38bdf8') + '"></span>' + esc(info.sku || '-') + '</span>' +
            '<button type="button" class="ri-cargo-clear" onclick="window.resetSKUSelection && window.resetSKUSelection()">取消选中</button>' +
          '</div>' +
          '<div class="ri-cargo-name">' + esc(info.name || '') + '</div>' +
          '<div class="ri-cargo-grid">' +
            '<div class="ri-cargo-kv"><div class="ri-cargo-k">规格尺寸</div><div class="ri-cargo-v">' + esc(info.dim || '-') + '</div></div>' +
            '<div class="ri-cargo-kv"><div class="ri-cargo-k">单箱毛重</div><div class="ri-cargo-v">' + esc(info.weight || '-') + '</div></div>' +
            '<div class="ri-cargo-kv"><div class="ri-cargo-k">装载进度</div><div class="ri-cargo-v">' + esc(info.progress || '-') + '</div></div>' +
            '<div class="ri-cargo-kv"><div class="ri-cargo-k">空间坐标</div><div class="ri-cargo-v">' + esc(info.pos || '-') + '</div></div>' +
          '</div>' +
        '</div>';
    }

    syncCssWidth();
    if (win && typeof win.addEventListener === 'function') win.addEventListener('aicivs:scalechange', syncCssWidth);

    return {
      registerTab, activate, restorePreviousTab, expand, collapse, toggle,
      isCollapsed: function () { return collapsed; },
      getActiveTab: function () { return activeId; },
      getTabs: function () { return tabs.map(function (t) { return t.id; }); },
      ensureCargoTab, attachAnchorPanel, renderCargoDetail,
      createRightInspector,
    };
  }

  return createRightInspector(root);
});
