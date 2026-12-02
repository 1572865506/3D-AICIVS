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

  const STYLE_ID = 'ux-right-inspector-style';
  const HOST_ID = 'ux-right-inspector';
  const WIDTH_OPEN = '300px';
  const CSS = `
    #${HOST_ID}{width:var(--inspector-w,300px);max-height:100%;}
    #${HOST_ID}.collapsed{width:auto;}
    .ri-shell{width:100%;max-height:100%;display:flex;flex-direction:column;background:rgba(255,255,255,0.96);backdrop-filter:blur(12px);border:1px solid #cbd5e1;border-radius:14px;box-shadow:0 12px 30px rgba(15,23,42,0.14);overflow:hidden;color:#0f172a;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;}
    #${HOST_ID}.collapsed .ri-shell{display:none;}
    .ri-rail-btn{display:none;align-items:center;gap:5px;padding:7px 11px;border-radius:999px;border:1px solid #cbd5e1;background:rgba(255,255,255,0.95);color:#0f172a;font-size:11.5px;font-weight:800;cursor:pointer;box-shadow:0 8px 20px rgba(15,23,42,0.14);}
    .ri-rail-btn:hover{background:#eff6ff;border-color:#93c5fd;color:#1d4ed8;}
    #${HOST_ID}.collapsed .ri-rail-btn{display:inline-flex;}
    .ri-tabs{display:flex;align-items:center;gap:4px;padding:6px 8px;background:#f8fafc;border-bottom:1px solid #e2e8f0;flex:0 0 auto;}
    .ri-tab-btn{flex:1;min-width:0;display:inline-flex;align-items:center;justify-content:center;gap:4px;padding:5px 7px;border:1px solid transparent;border-radius:8px;background:transparent;color:#475569;font-size:11.5px;font-weight:700;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .ri-tab-btn:hover{background:#eef2ff;color:#1d4ed8;}
    .ri-tab-btn.active{background:#fff;color:#1d4ed8;border-color:#bfdbfe;box-shadow:0 1px 4px rgba(37,99,235,0.12);}
    .ri-collapse-btn{flex:0 0 auto;border:1px solid #e2e8f0;background:#fff;color:#64748b;border-radius:7px;padding:4px 7px;font-size:11px;font-weight:700;cursor:pointer;}
    .ri-collapse-btn:hover{background:#f1f5f9;color:#0f172a;}
    .ri-body{flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;}
    .ri-pane{display:none;flex-direction:column;min-height:0;}
    .ri-pane.active{display:flex;}
    .ri-cargo-wrap{padding:10px 12px;display:flex;flex-direction:column;gap:8px;font-size:12px;}
    .ri-cargo-empty{padding:14px 10px;border:1px dashed #cbd5e1;border-radius:10px;background:#f8fafc;color:#64748b;font-size:11.5px;text-align:center;line-height:1.5;}
    .ri-cargo-card{border:1px solid #e2e8f0;border-radius:10px;background:#f8fafc;padding:9px 10px;display:flex;flex-direction:column;gap:6px;}
    .ri-cargo-head{display:flex;align-items:center;justify-content:space-between;gap:6px;}
    .ri-cargo-sku{display:inline-flex;align-items:center;gap:6px;font-weight:800;font-size:12.5px;color:#0f172a;}
    .ri-cargo-dot{width:9px;height:9px;border-radius:50%;flex:0 0 9px;}
    .ri-cargo-name{font-size:11.5px;color:#334155;font-weight:600;}
    .ri-cargo-grid{display:grid;grid-template-columns:1fr 1fr;gap:5px;}
    .ri-cargo-kv{background:#fff;border:1px solid #e2e8f0;border-radius:7px;padding:5px 7px;}
    .ri-cargo-k{font-size:10px;color:#64748b;}
    .ri-cargo-v{font-size:11.5px;font-weight:700;color:#0f172a;margin-top:1px;word-break:break-all;}
    .ri-cargo-clear{border:1px solid #cbd5e1;background:#fff;color:#475569;border-radius:6px;padding:2px 7px;font-size:10.5px;font-weight:700;cursor:pointer;}
    .ri-cargo-clear:hover{background:#eff6ff;color:#1d4ed8;border-color:#93c5fd;}
  `;

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function createRightInspector(win) {
    const doc = win && win.document;
    const tabs = [];
    const tabMap = new Map();
    let host = null;
    let tabBar = null;
    let bodyEl = null;
    let activeId = null;
    let previousId = null;
    let collapsed = false;
    let cargoDetailNode = null;
    let cargoAnchorSlot = null;

    function syncCssWidth() {
      if (!doc || !doc.documentElement) return;
      if (doc.documentElement.style && typeof doc.documentElement.style.setProperty === 'function') {
        doc.documentElement.style.setProperty('--inspector-w', collapsed ? '0px' : WIDTH_OPEN);
      }
      if (doc.body && doc.body.classList) {
        doc.body.classList.toggle('inspector-collapsed', collapsed);
      }
      if (host && host.classList) {
        host.classList.toggle('collapsed', collapsed);
      }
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
