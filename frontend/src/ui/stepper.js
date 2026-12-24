/**
 * stepper.js
 * 顶栏 4 步业务引导导航条（① 导入货单 → ② 柜型规则 → ③ 3D 核验 → ④ 导出交付）
 * 挂载 window.WorkflowStepper，订阅 window.WorkflowStore 并联动左右抽屉与导出菜单。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.WorkflowStepper = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STEPS = [
    { id: 1, num: '①', key: 'step.1', fallback: '导入货单', en: 'Import' },
    { id: 2, num: '②', key: 'step.2', fallback: '柜型规则', en: 'Container' },
    { id: 3, num: '③', key: 'step.3', fallback: '3D 核验', en: '3D Check' },
    { id: 4, num: '④', key: 'step.4', fallback: '导出交付', en: 'Export' },
  ];

  function tStep(item) {
    if (root.I18N && typeof root.I18N.t === 'function') {
      const val = root.I18N.t(item.key);
      if (val && val !== item.key) return val;
      if (root.I18N.getLocale && root.I18N.getLocale() === 'en-US') return item.en;
    }
    return item.fallback;
  }

  function isEn() {
    return Boolean(root.I18N && typeof root.I18N.getLocale === 'function' && root.I18N.getLocale() === 'en-US');
  }

  const STYLE_ID = 'ux-workflow-stepper-styles';
  let mountedEl = null;
  let unsubscribe = null;
  let customClickHandler = null;

  function ensureStyles(doc) {
    if (!doc || !doc.head || doc.getElementById(STYLE_ID)) return;
    const style = doc.createElement('style');
    style.id = STYLE_ID;
    style.textContent = [
      '.ux-stepper{display:inline-flex;align-items:center;gap:var(--ui-space-1);padding:var(--ui-space-1) var(--ui-space-2);border-radius:var(--ui-radius-card);',
      'background:var(--ui-bg-surface-alpha);border:1px solid var(--ui-border-default);',
      'box-shadow:var(--ui-shadow-card);}',
      '.ux-step-btn{display:inline-flex;align-items:center;gap:var(--ui-space-1);padding:var(--ui-space-1) var(--ui-space-2);border-radius:var(--ui-radius-control);',
      'border:1px solid transparent;background:transparent;color:var(--ui-text-secondary);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);',
      'cursor:pointer;white-space:nowrap;transition:all var(--ui-duration-fast) var(--ui-ease);}',
      '.ux-step-btn:hover{background:var(--ui-bg-muted);color:var(--ui-text-primary);}',
      '.ux-step-btn.is-active{background:var(--ui-accent-subtle);color:var(--ui-accent-hover);border-color:var(--ui-accent-border);}',
      '.ux-step-btn.is-done{color:var(--ui-success-text);}',
      '.ux-step-btn.is-done .ux-step-icon{color:var(--ui-success);}',
      '.ux-step-sep{color:var(--ui-text-subtle);font-size:var(--ui-text-xs);user-select:none;}',
      '.ux-stepper-stale-badge{display:inline-flex;align-items:center;gap:var(--ui-space-1);margin-left:var(--ui-space-1);padding:2px var(--ui-space-2);',
      'border-radius:var(--ui-radius-pill);background:var(--ui-warning-bg);color:var(--ui-warning-text);border:1px solid var(--ui-warning-border);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);white-space:nowrap;}',
    ].join('');
    doc.head.appendChild(style);
  }

  function ensureLeftDrawerOpen(doc) {
    const drawer = doc.getElementById('left-drawer');
    if (drawer && drawer.style.display === 'none' && typeof root.toggleLeftDrawer === 'function') {
      root.toggleLeftDrawer();
    }
  }

  function scrollLeftSection(doc, sectionId) {
    const sec = doc.getElementById(sectionId);
    if (!sec) return;
    if (sec.classList.contains('collapsed') && typeof root.toggleSectionCard === 'function') {
      root.toggleSectionCard(sectionId);
    }
    try { sec.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (_) { /* ignore */ }
  }

  function defaultStepAction(step) {
    const doc = root.document;
    if (!doc) return;
    if (step === 1) {
      ensureLeftDrawerOpen(doc);
      if (typeof root.switchLeftDrawerTab === 'function') {
        root.switchLeftDrawerTab('manifest');
      } else {
        scrollLeftSection(doc, 'sec-card-upload');
      }
    } else if (step === 2) {
      ensureLeftDrawerOpen(doc);
      if (typeof root.switchLeftDrawerTab === 'function') {
        root.switchLeftDrawerTab('container');
      } else {
        scrollLeftSection(doc, 'sec-card-container');
      }
    } else if (step === 3) {
      const drawer = doc.getElementById('left-drawer');
      if (drawer && drawer.style.display !== 'none' && typeof root.toggleLeftDrawer === 'function') {
        root.toggleLeftDrawer();
      }
      if (root.PanelManager && typeof root.PanelManager.closeAll === 'function') {
        root.PanelManager.closeAll();
      }
    } else if (step === 4) {
      if (typeof root.openExportDeliveryMenu === 'function') {
        root.openExportDeliveryMenu(true);
      } else {
        const trigger = doc.getElementById('btn-export-delivery-menu');
        if (trigger) trigger.focus();
      }
    }
  }

  function isStepCompleted(stepId, state) {
    if (!state) return false;
    if (stepId === 1) return Boolean(state.hasManifest);
    if (stepId === 2) return Boolean(state.hasManifest && (state.step > 2 || state.hasResult));
    if (stepId === 3) return Boolean(state.hasResult && !state.resultStale);
    if (stepId === 4) return Boolean(state.hasResult && !state.resultStale && state.step === 4);
    return false;
  }

  function render() {
    const doc = root.document;
    if (!mountedEl || !doc) return;
    const store = root.WorkflowStore;
    const state = store && typeof store.getState === 'function'
      ? store.getState()
      : { step: 1, hasManifest: false, hasResult: false, resultStale: false };

    const parts = [];
    STEPS.forEach(function (item, idx) {
      const active = state.step === item.id;
      const done = !active && isStepCompleted(item.id, state);
      const cls = ['ux-step-btn'];
      if (active) cls.push('is-active');
      if (done) cls.push('is-done');
      const icon = done ? '✓' : item.num;
      parts.push(
        '<button type="button" class="' + cls.join(' ') + '" data-step="' + item.id + '"' +
        (active ? ' aria-current="step"' : '') + '>' +
        '<span class="ux-step-icon">' + icon + '</span>' +
        '<span>' + tStep(item) + '</span></button>'
      );
      if (idx < STEPS.length - 1) {
        parts.push('<span class="ux-step-sep" aria-hidden="true">→</span>');
      }
    });

    if (state.hasResult && state.resultStale) {
      const staleTitle = isEn() ? 'Manifest or rules changed, recompute required' : '货单或规则已修改，请重新计算';
      const staleText = isEn() ? '⚠ Recompute' : '⚠ 需重算';
      parts.push('<span class="ux-stepper-stale-badge" id="ux-stepper-stale-badge" title="' + staleTitle + '">' + staleText + '</span>');
    }

    mountedEl.innerHTML = parts.join('');
    const buttons = mountedEl.querySelectorAll('.ux-step-btn');
    buttons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        const step = Number(btn.getAttribute('data-step'));
        if (store && typeof store.setStep === 'function') {
          store.setStep(step);
        }
        if (typeof customClickHandler === 'function') {
          customClickHandler(step, state);
        } else {
          defaultStepAction(step);
        }
      });
    });
  }

  function mount(target, options) {
    const doc = root.document;
    if (!doc) return false;
    const el = typeof target === 'string' ? doc.querySelector(target) : target;
    if (!el) return false;
    ensureStyles(doc);
    if (!mountedEl && root.addEventListener) {
      root.addEventListener('aicivs:locale-change', function () {
        if (mountedEl) render();
      });
    }
    mountedEl = el;
    mountedEl.classList.add('ux-stepper');
    customClickHandler = options && typeof options.onStepClick === 'function' ? options.onStepClick : null;
    if (unsubscribe) {
      unsubscribe();
      unsubscribe = null;
    }
    if (root.WorkflowStore && typeof root.WorkflowStore.on === 'function') {
      unsubscribe = root.WorkflowStore.on('state:change', render);
    }
    render();
    return true;
  }

  return {
    STEPS,
    mount,
    render,
  };
});
