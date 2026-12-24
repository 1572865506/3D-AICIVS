/**
 * 订单级多柜规划 — 渲染与格式化（M3）。
 *
 * 职责：
 *   - 中英双语文案与公英制格式化；
 *   - 货单摘要、柜型行、进度、订单汇总/每柜列表的 DOM 渲染；
 *   - 导出 JSON。
 *
 * 纯渲染层：不发起网络请求，不持有轮询状态。
 * 被谁调用：frontend/src/orderPlannerUI.js。
 */
(function (root) {
  'use strict';

  const COPY = {
    'zh-CN': {
      button: '多柜规划',
      title: '订单级多柜规划',
      subtitle: '一票货 → 最少柜 / 最低成本 → 每柜 3D',
      manifest: '货单摘要',
      volume: '总体积',
      weight: '总重量',
      stops: '卸货站',
      stopOrder: '卸货站序',
      types: '可选柜型与运费',
      objective: '优化目标',
      algorithmMode: '求解引擎',
      minCost: '最低运费',
      minContainers: '最少柜数',
      maxContainers: '最大柜数',
      start: '开始规划',
      cancel: '取消任务',
      close: '关闭',
      queued: '排队中…',
      running: '正在分配柜型与装载…',
      registering: '正在生成每柜 3D 方案…',
      complete: '规划完成',
      partial: '部分完成（存在未装货）',
      failed: '规划失败',
      cancelled: '已取消',
      cancelPending: '取消中…',
      elapsed: '耗时',
      containers: '柜方案',
      totalCost: '总运费',
      avgUtil: '平均利用率',
      rigid: '刚性完成率',
      gate: '交付质检',
      view3d: '查看 3D',
      unplaced: '未装清单',
      suggestions: '建议',
      warnings: '提示',
      emptyManifest: '货单为空，请先导入或加载示例货单。',
      selectType: '至少选择一个柜型。',
      needBackend: '多柜规划需要后端求解服务（当前为离线演示模式）。',
      runningHint: '订单规划可能需要 1–3 分钟，请保持页面打开。',
      costNote: '运费仅用于柜型组合比较，不含附加费。',
      exportJson: '导出订单 JSON',
      viewError: '3D 方案加载失败：',
      done3d: '已切换到该柜 3D 方案。',
      cartonUnit: '箱',
      skuUnit: 'SKU',
      stopUnit: '站',
      noResult: '暂无结果。'
    },
    'en-US': {
      button: 'Multi',
      title: 'Order-Level Multi-Container Planning',
      subtitle: 'One order → fewest containers / lowest cost → 3D per container',
      manifest: 'Manifest Summary',
      volume: 'Total Volume',
      weight: 'Total Weight',
      stops: 'Stops',
      stopOrder: 'Stop Order',
      types: 'Container Types & Freight',
      objective: 'Objective',
      algorithmMode: 'Solver Engine',
      minCost: 'Lowest Cost',
      minContainers: 'Fewest Containers',
      maxContainers: 'Max Containers',
      start: 'Start Planning',
      cancel: 'Cancel Job',
      close: 'Close',
      queued: 'Queued…',
      running: 'Allocating containers & packing…',
      registering: 'Building 3D jobs…',
      complete: 'Completed',
      partial: 'Partial (unplaced cargo)',
      failed: 'Failed',
      cancelled: 'Cancelled',
      cancelPending: 'Cancelling…',
      elapsed: 'Elapsed',
      containers: 'Containers',
      totalCost: 'Total Freight',
      avgUtil: 'Avg. Utilization',
      rigid: 'Rigid Completion',
      gate: 'Delivery Gate',
      view3d: 'View 3D',
      unplaced: 'Unplaced',
      suggestions: 'Suggestions',
      warnings: 'Warnings',
      emptyManifest: 'Manifest is empty. Import or load a sample first.',
      selectType: 'Select at least one container type.',
      needBackend: 'Multi-container planning requires the backend solver (offline demo mode).',
      runningHint: 'Order planning may take 1–3 minutes; keep this page open.',
      costNote: 'Freight is used only for comparing container mixes; surcharges excluded.',
      exportJson: 'Export Order JSON',
      viewError: 'Failed to load 3D plan: ',
      done3d: 'Switched to this container 3D plan.',
      cartonUnit: 'cartons',
      skuUnit: 'SKUs',
      stopUnit: 'stops',
      noResult: 'No result yet.'
    }
  };

  const DEFAULT_SPECS = {
    '20GP': { intL: 5.898, intW: 2.352, intH: 2.393 },
    '40GP': { intL: 12.032, intW: 2.352, intH: 2.393 },
    '40HQ': { intL: 12.032, intW: 2.352, intH: 2.698 },
    '45HQ': { intL: 13.556, intW: 2.352, intH: 2.698 },
    '53HQ': { intL: 16.154, intW: 2.591, intH: 2.896 }
  };
  const DEFAULT_COSTS = { '20GP': 1800, '40GP': 2600, '40HQ': 3200, '45HQ': 3600, '53HQ': 4200 };
  const MAX_PAYLOAD = { '20GP': 28000, '40GP': 26700, '40HQ': 26500, '45HQ': 26500, '53HQ': 26500 };
  const TYPE_CODES = ['20GP', '40GP', '40HQ', '45HQ', '53HQ'];

  function locale() {
    return root.I18N && typeof root.I18N.getLocale === 'function'
      ? root.I18N.getLocale() : 'zh-CN';
  }

  function t(key, vars) {
    const table = COPY[locale()] || COPY['zh-CN'];
    let text = table[key] || COPY['zh-CN'][key] || key;
    if (vars && typeof vars === 'object') {
      Object.keys(vars).forEach(name => {
        text = text.replace(new RegExp('\\{' + name + '\\}', 'g'), String(vars[name]));
      });
    }
    return text;
  }

  function num(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function fmtNum(value, digits) {
    return num(value).toLocaleString(undefined, { maximumFractionDigits: digits == null ? 1 : digits });
  }

  function fmtVolume(m3) {
    return root.I18N && typeof root.I18N.formatVolume === 'function'
      ? root.I18N.formatVolume(num(m3)) : `${num(m3).toFixed(1)} m³`;
  }

  function fmtWeight(kg) {
    return root.I18N && typeof root.I18N.formatWeight === 'function'
      ? root.I18N.formatWeight(num(kg)) : `${Math.round(num(kg))} kg`;
  }

  function fmtDims(l, w, h) {
    return root.I18N && typeof root.I18N.formatDimensions === 'function'
      ? root.I18N.formatDimensions(num(l), num(w), num(h))
      : `${num(l).toFixed(3)} × ${num(w).toFixed(3)} × ${num(h).toFixed(3)} m`;
  }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
  }

  function dimsFor(code, availableSpecs) {
    const spec = (availableSpecs && availableSpecs[code]) || DEFAULT_SPECS[code] || DEFAULT_SPECS['40HQ'];
    return {
      L: num(spec.intL || (spec.usable && spec.usable.L) || DEFAULT_SPECS['40HQ'].intL),
      W: num(spec.intW || (spec.usable && spec.usable.W) || DEFAULT_SPECS['40HQ'].intW),
      H: num(spec.intH || (spec.usable && spec.usable.H) || DEFAULT_SPECS['40HQ'].intH)
    };
  }

  function cartonsOf(item) {
    return num(item && (item.quantity != null ? item.quantity : item.qty));
  }

  function dimsOf(item) {
    return {
      w: num(item && (item.w != null ? item.w : item.length)),
      d: num(item && (item.d != null ? item.d : item.width)),
      h: num(item && (item.h != null ? item.h : item.height))
    };
  }

  function manifestTotals(manifest) {
    let cartons = 0;
    let volume = 0;
    let weight = 0;
    const stops = new Set();
    (manifest || []).forEach(item => {
      const qty = cartonsOf(item);
      const dims = dimsOf(item);
      cartons += qty;
      volume += dims.w * dims.d * dims.h * qty;
      weight += num(item && item.weight) * qty;
      if (item && item.unloadStop !== undefined && item.unloadStop !== null && item.unloadStop !== '') {
        stops.add(String(item.unloadStop));
      }
    });
    return { cartons, volume, weight, stops: stops.size, skus: (manifest || []).length };
  }

  function card(label, value) {
    return `<div class="op-card"><div class="op-card-k">${esc(label)}</div><div class="op-card-v">${esc(value)}</div></div>`;
  }

  function readTypeState(els) {
    const state = {};
    els.types.querySelectorAll('.op-type-row').forEach(row => {
      state[row.dataset.code] = {
        checked: row.querySelector('.op-type-check').checked,
        cost: row.querySelector('.op-cost').value
      };
    });
    return state;
  }

  function buildTypeRows(els, availableSpecs, lastSpec) {
    const previous = readTypeState(els);
    const available = availableSpecs || DEFAULT_SPECS;
    const codes = TYPE_CODES.filter(code => available[code] || DEFAULT_SPECS[code]);
    if (lastSpec && lastSpec.code && !codes.includes(lastSpec.code) && DEFAULT_SPECS[lastSpec.code]) {
      codes.push(lastSpec.code);
    }
    if (!codes.length) codes.push('40HQ');
    const defaultCode = lastSpec && lastSpec.code && codes.includes(lastSpec.code)
      ? lastSpec.code : (codes.includes('40HQ') ? '40HQ' : codes[0]);
    els.types.innerHTML = codes.map(code => {
      const dims = dimsFor(code, available);
      const saved = previous[code];
      const checked = saved ? saved.checked : code === defaultCode;
      const cost = saved ? saved.cost : (DEFAULT_COSTS[code] || 0);
      return `<label class="op-type-row" data-code="${esc(code)}">
        <input type="checkbox" class="op-type-check" ${checked ? 'checked' : ''}>
        <span class="op-type-code">${esc(code)}</span>
        <span class="op-type-dims">${esc(fmtDims(dims.L, dims.W, dims.H))} · ≤ ${esc(fmtWeight(MAX_PAYLOAD[code] || 26500))}</span>
        <span class="op-type-cost"><input type="number" class="op-cost" min="0" step="50" value="${esc(cost)}"><span>USD</span></span>
      </label>`;
    }).join('');
    const anyChecked = Array.from(els.types.querySelectorAll('.op-type-check')).some(input => input.checked);
    if (!anyChecked) {
      const first = els.types.querySelector('.op-type-check');
      if (first) first.checked = true;
    }
  }

  function renderSummary(els, manifest, isRunning) {
    const totals = manifestTotals(manifest);
    els.manifestMeta.textContent = `${totals.skus} ${t('skuUnit')} · ${totals.cartons} ${t('cartonUnit')}`;
    if (!manifest || !manifest.length) {
      els.summary.innerHTML = `<div class="op-empty">${esc(t('emptyManifest'))}</div>`;
      els.start.disabled = true;
      return;
    }
    els.summary.innerHTML = [
      card(t('skuUnit'), String(totals.skus)),
      card(t('cartonUnit'), String(totals.cartons)),
      card(t('volume'), fmtVolume(totals.volume)),
      card(t('weight'), fmtWeight(totals.weight)),
      card(t('stops'), String(totals.stops))
    ].join('');
    els.start.disabled = Boolean(isRunning);
  }

  function stageKey(record) {
    const status = String(record && record.status || '');
    if (status === 'queued') return 'queued';
    if (status === 'complete') return 'complete';
    if (status === 'partial') return 'partial';
    if (status === 'failed') return 'failed';
    if (status === 'cancelled') return 'cancelled';
    if (record && record.stage === 'registering') return 'registering';
    return 'running';
  }

  function progressWidth(record) {
    const key = stageKey(record);
    if (key === 'queued') return 6;
    if (key === 'registering') return 82;
    if (['complete', 'partial', 'failed', 'cancelled'].includes(key)) return 100;
    return 38;
  }

  function renderProgress(els, record, elapsedSec) {
    els.progress.hidden = false;
    els.stage.textContent = t(stageKey(record));
    els.elapsed.textContent = `${t('elapsed')} ${num(elapsedSec).toFixed(1)}s`;
    els.progressFill.style.width = `${progressWidth(record)}%`;
  }

  function gateClass(verdict) {
    const value = String(verdict || 'UNKNOWN').toUpperCase();
    if (value === 'PASS') return 'pass';
    if (value === 'WARN') return 'warn';
    if (value === 'REJECT') return 'reject';
    return 'unknown';
  }

  function downloadJson(record) {
    try {
      const blob = new Blob([JSON.stringify(record || {}, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `order_${(record && record.orderId) || 'plan'}.json`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      console.warn('[OrderPlannerRender] export failed:', err);
    }
  }

  function renderProvenanceBadge(provenance) {
    if (!provenance || typeof provenance !== 'object') return '';
    const engineName = provenance.engine || provenance.solver || '—';
    const algoMode = provenance.algorithmMode || provenance.algorithm_mode || '—';
    const snapshotId = provenance.snapshotId || provenance.snapshot_id || '—';
    const genomeId = provenance.genomeId || provenance.genome_id || '—';
    const policyError = provenance.policyError || provenance.policy_error || '';
    return `<div class="op-provenance" style="margin-top:10px;padding:8px 10px;border-radius:8px;background:var(--ui-bg-subtle,#f8fafc);border:1px solid var(--ui-border-subtle,#e2e8f0);font-size:12px;">
      <div style="font-weight:700;color:var(--ui-text-secondary,#475569);margin-bottom:6px;">引擎与快照徽章</div>
      <div style="display:flex;flex-wrap:wrap;gap:6px;">
        <span class="op-prov-chip" style="padding:2px 8px;border-radius:999px;background:var(--ui-accent-subtle,#eff6ff);color:var(--ui-accent,#2563eb);font-weight:600;">engine: ${esc(engineName)}</span>
        <span class="op-prov-chip" style="padding:2px 8px;border-radius:999px;background:var(--ui-bg-surface,#fff);border:1px solid var(--ui-border-default,#cbd5e1);color:var(--ui-text-primary,#1e293b);">mode: ${esc(algoMode)}</span>
        <span class="op-prov-chip" style="padding:2px 8px;border-radius:999px;background:var(--ui-bg-surface,#fff);border:1px solid var(--ui-border-default,#cbd5e1);color:var(--ui-text-primary,#1e293b);">snapshot: ${esc(snapshotId)}</span>
        <span class="op-prov-chip" style="padding:2px 8px;border-radius:999px;background:var(--ui-bg-surface,#fff);border:1px solid var(--ui-border-default,#cbd5e1);color:var(--ui-text-primary,#1e293b);">genome: ${esc(genomeId)}</span>
      </div>
      ${policyError ? `<div class="op-policy-warn" style="margin-top:6px;padding:4px 8px;border-radius:6px;background:var(--ui-warning-bg,#fef3c7);border:1px solid var(--ui-warning-border,#f59e0b);color:var(--ui-warning-text,#92400e);font-weight:600;">⚠️ 策略降级提示：${esc(policyError)}</div>` : ''}
    </div>`;
  }

  function renderResult(els, record, callbacks) {
    const cb = callbacks || {};
    els.result.hidden = false;
    if (!record) {
      els.result.innerHTML = `<div class="op-empty">${esc(t('noResult'))}</div>`;
      if (cb.setRunning) cb.setRunning(false);
      return;
    }
    if (record.status === 'failed') {
      const detail = record.error && (record.error.message || record.error) || t('failed');
      els.result.innerHTML = `<div class="op-error">${esc(detail)}</div>`;
      if (cb.setRunning) cb.setRunning(false);
      return;
    }
    const result = record.result || {};
    const summary = result.summary || {};
    const byType = summary.byType && typeof summary.byType === 'object'
      ? Object.keys(summary.byType).map(code => `${code}×${summary.byType[code]}`).join(' / ') : '';
    const containers = Array.isArray(result.containers) ? result.containers : [];
    const provenance = result.algorithm_provenance || result.provenance ||
      record.algorithm_provenance || record.provenance ||
      (containers[0] && (containers[0].algorithm_provenance || containers[0].provenance)) || null;
    const provenanceHtml = renderProvenanceBadge(provenance);
    const rows = containers.map(container => {
      const gate = String(container.gateVerdict || 'UNKNOWN').toUpperCase();
      const stops = Array.isArray(container.stopOrder) ? container.stopOrder.join(' → ') : '';
      const placedCount = Number(container.placedCount != null ? container.placedCount
        : (container.placed || []).reduce((sum, item) => sum + num(item.qty), 0));
      return `<div class="op-container-row">
        <span class="op-container-main">#${esc(container.index)} · ${esc(container.type)} · ${fmtNum(placedCount, 0)} ${esc(t('cartonUnit'))} · ${fmtNum(container.utilizationPct)}%</span>
        <span class="op-gate ${gateClass(gate)}">${esc(gate)}</span>
        <span class="op-container-stops">${esc(t('stopOrder'))}: ${esc(stops || '—')}</span>
        <button class="ui-btn ui-btn--primary ui-btn--sm op-view3d" type="button" data-solution-id="${esc(container.solutionId || '')}" ${container.solutionId ? '' : 'disabled'}>${esc(t('view3d'))}</button>
      </div>`;
    }).join('');

    const unplaced = Array.isArray(result.unplaced) ? result.unplaced : [];
    const unplacedHtml = unplaced.length
      ? `<div class="op-section-title op-mt-3">${esc(t('unplaced'))}</div>
         <div class="op-chips">${unplaced.map(item => `<span class="op-chip">${esc(item.sku)} × ${esc(item.qty)} · ${esc(item.type)}</span>`).join('')}</div>`
      : '';
    const suggestions = Array.isArray(result.suggestions) ? result.suggestions : [];
    const suggestionsHtml = suggestions.length
      ? `<div class="op-section-title op-mt-3">${esc(t('suggestions'))}</div><ul class="op-list">${suggestions.map(item => `<li>${esc(item)}</li>`).join('')}</ul>`
      : '';
    const warnings = Array.isArray(result.warnings) ? result.warnings : [];
    const warningsHtml = warnings.length
      ? `<div class="op-section-title op-mt-3">${esc(t('warnings'))}</div><ul class="op-list">${warnings.map(item => `<li>${esc(item)}</li>`).join('')}</ul>`
      : '';

    els.result.innerHTML = `
      <div class="op-section-title"><span>${esc(t('containers'))}</span><span class="op-meta-muted">${esc(record.orderId || '')}</span></div>
      <div class="op-cards">
        ${card(t('containers'), `${summary.containerCount || containers.length}${byType ? ' · ' + byType : ''}`)}
        ${card(t('totalCost'), `${summary.currency || 'USD'} ${fmtNum(summary.totalCost, 0)}`)}
        ${card(t('avgUtil'), `${fmtNum(summary.avgUtilizationPct)}%`)}
        ${card(t('rigid'), `${fmtNum(summary.rigidCompletionPct)}%`)}
      </div>
      ${provenanceHtml}
      <div class="op-mt-3">${rows || `<div class="op-empty">${esc(t('noResult'))}</div>`}</div>
      ${unplacedHtml}${suggestionsHtml}${warningsHtml}
      <div class="op-actions"><button class="ui-btn ui-btn--secondary op-export" type="button">${esc(t('exportJson'))}</button></div>`;

    els.result.querySelectorAll('.op-view3d').forEach(button => {
      button.addEventListener('click', () => {
        if (cb.onView3D) cb.onView3D(button.dataset.solutionId);
      });
    });
    const exportButton = els.result.querySelector('.op-export');
    if (exportButton) exportButton.addEventListener('click', () => downloadJson(record));
    if (cb.setRunning) cb.setRunning(false);
  }

  function renderError(els, message) {
    els.result.hidden = false;
    els.result.innerHTML = `<div class="op-error">${esc(message || t('failed'))}</div>`;
    els.progress.hidden = true;
  }

  root.OrderPlannerRender = {
    COPY, DEFAULT_SPECS, DEFAULT_COSTS, MAX_PAYLOAD, TYPE_CODES,
    t, locale, num, fmtNum, fmtVolume, fmtWeight, fmtDims, esc, dimsFor,
    manifestTotals, card, readTypeState, buildTypeRows,
    renderSummary, renderProgress, renderResult, renderError,
    stageKey, progressWidth, gateClass, downloadJson
  };
})(typeof window !== 'undefined' ? window : globalThis);
