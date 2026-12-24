/**
 * loadingReportExport.js
 * 工业级装柜作业指导书（Excel / PDF）前端导出客户端
 * 挂载 window.LoadingReportExport
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.LoadingReportExport = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  function getLocale(options) {
    if (options && options.locale) return String(options.locale);
    if (root.I18N && typeof root.I18N.getLocale === 'function') {
      try { return root.I18N.getLocale(); } catch (_) { /* ignore */ }
    }
    return 'zh-CN';
  }

  function resolveApiUrl(path) {
    let base = '';
    try {
      if (root.BLK007D && typeof root.BLK007D.configuredBase === 'function') {
        base = root.BLK007D.configuredBase() || '';
      } else if (root.document) {
        const meta = root.document.querySelector('meta[name="loading-api-base"]');
        if (meta && meta.content) base = meta.content.replace(/\/$/, '');
      }
    } catch (_) { base = ''; }
    if (base.endsWith('/api/v1') && path.startsWith('/api/v1')) {
      return `${base}${path.slice('/api/v1'.length)}`;
    }
    if (base.endsWith('/api') && path.startsWith('/api')) {
      return `${base}${path.slice('/api'.length)}`;
    }
    return `${base}${path}`;
  }

  function buildAuthHeaders(extraHeaders) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, extraHeaders || {});
    const saas = root.SaaSClient || root.SaasClient;
    let token = '';
    if (saas) {
      if (typeof saas.getAuthHeaders === 'function') {
        Object.assign(headers, saas.getAuthHeaders() || {});
      }
      if (typeof saas.getToken === 'function') {
        token = saas.getToken() || '';
      } else if (typeof saas.token === 'string') {
        token = saas.token;
      }
    }
    if (!token && root.__AICIVS_JWT__) token = root.__AICIVS_JWT__;
    if (!token) {
      try { token = (root.localStorage && root.localStorage.getItem('aicivs_jwt')) || ''; } catch (_) { /* ignore */ }
    }
    if (token && !headers.Authorization) {
      headers.Authorization = `Bearer ${token}`;
    }
    return headers;
  }

  function parseFilename(disposition, fallback) {
    if (disposition) {
      const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      if (utf8Match && utf8Match[1]) {
        try { return decodeURIComponent(utf8Match[1].trim()); } catch (_) { /* ignore */ }
      }
      const asciiMatch = disposition.match(/filename="?([^";]+)"?/i);
      if (asciiMatch && asciiMatch[1]) return asciiMatch[1].trim();
    }
    return fallback;
  }

  function triggerDownload(blob, filename) {
    const doc = root.document;
    const urlApi = root.URL || root.webkitURL;
    if (!doc || !urlApi || typeof urlApi.createObjectURL !== 'function') return;
    const objUrl = urlApi.createObjectURL(blob);
    const link = doc.createElement('a');
    link.href = objUrl;
    link.download = filename;
    link.style.display = 'none';
    doc.body.appendChild(link);
    link.click();
    setTimeout(() => {
      try { doc.body.removeChild(link); } catch (_) { /* ignore */ }
      try { urlApi.revokeObjectURL(objUrl); } catch (_) { /* ignore */ }
    }, 100);
  }

  function notifyUpgradeRequired(locale, detailMsg, options) {
    const isEn = String(locale || '').toLowerCase().startsWith('en');
    const msg = isEn
      ? 'Industrial Excel/PDF loading report export is a Pro feature. Please upgrade to Pro to unlock.'
      : '工业级 Excel / PDF 装柜作业指导书导出为专业版专属功能，请升级 Pro 专业版后使用。';
    const fullMsg = detailMsg ? `${msg}\n(${detailMsg})` : msg;
    if (options && typeof options.onUpgradeRequired === 'function') {
      options.onUpgradeRequired(fullMsg);
      return;
    }
    const saas = root.SaaSClient || root.SaasClient;
    if (saas && typeof saas.openBillingModal === 'function') {
      saas.openBillingModal(msg);
      return;
    }
    if (root.ToastManager && typeof root.ToastManager.warning === 'function') {
      root.ToastManager.warning(fullMsg, '导出受限');
      return;
    }
    if (typeof root.showToast === 'function') {
      root.showToast(fullMsg, 'warning', '导出受限');
      return;
    }
    if (typeof root.alert === 'function') {
      root.alert(fullMsg);
    }
  }

  function checkExportGate(solutionPayload, options) {
    const opts = options || {};
    if (opts.bypassGate) return { ok: true, stale: false, code: 'OK' };
    const placements = solutionPayload && Array.isArray(solutionPayload.placements)
      ? solutionPayload.placements
      : [];
    const store = root.WorkflowStore;
    const wfState = store && typeof store.getState === 'function' ? store.getState() : null;
    if (!placements.length || (wfState && wfState.hasResult === false && !opts.allowWithoutWorkflowResult)) {
      return {
        ok: false,
        stale: false,
        code: 'NO_RESULT',
        message: '请先完成装柜计算后再导出交付文档',
      };
    }
    if (wfState && wfState.hasResult && wfState.resultStale && !opts.allowStale) {
      return {
        ok: false,
        stale: true,
        code: 'RESULT_STALE',
        message: '货单或配置已修改，当前装柜结果已过期，建议先重新计算',
      };
    }
    return { ok: true, stale: Boolean(wfState && wfState.resultStale), code: 'OK' };
  }

  async function requestExport(endpoint, ext, solutionPayload, options) {
    const opts = options || {};
    const gate = checkExportGate(solutionPayload, opts);
    if (!gate.ok) {
      if (gate.code === 'RESULT_STALE' && typeof opts.onStaleConfirm === 'function') {
        const decision = await opts.onStaleConfirm(gate);
        if (decision !== 'export') {
          const err = new Error(gate.message);
          err.code = decision === 'recompute' ? 'RESULT_STALE_RECOMPUTE' : 'RESULT_STALE';
          throw err;
        }
      } else {
        if (typeof opts.onBlocked === 'function') {
          opts.onBlocked(gate);
        } else if (typeof root.showToast === 'function') {
          root.showToast(gate.message, 'warning', '导出门控');
        }
        const err = new Error(gate.message);
        err.code = gate.code;
        throw err;
      }
    }
    const locale = getLocale(opts);
    const body = Object.assign({}, solutionPayload || {}, { locale });
    if (opts.exportOptions && typeof opts.exportOptions === 'object') {
      body.export_options = opts.exportOptions;
    }
    const fetchFn = opts.fetch || root.fetch;
    if (typeof fetchFn !== 'function') {
      throw new Error('fetch API is unavailable');
    }

    const res = await fetchFn(resolveApiUrl(endpoint), {
      method: 'POST',
      headers: buildAuthHeaders(opts.headers),
      body: JSON.stringify(body),
      signal: opts.signal
    });

    if (!res.ok) {
      let errData = null;
      try { errData = await res.json(); } catch (_) { /* ignore */ }
      const rawCode = errData && (errData.code || errData.error || (errData.detail && errData.detail.code));
      const detail = errData && (typeof errData.detail === 'string'
        ? errData.detail : (errData.message || (errData.detail && errData.detail.message) || ''));
      const isProRequired = res.status === 403 && (
        rawCode === 'PRO_FEATURE_REQUIRED' ||
        String(detail).indexOf('PRO_FEATURE_REQUIRED') !== -1 ||
        String(errData && errData.error || '').indexOf('PRO_FEATURE_REQUIRED') !== -1
      );
      if (isProRequired) {
        notifyUpgradeRequired(locale, detail, opts);
        const err = new Error(detail || 'PRO_FEATURE_REQUIRED');
        err.status = 403;
        err.code = 'PRO_FEATURE_REQUIRED';
        err.data = errData;
        throw err;
      }
      const err = new Error(detail || `Export failed (HTTP ${res.status})`);
      err.status = res.status;
      err.data = errData;
      throw err;
    }

    const blob = await res.blob();
    const containerCode = (solutionPayload && (
      (solutionPayload.container && solutionPayload.container.code) ||
      (solutionPayload.containerSpec && solutionPayload.containerSpec.code)
    )) || 'container';
    const stamp = new Date().toISOString().slice(0, 10);
    const defaultName = opts.filename || `loading-report-${containerCode}-${stamp}.${ext}`;
    const filename = parseFilename(res.headers && res.headers.get && res.headers.get('Content-Disposition'), defaultName);
    if (opts.autoDownload !== false) {
      triggerDownload(blob, filename);
    }
    return { blob, filename };
  }

  function exportExcel(solutionPayload, options) {
    return requestExport('/api/v1/export/excel', 'xlsx', solutionPayload, options);
  }

  function exportPdf(solutionPayload, options) {
    return requestExport('/api/v1/export/pdf', 'pdf', solutionPayload, options);
  }

  return { exportExcel, exportPdf, checkExportGate };
});
