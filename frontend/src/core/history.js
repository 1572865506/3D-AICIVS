/**
 * history.js — 命令模式撤销/重做历史栈模块
 *
 * 用途：
 * - 提供纯本地的命令模式历史栈（默认最大 50 步），支持 push / undo / redo / clear / onChange；
 * - 超出上限自动淘汰最旧记录，新 push 自动清空 redo 栈；不触发任何网络请求。
 *
 * 导出：UMD 挂载 window.HistoryStack（同时支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.HistoryStack = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const DEFAULT_MAX_STEPS = 50;

  function createHistoryStack(options) {
    const cfg = options || {};
    const maxSteps = (typeof cfg.maxSteps === 'number' && cfg.maxSteps > 0)
      ? Math.floor(cfg.maxSteps)
      : DEFAULT_MAX_STEPS;
    const undoStack = [];
    const redoStack = [];
    const listeners = [];

    function snapshot(action, label) {
      return {
        action: action || 'change',
        label: label || '',
        canUndo: undoStack.length > 0,
        canRedo: redoStack.length > 0,
        size: undoStack.length,
        redoSize: redoStack.length,
      };
    }

    function notify(action, label) {
      const state = snapshot(action, label);
      for (let i = 0; i < listeners.length; i++) {
        try {
          listeners[i](state);
        } catch (_) {
          // 单个监听异常不影响其余订阅者
        }
      }
    }

    function push(cmd) {
      if (!cmd || typeof cmd.undo !== 'function' || typeof cmd.redo !== 'function') {
        return false;
      }
      const entry = {
        label: cmd.label != null ? String(cmd.label) : '',
        undo: cmd.undo,
        redo: cmd.redo,
      };
      undoStack.push(entry);
      if (undoStack.length > maxSteps) {
        undoStack.shift();
      }
      redoStack.length = 0;
      notify('push', entry.label);
      return true;
    }

    function undo() {
      if (undoStack.length === 0) return false;
      const entry = undoStack.pop();
      entry.undo();
      redoStack.push(entry);
      notify('undo', entry.label);
      return true;
    }

    function redo() {
      if (redoStack.length === 0) return false;
      const entry = redoStack.pop();
      entry.redo();
      undoStack.push(entry);
      notify('redo', entry.label);
      return true;
    }

    function canUndo() {
      return undoStack.length > 0;
    }

    function canRedo() {
      return redoStack.length > 0;
    }

    function clear() {
      undoStack.length = 0;
      redoStack.length = 0;
      notify('clear', '');
    }

    function size() {
      return undoStack.length;
    }

    function onChange(fn) {
      if (typeof fn !== 'function') return function () {};
      listeners.push(fn);
      return function unsubscribe() {
        const idx = listeners.indexOf(fn);
        if (idx >= 0) listeners.splice(idx, 1);
      };
    }

    return {
      MAX_STEPS: maxSteps,
      push,
      undo,
      redo,
      canUndo,
      canRedo,
      clear,
      size,
      onChange,
      createHistoryStack,
    };
  }

  return createHistoryStack({});
});
