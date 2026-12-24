/**
 * 订单级多柜规划 — 弹窗交互层（M3）。
 *
 * 职责：
 *   - 挂载 / 打开 / 关闭弹窗；
 *   - 维护当前货单、柜型、运行状态；
 *   - 组装请求 payload，调用 orderPlanner.js 提供的回调；
 *   - 调用 orderPlannerRender.js 完成渲染。
 *
 * 被谁调用：frontend/src/orderPlanner.js。
 */
(function (root) {
  'use strict';

  const R = root.OrderPlannerRender;
  const S = root.OrderPlannerStyles;

  let els = null;
  let callbacks = {};
  let lastManifest = [];
  let lastSpec = null;
  let lastRecord = null;
  let isRunning = false;
  let cancelPending = false;
  let lastManifestKey = '';

  function specs() {
    if (callbacks.getContainerSpecs) {
      try {
        const result = callbacks.getContainerSpecs();
        if (result && typeof result === 'object') return result;
      } catch (_) { /* ignore */ }
    }
    return (root.stateManager && root.stateManager.CONTAINER_SPECS) || R.DEFAULT_SPECS;
  }

  function ensureMounted(cb) {
    callbacks = cb || {};
    if (els) return;
    S.inject();
    const overlay = document.createElement('div');
    overlay.id = 'op-overlay';
    overlay.className = 'op-overlay';
    overlay.hidden = true;
    overlay.innerHTML = `
      <div class="op-panel" role="dialog" aria-modal="true">
        <div class="op-header">
          <div>
            <div class="op-title" id="op-title"></div>
            <div class="op-subtitle" id="op-subtitle"></div>
          </div>
          <button class="ui-btn ui-btn--ghost ui-btn--sm ui-btn--icon" id="op-close" type="button">✕</button>
        </div>
        <div class="op-body">
          <div class="op-section">
            <div class="op-section-title"><span data-op-label="manifest"></span><span id="op-manifest-meta" class="op-meta-muted"></span></div>
            <div class="op-cards" id="op-summary"></div>
          </div>
          <div class="op-section">
            <div class="op-section-title"><span data-op-label="types"></span><span class="op-meta-muted">USD</span></div>
            <div id="op-types"></div>
            <div class="op-hint" data-op-label="costNote"></div>
            <div class="op-row">
              <label class="op-field"><span data-op-label="objective"></span>
                <select id="op-objective"><option value="MIN_COST"></option><option value="MIN_CONTAINERS"></option></select>
              </label>
              <label class="op-field"><span data-op-label="maxContainers"></span>
                <input id="op-max" type="number" min="1" max="20" value="10">
              </label>
              <label class="op-field dev-only" id="op-algo-wrap"><span data-op-label="algorithmMode"></span>
                <select id="op-algo-mode">
                  <option value="rsi" selected>RSI 自进化引擎（生产默认）</option>
                  <option value="v2">V2 EMS+Block+LNS</option>
                  <option value="unified">UnifiedSolver（冻结兜底）</option>
                  <option value="auto">Auto 自适应路由</option>
                </select>
              </label>
            </div>
            <div class="op-hint" data-op-label="runningHint"></div>
            <div class="op-actions">
              <button class="ui-btn ui-btn--primary" id="op-start" type="button"></button>
              <button class="ui-btn ui-btn--secondary" id="op-cancel" type="button" disabled></button>
            </div>
          </div>
          <div class="op-section" id="op-progress" hidden>
            <div class="op-progress-head"><span id="op-stage"></span><span id="op-elapsed"></span></div>
            <div class="op-progress-bar"><div class="op-progress-fill" id="op-progress-fill"></div></div>
          </div>
          <div class="op-section" id="op-result" hidden></div>
        </div>
      </div>`;
    document.body.appendChild(overlay);

    els = {
      overlay,
      title: document.getElementById('op-title'),
      subtitle: document.getElementById('op-subtitle'),
      close: document.getElementById('op-close'),
      summary: document.getElementById('op-summary'),
      manifestMeta: document.getElementById('op-manifest-meta'),
      types: document.getElementById('op-types'),
      objective: document.getElementById('op-objective'),
      max: document.getElementById('op-max'),
      algoWrap: document.getElementById('op-algo-wrap'),
      algoMode: document.getElementById('op-algo-mode'),
      start: document.getElementById('op-start'),
      cancel: document.getElementById('op-cancel'),
      progress: document.getElementById('op-progress'),
      stage: document.getElementById('op-stage'),
      elapsed: document.getElementById('op-elapsed'),
      progressFill: document.getElementById('op-progress-fill'),
      result: document.getElementById('op-result')
    };

    els.close.addEventListener('click', close);
    els.start.addEventListener('click', () => {
      try {
        const payload = buildPayload();
        if (callbacks.onStart) callbacks.onStart(payload);
      } catch (err) {
        renderError(err && err.message ? err.message : String(err));
      }
    });
    els.cancel.addEventListener('click', () => {
      if (callbacks.onCancel) callbacks.onCancel();
    });
    overlay.addEventListener('click', event => {
      if (event.target === overlay) close();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && isOpen()) close();
    });
  }

  function refreshLabels() {
    if (!els) return;
    els.title.textContent = R.t('title');
    els.subtitle.textContent = R.t('subtitle');
    els.close.title = R.t('close');
    els.start.textContent = R.t('start');
    els.cancel.textContent = R.t('cancel');
    document.querySelectorAll('[data-op-label]').forEach(node => {
      node.textContent = R.t(node.getAttribute('data-op-label'));
    });
    if (els.objective && els.objective.options.length >= 2) {
      els.objective.options[0].textContent = R.t('minCost');
      els.objective.options[1].textContent = R.t('minContainers');
    }
    R.renderSummary(els, lastManifest, isRunning);
    R.buildTypeRows(els, specs(), lastSpec);
    if (lastRecord && !isRunning) {
      R.renderResult(els, lastRecord, { onView3D: callbacks.onView3D, setRunning });
    }
  }

  function setManifest(manifest, spec) {
    const next = Array.isArray(manifest) ? manifest.slice() : [];
    const nextSpec = spec || lastSpec;
    let key = '';
    try {
      key = JSON.stringify({ manifest: next, code: nextSpec && nextSpec.code });
    } catch (_) {
      key = String(Date.now());
    }
    const changed = key !== lastManifestKey;
    lastManifestKey = key;
    lastManifest = next;
    lastSpec = nextSpec;
    if (changed) {
      // 货单或柜型变了：旧订单结果不再对应新输入，先隐藏。
      lastRecord = null;
      if (els) {
        els.result.hidden = true;
        els.progress.hidden = true;
      }
    }
    if (!els) return;
    R.renderSummary(els, lastManifest, isRunning);
    R.buildTypeRows(els, specs(), lastSpec);
  }

  function setRunning(running) {
    isRunning = Boolean(running);
    if (!isRunning) cancelPending = false;
    if (!els) return;
    els.start.disabled = isRunning || !lastManifest.length;
    els.cancel.disabled = !isRunning;
  }

  function setCancelPending() {
    cancelPending = true;
    if (!els) return;
    els.cancel.disabled = true;
    els.stage.textContent = R.t('cancelPending');
  }

  function renderProgress(record, elapsedSec) {
    if (!els) return;
    R.renderProgress(els, record, elapsedSec);
    const status = String(record && record.status || '');
    if (cancelPending && !['complete', 'partial', 'failed', 'cancelled'].includes(status)) {
      els.stage.textContent = R.t('cancelPending');
    }
  }

  function renderResult(record) {
    if (!els) return;
    lastRecord = record;
    R.renderResult(els, record, { onView3D: callbacks.onView3D, setRunning });
  }

  function renderError(message) {
    if (!els) return;
    R.renderError(els, message);
    setRunning(false);
  }

  function buildPayload() {
    if (!lastManifest.length) throw new Error(R.t('emptyManifest'));
    const rows = Array.from(els.types.querySelectorAll('.op-type-row'));
    const selected = rows.filter(row => row.querySelector('.op-type-check').checked);
    if (!selected.length) throw new Error(R.t('selectType'));
    const types = selected.map(row => {
      const code = row.dataset.code;
      const dims = R.dimsFor(code, specs());
      return {
        code,
        usable: { L: dims.L, W: dims.W, H: dims.H },
        maxPayloadKg: R.MAX_PAYLOAD[code] || 26500,
        cost: R.num(row.querySelector('.op-cost').value),
        currency: 'USD'
      };
    });
    const isDev = Boolean(document.body && document.body.classList.contains('dev-mode'));
    const allowedModes = ['rsi', 'v2', 'unified', 'auto'];
    const rawMode = (els.algoMode && els.algoMode.value) || 'rsi';
    const algorithmMode = (isDev && allowedModes.includes(rawMode)) ? rawMode : 'rsi';
    return {
      manifest: lastManifest.map(item => Object.assign({}, item)),
      containerTypes: types,
      objective: els.objective.value || 'MIN_COST',
      maxContainers: Math.max(1, Math.min(20, R.num(els.max.value) || 10)),
      algorithmMode,
      timeBudgetSec: 120,
      perContainerTimeBudgetSec: 8,
      finalTimeBudgetSec: 0,
      randomSeed: 42
    };
  }

  function open() {
    if (!els) return;
    els.overlay.hidden = false;
    refreshLabels();
    setTimeout(() => {
      if (els && els.start && !els.start.disabled) els.start.focus();
    }, 0);
  }

  function close() {
    if (!els) return;
    els.overlay.hidden = true;
    if (callbacks.onClose) callbacks.onClose();
  }

  function isOpen() {
    return Boolean(els && !els.overlay.hidden);
  }

  root.OrderPlannerUI = {
    ensureMounted, open, close, isOpen, setManifest, setRunning, setCancelPending,
    renderProgress, renderResult, renderError, refreshLabels, buildPayload, t: R.t
  };
})(typeof window !== 'undefined' ? window : globalThis);
