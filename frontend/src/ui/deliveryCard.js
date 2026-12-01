/**
 * deliveryCard.js
 * 3D 视口右侧紧凑可收起的“交付体检卡”组件（商业与研发模式均可见）。
 * 挂载 window.DeliveryCard，支持红绿灯结论、核心 KPI、问题点击定位、恢复全显、过期提示与导出触发。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.DeliveryCard = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STYLE_ID = 'ux-delivery-card-style';
  const CARD_ID = 'ux-delivery-card';

  const CSS = `
    #${CARD_ID}{position:fixed;right:16px;top:76px;width:288px;max-height:calc(100vh - 172px);display:none;flex-direction:column;background:rgba(255,255,255,0.96);backdrop-filter:blur(10px);border:1px solid #cbd5e1;border-radius:14px;box-shadow:0 12px 30px rgba(15,23,42,0.14);z-index:var(--z-inspector,200);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:#0f172a;overflow:hidden;pointer-events:auto;}
    #${CARD_ID}.in-inspector{position:static;right:auto;top:auto;width:100%;max-height:none;border:none;border-radius:0;box-shadow:none;background:transparent;}
    #${CARD_ID}.visible{display:flex;}
    #${CARD_ID}.collapsed{width:auto;min-width:168px;}
    #${CARD_ID}.collapsed .dc-body,#${CARD_ID}.collapsed .dc-footer,#${CARD_ID}.collapsed .dc-stale{display:none;}
    .dc-header{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;border-bottom:1px solid #e2e8f0;cursor:pointer;user-select:none;}
    .dc-header.lv-green{background:linear-gradient(135deg,#ecfdf5,#d1fae5);border-bottom-color:#a7f3d0;color:#065f46;}
    .dc-header.lv-yellow{background:linear-gradient(135deg,#fffbeb,#fef3c7);border-bottom-color:#fde68a;color:#92400e;}
    .dc-header.lv-red{background:linear-gradient(135deg,#fef2f2,#fee2e2);border-bottom-color:#fecaca;color:#991b1b;}
    .dc-headline-wrap{display:flex;align-items:center;gap:7px;min-width:0;}
    .dc-dot{width:10px;height:10px;border-radius:50%;flex:0 0 10px;}
    .lv-green .dc-dot{background:#10b981;box-shadow:0 0 0 3px rgba(16,185,129,0.2);}
    .lv-yellow .dc-dot{background:#f59e0b;box-shadow:0 0 0 3px rgba(245,158,11,0.2);}
    .lv-red .dc-dot{background:#ef4444;box-shadow:0 0 0 3px rgba(239,68,68,0.2);}
    .dc-headline{font-size:13px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .dc-toggle{border:none;background:rgba(255,255,255,0.65);color:inherit;border-radius:6px;padding:2px 7px;font-size:11px;font-weight:700;cursor:pointer;flex:0 0 auto;}
    .dc-stale{display:none;align-items:center;gap:6px;padding:6px 12px;background:#fef3c7;color:#92400e;border-bottom:1px solid #fde68a;font-size:11px;font-weight:700;}
    .dc-stale.show{display:flex;}
    .dc-body{padding:10px 12px;overflow-y:auto;display:flex;flex-direction:column;gap:10px;}
    .dc-kpis{display:grid;grid-template-columns:1fr 1fr;gap:6px;}
    .dc-kpi{background:#f8fafc;border:1px solid #e2e8f0;border-radius:9px;padding:7px 8px;}
    .dc-kpi-label{font-size:10px;color:#64748b;font-weight:600;}
    .dc-kpi-val{font-size:13px;font-weight:800;color:#0f172a;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .dc-issues-head{display:flex;align-items:center;justify-content:space-between;font-size:11px;font-weight:700;color:#475569;}
    .dc-reset-btn{border:1px solid #cbd5e1;background:#fff;color:#2563eb;border-radius:6px;padding:2px 7px;font-size:11px;font-weight:700;cursor:pointer;display:none;}
    .dc-reset-btn.show{display:inline-flex;align-items:center;gap:3px;}
    .dc-issues{display:flex;flex-direction:column;gap:5px;}
    .dc-issue{text-align:left;width:100%;border:1px solid #e2e8f0;border-left:3px solid #94a3b8;background:#fff;border-radius:8px;padding:7px 8px;cursor:pointer;transition:background .15s,border-color .15s;}
    .dc-issue:hover{background:#f8fafc;border-color:#93c5fd;}
    .dc-issue.sev-red{border-left-color:#ef4444;}
    .dc-issue.sev-yellow{border-left-color:#f59e0b;}
    .dc-issue.active{background:#eff6ff;border-color:#3b82f6;}
    .dc-issue-title{font-size:12px;font-weight:700;color:#0f172a;line-height:1.3;}
    .dc-issue-detail{font-size:11px;color:#64748b;margin-top:2px;line-height:1.35;}
    .dc-ok{font-size:12px;color:#059669;background:#ecfdf5;border:1px solid #a7f3d0;border-radius:8px;padding:8px 10px;font-weight:600;}
    .dc-footer{padding:9px 12px;border-top:1px solid #e2e8f0;background:#f8fafc;}
    .dc-export-btn{width:100%;border:none;border-radius:9px;padding:8px 12px;background:linear-gradient(135deg,#059669,#10b981);color:#fff;font-size:12px;font-weight:800;cursor:pointer;box-shadow:0 4px 10px rgba(16,185,129,0.22);}
    .dc-export-btn:hover{filter:brightness(1.04);}
  `;

  function esc(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function formatWeight(kg, maxKg) {
    const w = Number(kg || 0);
    const m = Number(maxKg || 0);
    if (m > 0) return (w / 1000).toFixed(2) + ' / ' + (m / 1000).toFixed(1) + ' t';
    return w >= 1000 ? ((w / 1000).toFixed(2) + ' t') : (w.toFixed(0) + ' kg');
  }

  function createDeliveryCard(win) {
    const doc = win && win.document;
    let el = null;
    let currentVerdict = null;
    let callbacks = {};
    let collapsed = false;
    let stale = false;
    let activeIssueId = null;
    let storeBound = false;

    let mountedInInspector = false;

    function ensureStyle() {
      if (!doc || !doc.head || doc.getElementById(STYLE_ID)) return;
      const style = doc.createElement('style');
      style.id = STYLE_ID;
      style.textContent = CSS;
      doc.head.appendChild(style);
    }

    function ensureEl() {
      if (!doc || !doc.body) return null;
      ensureStyle();
      if (!el) {
        el = doc.getElementById(CARD_ID) || doc.createElement('aside');
        el.id = CARD_ID;
        el.setAttribute('aria-label', '交付体检卡');
        const ri = win && win.RightInspector;
        if (ri && typeof ri.registerTab === 'function') {
          mountedInInspector = true;
          ri.registerTab({ id: 'delivery', title: '交付体检', icon: '🩺', mount: function (pane) { pane.appendChild(el); } });
        } else if (!el.parentNode) {
          doc.body.appendChild(el);
        }
      }
      return el;
    }

    function bindStore() {
      if (storeBound || !win || !win.WorkflowStore || typeof win.WorkflowStore.on !== 'function') return;
      storeBound = true;
      win.WorkflowStore.on('state:change', function (_payload, state) {
        if (state && typeof state.resultStale === 'boolean') {
          setStale(state.resultStale);
        }
      });
    }

    function draw() {
      const node = ensureEl();
      if (!node || !currentVerdict) return;
      const v = currentVerdict;
      const k = v.kpis || {};
      const lv = v.level === 'red' || v.level === 'yellow' ? v.level : 'green';
      const issues = Array.isArray(v.issues) ? v.issues : [];
      const cogText = '纵 ' + Number(k.cogOffsetXPct || 0).toFixed(1) + '% · 横 ' + Number(k.cogOffsetYPct || 0).toFixed(1) + '%';
      const doorText = Number(k.doorSF || 0) > 0 ? ('门 ' + Number(k.doorSF).toFixed(2)) : '';
      const cogDoor = doorText ? (cogText + ' · ' + doorText) : cogText;

      const issuesHtml = issues.length
        ? issues.map(function (it) {
          const sev = it.severity === 'red' ? 'sev-red' : 'sev-yellow';
          const act = activeIssueId && activeIssueId === it.id ? ' active' : '';
          return '<button type="button" class="dc-issue ' + sev + act + '" data-issue-id="' + esc(it.id) + '">' +
            '<div class="dc-issue-title">' + esc(it.title) + '</div>' +
            '<div class="dc-issue-detail">' + esc(it.detail) + '</div>' +
            '</button>';
        }).join('')
        : '<div class="dc-ok">✓ 空间、载重与稳定性均符合发运标准</div>';

      node.className = 'visible' + (mountedInInspector ? ' in-inspector' : '') + (collapsed && !mountedInInspector ? ' collapsed' : '');
      node.innerHTML =
        '<div class="dc-header lv-' + lv + '" data-dc-action="toggle">' +
          '<div class="dc-headline-wrap"><span class="dc-dot"></span><span class="dc-headline">' + esc(v.headline || '交付体检') + '</span></div>' +
          (mountedInInspector ? '' : '<button type="button" class="dc-toggle" data-dc-action="toggle">' + (collapsed ? '展开' : '收起') + '</button>') +
        '</div>' +
        '<div class="dc-stale' + (stale ? ' show' : '') + '">⚠️ 货单或规则已修改，当前结果已过期</div>' +
        '<div class="dc-body">' +
          '<div class="dc-kpis">' +
            '<div class="dc-kpi"><div class="dc-kpi-label">空间利用率</div><div class="dc-kpi-val">' + Number(k.utilPct || 0).toFixed(1) + '%</div></div>' +
            '<div class="dc-kpi"><div class="dc-kpi-label">装入件数</div><div class="dc-kpi-val">' + (k.placedCount || 0) + ' / ' + (k.totalRequested || 0) + '</div></div>' +
            '<div class="dc-kpi"><div class="dc-kpi-label">总重 / 限重</div><div class="dc-kpi-val">' + esc(formatWeight(k.totalWeightKg, k.maxWeightKg)) + '</div></div>' +
            '<div class="dc-kpi"><div class="dc-kpi-label">重心与门区</div><div class="dc-kpi-val" title="' + esc(cogDoor) + '">' + esc(cogDoor) + '</div></div>' +
          '</div>' +
          '<div class="dc-issues-head">' +
            '<span>风险与提示（' + issues.length + '）</span>' +
            '<button type="button" class="dc-reset-btn' + (activeIssueId ? ' show' : '') + '" data-dc-action="clear-focus">恢复全显</button>' +
          '</div>' +
          '<div class="dc-issues">' + issuesHtml + '</div>' +
        '</div>' +
        '<div class="dc-footer">' +
          '<button type="button" class="dc-export-btn" data-dc-action="export">📥 导出交付</button>' +
        '</div>';

      node.onclick = function (e) {
        const target = e && e.target;
        if (!target || typeof target.closest !== 'function') return;
        const issueBtn = target.closest('[data-issue-id]');
        if (issueBtn) {
          const id = issueBtn.getAttribute('data-issue-id');
          const found = issues.find(function (x) { return x.id === id; });
          if (found) {
            activeIssueId = found.id;
            draw();
            if (typeof callbacks.onFocusIssue === 'function') callbacks.onFocusIssue(found);
          }
          return;
        }
        const actEl = target.closest('[data-dc-action]');
        if (!actEl) return;
        const act = actEl.getAttribute('data-dc-action');
        if (act === 'toggle') {
          collapsed = !collapsed;
          draw();
        } else if (act === 'clear-focus') {
          activeIssueId = null;
          draw();
          if (typeof callbacks.onClearFocus === 'function') callbacks.onClearFocus();
        } else if (act === 'export') {
          if (typeof callbacks.onExport === 'function') callbacks.onExport();
        }
      };
    }

    function render(verdict, opts) {
      if (!verdict || typeof verdict !== 'object') return;
      bindStore();
      currentVerdict = verdict;
      if (opts && typeof opts === 'object') callbacks = Object.assign({}, callbacks, opts);
      activeIssueId = null;
      if (win && win.WorkflowStore && typeof win.WorkflowStore.getState === 'function') {
        stale = Boolean(win.WorkflowStore.getState().resultStale);
      }
      draw();
    }

    function setStale(isStale) {
      stale = Boolean(isStale);
      if (el) {
        const banner = el.querySelector('.dc-stale');
        if (banner) banner.classList.toggle('show', stale);
      }
    }

    function setHighlightActive(issueIdOrBool) {
      activeIssueId = typeof issueIdOrBool === 'string' ? issueIdOrBool : (issueIdOrBool ? activeIssueId : null);
      if (currentVerdict) draw();
    }
    function clearHighlightState() { if (activeIssueId) { activeIssueId = null; if (currentVerdict) draw(); } }
    function toggleCollapse(force) {
      collapsed = typeof force === 'boolean' ? force : !collapsed;
      if (mountedInInspector && win && win.RightInspector) { collapsed ? win.RightInspector.collapse() : win.RightInspector.expand(); }
      else if (currentVerdict) draw();
    }
    function collapse() { toggleCollapse(true); }
    function expand() { toggleCollapse(false); }
    function hide() { if (el) el.classList.remove('visible'); }

    return {
      render, setStale, setHighlightActive, clearHighlightState, toggleCollapse, collapse, expand, hide,
      getState: function () { return { verdict: currentVerdict, collapsed, stale, activeIssueId }; },
      createDeliveryCard,
    };
  }

  return createDeliveryCard(root);
});
