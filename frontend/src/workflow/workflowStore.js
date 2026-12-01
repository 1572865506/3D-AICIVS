/**
 * workflowStore.js
 * 装柜核心 4 步业务工作流状态中心（① 导入货单 → ② 柜型规则 → ③ 3D 核验 → ④ 导出交付）
 * 挂载 window.WorkflowStore，供顶栏 Stepper、导出门控与主页面联动。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.WorkflowStore = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const DEFAULT_STATE = Object.freeze({
    step: 1,
    hasManifest: false,
    hasResult: false,
    resultStale: false,
    verdictLevel: null,
  });

  function createStore() {
    let state = Object.assign({}, DEFAULT_STATE);
    const listeners = Object.create(null);

    function emit(event, payload) {
      const set = listeners[event];
      if (!set || set.size === 0) return;
      const snapshot = getState();
      set.forEach(function (fn) {
        try {
          fn(payload, snapshot);
        } catch (err) {
          if (typeof console !== 'undefined' && console.warn) {
            console.warn('[WorkflowStore] listener error on', event, err);
          }
        }
      });
    }

    function getState() {
      return Object.assign({}, state);
    }

    function setStep(n) {
      const num = Number(n);
      if (!Number.isFinite(num)) return getState();
      const clamped = Math.max(1, Math.min(4, Math.round(num)));
      if (clamped === state.step) return getState();
      const prev = state.step;
      state.step = clamped;
      emit('step:change', { prev, step: clamped });
      emit('state:change', { reason: 'step:change', prev, step: clamped });
      return getState();
    }

    function setHasManifest(bool) {
      const next = Boolean(bool);
      if (next === state.hasManifest) return getState();
      state.hasManifest = next;
      if (!next) {
        state.hasResult = false;
        state.resultStale = false;
        state.verdictLevel = null;
        if (state.step > 1) {
          const prev = state.step;
          state.step = 1;
          emit('step:change', { prev, step: 1 });
        }
      }
      emit('state:change', { reason: 'manifest:change', hasManifest: next });
      return getState();
    }

    function markComputed(meta) {
      const info = (meta && typeof meta === 'object') ? meta : {};
      const prevStep = state.step;
      state.hasManifest = true;
      state.hasResult = true;
      state.resultStale = false;
      state.verdictLevel = info.verdictLevel || info.verdict || null;
      const targetStep = info.step ? Math.max(1, Math.min(4, Math.round(Number(info.step)))) : Math.max(state.step, 3);
      state.step = targetStep;
      emit('plan:computed', Object.assign({ verdictLevel: state.verdictLevel }, info));
      if (targetStep !== prevStep) {
        emit('step:change', { prev: prevStep, step: targetStep });
      }
      emit('state:change', { reason: 'plan:computed', meta: info });
      return getState();
    }

    function invalidateResult(reason) {
      const r = reason || 'MANIFEST_OR_CONFIG_CHANGED';
      const hadResult = state.hasResult;
      const wasStale = state.resultStale;
      if (hadResult) {
        state.resultStale = true;
      }
      if (hadResult && !wasStale) {
        emit('plan:invalidated', { reason: r });
      } else if (hadResult) {
        emit('plan:invalidated', { reason: r, alreadyStale: true });
      }
      emit('state:change', { reason: 'plan:invalidated', detail: r });
      return getState();
    }

    function reset() {
      state = Object.assign({}, DEFAULT_STATE);
      emit('state:change', { reason: 'reset' });
      return getState();
    }

    function on(event, fn) {
      if (!event || typeof fn !== 'function') return function () {};
      if (!listeners[event]) listeners[event] = new Set();
      listeners[event].add(fn);
      return function () { off(event, fn); };
    }

    function off(event, fn) {
      const set = listeners[event];
      if (set && fn) set.delete(fn);
    }

    return {
      getState,
      setStep,
      setHasManifest,
      markComputed,
      invalidateResult,
      reset,
      on,
      off,
      createStore,
    };
  }

  return createStore();
});
