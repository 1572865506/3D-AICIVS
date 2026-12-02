/**
 * 订单级多柜规划 — 前端编排层（M3）。
 *
 * 职责：
 *   - 工具栏入口按钮（运行时注入，避免修改大量静态标记）；
 *   - 调用 /api/v1/orders/plan 与轮询 /api/v1/orders/{id}；
 *   - 取消任务、错误处理、逐柜 3D 切换；
 *   - 通过 window.OrderPlanningBridge 复用现有货单/柜型/3D 渲染。
 *
 * 依赖：orderPlannerStyles.js → orderPlannerRender.js → orderPlannerUI.js。
 */
(function (root) {
  'use strict';

  const state = {
    orderId: null,
    record: null,
    pollToken: 0,
    startTs: 0,
    running: false
  };

  function now() {
    return root.performance && typeof root.performance.now === 'function'
      ? root.performance.now() : Date.now();
  }

  function sleep(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
  }

  function ui() {
    return root.OrderPlannerUI || null;
  }

  function bridge() {
    return root.OrderPlanningBridge || null;
  }

  function toast(message, type, title) {
    const b = bridge();
    if (b && typeof b.showToast === 'function') {
      b.showToast(message, type || 'info', title || '');
      return;
    }
    if (root.uiHandlers && typeof root.uiHandlers.showToast === 'function') {
      root.uiHandlers.showToast(message, type || 'info', title || '');
      return;
    }
    const logger = type === 'warning' || type === 'error' ? console.warn : console.log;
    logger.call(console, `[OrderPlanner] ${message}`);
  }

  function api(path, init, timeoutMs) {
    if (!root.BLK007D || typeof root.BLK007D.requestJson !== 'function') {
      throw new Error(ui() ? ui().t('needBackend') : 'backend required');
    }
    return root.BLK007D.requestJson(path, init || {}, timeoutMs || 60000);
  }

  function syncButton() {
    const button = document.getElementById('btn-order-planning');
    if (!button) return;
    const label = button.querySelector('span');
    if (label) label.textContent = ui() ? ui().t('button') : '🚢 多柜';
    if (ui()) button.title = ui().t('title');
  }

  function ensureButton() {
    if (document.getElementById('btn-order-planning')) return;
    const slot = document.getElementById('order-planner-slot');
    const actions = slot || document.querySelector('.header-actions');
    if (!actions) return;
    const button = document.createElement('button');
    button.id = 'btn-order-planning';
    button.type = 'button';
    button.className = 'btn-action-pill secondary';
    button.style.borderColor = '#0d9488';
    button.style.color = '#0f766e';
    button.style.fontWeight = '700';
    button.style.flexShrink = '0';
    button.style.minWidth = '58px';
    button.style.whiteSpace = 'nowrap';
    button.style.fontSize = '11px';
    button.style.padding = '8px 10px';
    button.title = '订单级多柜规划';
    button.innerHTML = '<span></span>';
    button.addEventListener('click', open);
    const anchor = slot ? null : document.getElementById('btn-toggle-left');
    if (anchor && anchor.parentNode === actions) actions.insertBefore(button, anchor);
    else actions.appendChild(button);
    syncButton();
  }

  function ensureUI() {
    if (!root.OrderPlannerUI || !root.OrderPlannerRender) return false;
    root.OrderPlannerUI.ensureMounted({
      getContainerSpecs: () => {
        const b = bridge();
        return b && typeof b.getContainerSpecs === 'function'
          ? b.getContainerSpecs() : (root.CONTAINER_SPECS || {});
      },
      onStart: start,
      onCancel: cancel,
      onView3D: view3D,
      onClose: stopPolling
    });
    return true;
  }

  function open() {
    if (!ensureUI()) {
      toast('订单规划前端模块未加载', 'warning');
      return;
    }
    const b = bridge();
    if (!b || typeof b.getManifest !== 'function') {
      toast(ui().t('needBackend'), 'warning');
      return;
    }
    ui().setManifest(b.getManifest(), b.getSpec());
    ui().open();
    syncButton();
  }

  async function start(payload) {
    if (state.running) return;
    if (root.BLK007D && typeof root.BLK007D.getMode === 'function'
        && root.BLK007D.getMode() === 'MOCK') {
      ui().renderError(ui().t('needBackend'));
      return;
    }
    state.running = true;
    state.startTs = now();
    state.pollToken += 1;
    const token = state.pollToken;
    state.orderId = null;
    state.record = null;
    ui().setRunning(true);
    ui().renderProgress({ status: 'queued', stage: 'queued' }, 0);
    try {
      const created = await api('/orders/plan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }, 60000);
      if (token !== state.pollToken) return;
      const orderId = created && created.orderId;
      if (!orderId) throw new Error('无效的订单响应：缺少 orderId');
      state.orderId = orderId;
      ui().renderProgress(created, 0);
      await poll(orderId, token);
    } catch (err) {
      handleError(err, token);
    }
  }

  async function poll(orderId, token) {
    while (token === state.pollToken) {
      const record = await api(`/orders/${encodeURIComponent(orderId)}`, {}, 15000);
      if (token !== state.pollToken) return;
      state.record = record;
      const elapsed = (now() - state.startTs) / 1000;
      ui().renderProgress(record, elapsed);
      if (['complete', 'partial', 'failed', 'cancelled'].includes(record.status)) {
        ui().renderResult(record);
        state.running = false;
        return;
      }
      await sleep(1000);
    }
  }

  function handleError(err, token) {
    if (token !== state.pollToken) return;
    const message = err && err.message ? err.message : String(err);
    ui().renderError(message);
    state.running = false;
    toast(message, 'warning', ui().t('failed'));
  }

  async function cancel() {
    const orderId = state.orderId;
    if (!orderId) {
      stopPolling();
      return;
    }
    ui().setCancelPending();
    try {
      await api(`/orders/${encodeURIComponent(orderId)}/cancel`, { method: 'POST' }, 15000);
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'warning');
    }
  }

  function stopPolling() {
    state.pollToken += 1;
    state.running = false;
    if (ui()) ui().setRunning(false);
  }

  async function view3D(solutionId) {
    if (!solutionId) return;
    if (!root.BLK007D || typeof root.BLK007D.getResult !== 'function') {
      toast(ui().t('needBackend'), 'warning');
      return;
    }
    try {
      const loadingResult = await root.BLK007D.getResult(solutionId);
      const b = bridge();
      if (!b || typeof b.renderLoadingResult !== 'function') {
        throw new Error(ui().t('needBackend'));
      }
      const ok = b.renderLoadingResult(loadingResult);
      if (!ok) throw new Error(ui().t('viewError'));
      ui().close();
      toast(ui().t('done3d'), 'success');
    } catch (err) {
      const detail = err && err.message ? err.message : String(err);
      toast(`${ui().t('viewError')}${detail}`, 'warning');
    }
  }

  function init() {
    ensureButton();
    syncButton();
    if (root.addEventListener) {
      root.addEventListener('aicivs:locale-change', () => {
        syncButton();
        if (ui() && ui().isOpen()) ui().refreshLabels();
      });
      root.addEventListener('aicivs:unit-change', () => {
        if (ui() && ui().isOpen()) ui().refreshLabels();
      });
    }
    root.OrderPlanner = {
      open,
      close: () => { if (ui()) ui().close(); },
      start,
      cancel,
      view3D,
      isRunning: () => state.running
    };
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    setTimeout(init, 0);
  }
})(typeof window !== 'undefined' ? window : globalThis);
