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
    #${CARD_ID}{position:fixed;right:var(--ui-space-4);top:4.75rem;width:18rem;max-height:calc(100vh - 10.75rem);display:none;flex-direction:column;background:var(--ui-bg-surface-alpha);border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-card);box-shadow:var(--ui-shadow-popover);z-index:var(--z-inspector);font-family:inherit;color:var(--ui-text-primary);overflow:hidden;pointer-events:auto;}
    #${CARD_ID}.in-inspector{position:static;right:auto;top:auto;width:100%;max-height:none;border:none;border-radius:0;box-shadow:none;background:transparent;}
    #${CARD_ID}.in-inspector .dc-toggle{display:none;}
    #${CARD_ID}.visible{display:flex;}
    #${CARD_ID}.collapsed{width:auto;min-width:10.5rem;}
    #${CARD_ID}.collapsed .dc-body,#${CARD_ID}.collapsed .dc-footer,#${CARD_ID}.collapsed .dc-stale{display:none;}
    .dc-header{display:flex;align-items:center;justify-content:space-between;gap:var(--ui-space-2);padding:var(--ui-space-2) var(--ui-space-3);border-bottom:1px solid var(--ui-border-subtle);cursor:pointer;user-select:none;}
    .dc-header.lv-green{background:linear-gradient(135deg,var(--ui-success-bg),color-mix(in srgb,var(--ui-success) 16%,var(--ui-bg-surface)));border-bottom-color:var(--ui-success-border);color:var(--ui-success-text);}
    .dc-header.lv-yellow{background:linear-gradient(135deg,var(--ui-warning-bg),color-mix(in srgb,var(--ui-warning) 16%,var(--ui-bg-surface)));border-bottom-color:var(--ui-warning-border);color:var(--ui-warning-text);}
    .dc-header.lv-red{background:linear-gradient(135deg,var(--ui-danger-bg),color-mix(in srgb,var(--ui-danger) 16%,var(--ui-bg-surface)));border-bottom-color:var(--ui-danger-border);color:var(--ui-danger-text);}
    .dc-headline-wrap{display:flex;align-items:center;gap:var(--ui-space-2);min-width:0;}
    .dc-dot{width:0.625rem;height:0.625rem;border-radius:50%;flex:0 0 0.625rem;}
    .lv-green .dc-dot{background:var(--ui-success);outline:2px solid color-mix(in srgb,var(--ui-success) 24%,transparent);}
    .lv-yellow .dc-dot{background:var(--ui-warning);outline:2px solid color-mix(in srgb,var(--ui-warning) 24%,transparent);}
    .lv-red .dc-dot{background:var(--ui-danger);outline:2px solid color-mix(in srgb,var(--ui-danger) 24%,transparent);}
    .dc-headline{font-size:var(--ui-text-md);font-weight:var(--ui-weight-bold);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .dc-toggle{border:none;background:color-mix(in srgb,var(--ui-bg-surface) 70%,transparent);color:inherit;border-radius:var(--ui-radius-control);padding:2px var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;flex:0 0 auto;}
    .dc-stale{display:none;align-items:center;gap:var(--ui-space-1);padding:var(--ui-space-1) var(--ui-space-3);background:var(--ui-warning-bg);color:var(--ui-warning-text);border-bottom:1px solid var(--ui-warning-border);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);}
    .dc-stale.show{display:flex;}
    .dc-body{padding:var(--ui-space-2) var(--ui-space-3);overflow-y:auto;display:flex;flex-direction:column;gap:var(--ui-space-2);}
    .dc-kpis{display:grid;grid-template-columns:1fr 1fr;gap:var(--ui-space-1);}.dc-kpi{background:var(--ui-bg-subtle);border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-md);padding:var(--ui-space-2);}
    .dc-kpi-label{font-size:var(--ui-text-xs);color:var(--ui-text-muted);font-weight:var(--ui-weight-semibold);}
    .dc-kpi-val{font-size:var(--ui-text-md);font-weight:var(--ui-weight-bold);color:var(--ui-text-primary);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-variant-numeric:tabular-nums;}
    .dc-issues-head{display:flex;align-items:center;justify-content:space-between;font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);color:var(--ui-text-secondary);}
    .dc-reset-btn{border:1px solid var(--ui-border-default);background:var(--ui-bg-surface);color:var(--ui-accent);border-radius:var(--ui-radius-control);padding:2px var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;display:none;}
    .dc-reset-btn.show{display:inline-flex;align-items:center;gap:2px;}
    .dc-issues{display:flex;flex-direction:column;gap:var(--ui-space-1);}
    .dc-issue{text-align:left;width:100%;border:1px solid var(--ui-border-subtle);border-left:0.1875rem solid var(--ui-border-strong);background:var(--ui-bg-surface);border-radius:var(--ui-radius-md);padding:var(--ui-space-2);cursor:pointer;transition:background var(--ui-duration-fast),border-color var(--ui-duration-fast);}
    .dc-issue:hover{background:var(--ui-bg-subtle);border-color:var(--ui-accent-border);}
    .dc-issue.sev-red{border-left-color:var(--ui-danger);}
    .dc-issue.sev-yellow{border-left-color:var(--ui-warning);}
    .dc-issue.active{background:var(--ui-accent-subtle);border-color:var(--ui-accent);}
    .dc-issue-title{font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);color:var(--ui-text-primary);line-height:var(--ui-leading-tight);}
    .dc-issue-detail{font-size:var(--ui-text-xs);color:var(--ui-text-muted);margin-top:2px;line-height:var(--ui-leading-tight);}
    .dc-ok{font-size:var(--ui-text-sm);color:var(--ui-success-text);background:var(--ui-success-bg);border:1px solid var(--ui-success-border);border-radius:var(--ui-radius-md);padding:var(--ui-space-2) var(--ui-space-3);font-weight:var(--ui-weight-semibold);}
    .dc-provenance{background:var(--ui-bg-subtle);border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-md);padding:var(--ui-space-2);display:flex;flex-direction:column;gap:4px;}
    .dc-prov-title{font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);color:var(--ui-text-secondary);}
    .dc-prov-chips{display:flex;flex-wrap:wrap;gap:4px;}
    .dc-prov-chip{font-size:11px;line-height:1.3;padding:2px 6px;border-radius:var(--ui-radius-control);background:var(--ui-bg-surface);border:1px solid var(--ui-border-default);color:var(--ui-text-primary);font-variant-numeric:tabular-nums;}
    .dc-prov-chip.is-engine{background:var(--ui-accent-subtle);border-color:var(--ui-accent-border);color:var(--ui-accent);font-weight:var(--ui-weight-semibold);}
    .dc-policy-warn{font-size:var(--ui-text-xs);line-height:1.35;padding:4px 6px;border-radius:var(--ui-radius-control);background:var(--ui-warning-bg);border:1px solid var(--ui-warning-border);color:var(--ui-warning-text);font-weight:var(--ui-weight-semibold);}
    .dc-footer{padding:var(--ui-space-2) var(--ui-space-3);border-top:1px solid var(--ui-border-subtle);background:var(--ui-bg-subtle);}
    .dc-export-btn{width:100%;height:var(--ui-h-md);border:none;border-radius:var(--ui-radius-control);padding:0 var(--ui-pad-x-md);background:var(--ui-accent);color:var(--ui-text-inverse);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);cursor:pointer;box-shadow:var(--ui-shadow-card);}
    .dc-export-btn:hover{background:var(--ui-accent-hover);}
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
    let currentProvenance = null;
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
        const slot = doc.getElementById('delivery-slot');
        const ri = win && win.RightInspector;
        if (slot) {
          mountedInInspector = true;
          slot.innerHTML = '';
          slot.appendChild(el);
        } else if (ri && typeof ri.registerTab === 'function') {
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

      const prov = currentProvenance || v.provenance || v.algorithm_provenance || null;
      let provHtml = '';
      if (prov && typeof prov === 'object') {
        const engineName = prov.engine || prov.solver || '—';
        const algoMode = prov.algorithmMode || prov.algorithm_mode || '—';
        const snapshotId = prov.snapshotId || prov.snapshot_id || '—';
        const genomeId = prov.genomeId || prov.genome_id || '—';
        const policyError = prov.policyError || prov.policy_error || '';
        provHtml =
          '<div class="dc-provenance">' +
            '<div class="dc-prov-title">引擎与快照徽章</div>' +
            '<div class="dc-prov-chips">' +
              '<span class="dc-prov-chip is-engine">engine: ' + esc(engineName) + '</span>' +
              '<span class="dc-prov-chip">mode: ' + esc(algoMode) + '</span>' +
              '<span class="dc-prov-chip">snapshot: ' + esc(snapshotId) + '</span>' +
              '<span class="dc-prov-chip">genome: ' + esc(genomeId) + '</span>' +
            '</div>' +
            (policyError ? '<div class="dc-policy-warn">⚠️ 策略降级提示：' + esc(policyError) + '</div>' : '') +
          '</div>';
      }

      node.className = 'visible' + (mountedInInspector ? ' in-inspector' : '') + (collapsed && !mountedInInspector ? ' collapsed' : '');
      node.innerHTML =
        '<div class="dc-header lv-' + lv + '" data-dc-action="toggle">' +
          '<div class="dc-headline-wrap"><span class="dc-dot"></span><span class="dc-headline">' + esc(v.headline || '交付体检') + '</span></div>' +
          (mountedInInspector ? '' : '<button type="button" class="dc-toggle" data-dc-action="toggle">' + (collapsed ? '展开' : '收起') + '</button>') +
        '</div>' +
        '<div class="dc-stale' + (stale ? ' show' : '') + '">⚠️ 货单或规则已修改，当前结果已过期</div>' +
        '<div class="dc-body">' +
          provHtml +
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
      currentProvenance = (opts && opts.provenance) || verdict.provenance || verdict.algorithm_provenance || null;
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
