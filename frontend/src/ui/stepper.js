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
    { id: 1, num: '①', label: '导入货单' },
    { id: 2, num: '②', label: '柜型规则' },
    { id: 3, num: '③', label: '3D 核验' },
    { id: 4, num: '④', label: '导出交付' },
  ];

  const STYLE_ID = 'ux-workflow-stepper-styles';
  let mountedEl = null;
  let unsubscribe = null;
  let customClickHandler = null;

  function ensureStyles(doc) {
    if (!doc || !doc.head || doc.getElementById(STYLE_ID)) return;
    const style = doc.createElement('style');
    style.id = STYLE_ID;
    style.textContent = [
      '.ux-stepper{display:inline-flex;align-items:center;gap:4px;padding:4px 8px;border-radius:12px;',
      'background:rgba(255,255,255,0.88);border:1px solid rgba(203,213,225,0.85);',
      'box-shadow:0 2px 10px rgba(15,23,42,0.06);backdrop-filter:blur(10px);}',
      '.ux-step-btn{display:inline-flex;align-items:center;gap:5px;padding:4px 9px;border-radius:8px;',
      'border:1px solid transparent;background:transparent;color:#475569;font-size:11.5px;font-weight:700;',
      'cursor:pointer;white-space:nowrap;transition:all 0.18s ease;}',
      '.ux-step-btn:hover{background:#f1f5f9;color:#0f172a;}',
      '.ux-step-btn.is-active{background:#eff6ff;color:#1d4ed8;border-color:#93c5fd;}',
      '.ux-step-btn.is-done{color:#047857;}',
      '.ux-step-btn.is-done .ux-step-icon{color:#059669;}',
      '.ux-step-sep{color:#cbd5e1;font-size:10px;user-select:none;}',
      '.ux-stepper-stale-badge{display:inline-flex;align-items:center;gap:3px;margin-left:4px;padding:2px 7px;',
      'border-radius:999px;background:#fef3c7;color:#b45309;border:1px solid #fcd34d;font-size:10px;font-weight:800;white-space:nowrap;}',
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
        '<span>' + item.label + '</span></button>'
      );
      if (idx < STEPS.length - 1) {
        parts.push('<span class="ux-step-sep" aria-hidden="true">→</span>');
      }
    });

    if (state.hasResult && state.resultStale) {
      parts.push('<span class="ux-stepper-stale-badge" id="ux-stepper-stale-badge" title="货单或规则已修改，请重新计算">⚠ 需重算</span>');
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
