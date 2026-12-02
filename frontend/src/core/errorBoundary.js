/**
 * errorBoundary.js — 全局错误边界、WebGL 上下文恢复与网络离线感知模块
 *
 * 用途：
 * - 捕获 window.error 与 unhandledrejection，通过 Toast 展示友好提示，绝不静默白屏；
 * - 监听 WebGL Canvas 的 webglcontextlost / webglcontextrestored 并触发恢复回调；
 * - 监听 online / offline，离线时固定提示，恢复在线后提示恢复。
 * 导出：UMD 挂载 window.ErrorBoundary（支持 CommonJS module.exports）。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ErrorBoundary = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  function createErrorBoundary(win) {
    let installed = false;
    let opts = {};
    let offlineToastId = null;
    const canvasCleanups = new Map();

    function notify(message, type, title, extra) {
      const meta = extra || {};
      try {
        if (typeof opts.onToast === 'function') return opts.onToast(message, type, title, meta);
        if (win && win.ToastManager && typeof win.ToastManager.notify === 'function') {
          return win.ToastManager.notify({
            message: String(message || ''),
            type: type || 'error',
            title: title || '',
            level: meta.level,
            duration: meta.duration,
            detail: meta.detail || '',
            key: meta.key || '',
          });
        }
        if (win && typeof win.showToast === 'function') {
          return win.showToast(String(message || ''), type || 'error', title || '');
        }
      } catch (_) {}
      if (typeof console !== 'undefined') {
        const log = type === 'error' ? console.error : console.warn;
        if (typeof log === 'function') log('[ErrorBoundary]', title || type, message);
      }
      return null;
    }

    function dismissToast(id) {
      if (!id) return;
      try {
        if (win && win.ToastManager && typeof win.ToastManager.dismiss === 'function') {
          win.ToastManager.dismiss(id);
        }
      } catch (_) {}
    }

    function formatDetail(err, fallback) {
      if (err && typeof err === 'object') return String(err.stack || err.message || fallback || '');
      return fallback ? String(fallback) : '';
    }

    function handleWindowError(event) {
      try {
        const err = event && event.error;
        const msg = (event && event.message) || (err && err.message) || '页面发生未知异常';
        const loc = event && event.filename ? `${event.filename}:${event.lineno || 0}:${event.colno || 0}` : '';
        notify(`系统捕获到运行异常：${msg}`, 'error', '运行异常', {
          level: 'T4',
          detail: formatDetail(err, loc),
          key: 'eb-error|' + msg,
        });
      } catch (_) {}
    }

    function handleUnhandledRejection(event) {
      try {
        const reason = event && event.reason;
        const msg = (reason && typeof reason === 'object' && reason.message)
          ? reason.message
          : String(reason || '异步任务执行失败');
        notify(`异步请求或操作异常：${msg}`, 'error', '异步异常', {
          level: 'T4',
          detail: formatDetail(reason, msg),
          key: 'eb-rejection|' + msg,
        });
      } catch (_) {}
    }

    function handleOffline() {
      offlineToastId = notify('网络连接已断开，当前处于离线状态，恢复后可继续操作', 'warning', '网络已离线', {
        level: 'T4',
        duration: 0,
        key: 'eb-network-offline',
      });
    }

    function handleOnline() {
      if (offlineToastId) { dismissToast(offlineToastId); offlineToastId = null; }
      notify('网络连接已恢复，可正常继续使用', 'success', '网络已恢复', { key: 'eb-network-online' });
    }

    function install(options) {
      opts = Object.assign({}, opts, options || {});
      if (installed || !win || typeof win.addEventListener !== 'function') return api;
      win.addEventListener('error', handleWindowError);
      win.addEventListener('unhandledrejection', handleUnhandledRejection);
      win.addEventListener('offline', handleOffline);
      win.addEventListener('online', handleOnline);
      installed = true;
      return api;
    }

    function uninstall() {
      if (installed && win && typeof win.removeEventListener === 'function') {
        win.removeEventListener('error', handleWindowError);
        win.removeEventListener('unhandledrejection', handleUnhandledRejection);
        win.removeEventListener('offline', handleOffline);
        win.removeEventListener('online', handleOnline);
      }
      installed = false;
      canvasCleanups.forEach(function (cleanup) { cleanup(); });
      canvasCleanups.clear();
    }

    function attachWebGLCanvas(canvas, onRestored) {
      if (!canvas || typeof canvas.addEventListener !== 'function') return function () {};
      if (canvasCleanups.has(canvas)) canvasCleanups.get(canvas)();

      const handleLost = function (event) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        notify('3D 视图上下文中断，正在尝试恢复…', 'warning', '3D 视图中断', {
          level: 'T4',
          duration: 0,
          key: 'eb-webgl-lost',
        });
      };

      const handleRestored = function () {
        const recoverFn = typeof onRestored === 'function' ? onRestored : opts.onRecoverWebGL;
        try {
          if (typeof recoverFn === 'function') recoverFn();
        } catch (err) {
          notify('3D 视图恢复重建失败，请刷新页面重试', 'error', '3D 恢复失败', {
            level: 'T4',
            detail: formatDetail(err, ''),
            key: 'eb-webgl-restore-fail',
          });
          return;
        }
        notify('3D 视图上下文已恢复', 'success', '3D 视图已恢复', { key: 'eb-webgl-restored' });
      };

      canvas.addEventListener('webglcontextlost', handleLost, false);
      canvas.addEventListener('webglcontextrestored', handleRestored, false);

      const detach = function () {
        if (typeof canvas.removeEventListener === 'function') {
          canvas.removeEventListener('webglcontextlost', handleLost, false);
          canvas.removeEventListener('webglcontextrestored', handleRestored, false);
        }
        canvasCleanups.delete(canvas);
      };
      canvasCleanups.set(canvas, detach);
      return detach;
    }

    const api = {
      install,
      uninstall,
      attachWebGLCanvas,
      isInstalled: function () { return installed; },
      createErrorBoundary,
    };
    return api;
  }

  return createErrorBoundary(root);
});
