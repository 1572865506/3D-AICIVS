/**
 * exportOptionsModal.js
 * 工业级导出报告（PDF / Excel）轻量可选配置弹窗
 * 挂载 window.ExportOptionsModal（UMD），严格复用 var(--z-modal, 500) 无数字 z-index。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ExportOptionsModal = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const MODAL_ID = 'ux-export-options-modal';
  const STYLE_ID = 'ux-export-options-modal-style';
  let activeCallback = null;

  function isEnLocale() {
    if (root.I18N && typeof root.I18N.getLocale === 'function') {
      try { return String(root.I18N.getLocale() || '').toLowerCase().startsWith('en'); } catch (_) { /* ignore */ }
    }
    return false;
  }

  function currentUnitSystem() {
    if (root.I18N && typeof root.I18N.getUnitSystem === 'function') {
      try { return root.I18N.getUnitSystem() || 'metric'; } catch (_) { /* ignore */ }
    }
    return 'metric';
  }

  function injectStyles(doc) {
    if (!doc || doc.getElementById(STYLE_ID)) return;
    const style = doc.createElement('style');
    style.id = STYLE_ID;
    style.textContent = [
      '.eom-backdrop{position:fixed;inset:0;display:none;align-items:center;justify-content:center;background:color-mix(in srgb,var(--ui-slate-900) 48%,transparent);z-index:var(--z-modal);padding:var(--ui-space-4);}',
      '.eom-backdrop.open{display:flex;}',
      '.eom-card{width:100%;max-width:28.75rem;padding:var(--ui-space-2);background:var(--ui-modal-frame-bg);backdrop-filter:var(--ui-blur-modal-frame);-webkit-backdrop-filter:var(--ui-blur-modal-frame);border:1px solid var(--ui-modal-frame-border);border-radius:var(--ui-radius-card);box-shadow:var(--ui-shadow-modal-frame);overflow:hidden;font-family:inherit;color:var(--ui-text-primary);}',
      '.eom-head{display:flex;align-items:center;justify-content:space-between;padding:var(--ui-space-2) var(--ui-space-3);background:transparent;color:var(--ui-text-primary);border-bottom:none;}',
      '.eom-head h3{margin:0;font-size:var(--ui-text-lg);font-weight:var(--ui-weight-semibold);line-height:var(--ui-leading-tight);}',
      '.eom-close{border:none;background:transparent;color:var(--ui-text-muted);font-size:var(--ui-text-md);cursor:pointer;line-height:1;width:var(--ui-h-sm);height:var(--ui-h-sm);border-radius:var(--ui-radius-control);}',
      '.eom-close:hover{background:var(--ui-bg-muted);color:var(--ui-text-primary);}',
      '.eom-body{padding:var(--ui-space-5) var(--ui-space-6);background:var(--ui-modal-content-bg);border:1px solid var(--ui-modal-content-border);border-radius:var(--ui-radius-md);box-shadow:var(--ui-shadow-card);display:flex;flex-direction:column;gap:var(--ui-space-3);}',
      '.eom-hint{margin:0;font-size:var(--ui-text-xs);color:var(--ui-text-secondary);background:var(--ui-bg-subtle);border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-control);padding:var(--ui-space-2) var(--ui-space-3);}',
      '.eom-grid{display:grid;grid-template-columns:1fr 1fr;gap:var(--ui-space-3);}',
      '.eom-field{display:flex;flex-direction:column;gap:var(--ui-space-1);}',
      '.eom-field label{font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);color:var(--ui-text-secondary);}',
      '.eom-field input,.eom-field select{height:var(--ui-h-md);padding:0 var(--ui-pad-x-md);border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-control);font-size:var(--ui-text-sm);color:var(--ui-text-primary);background:var(--ui-bg-surface);}',
      '.eom-field input:focus,.eom-field select:focus{outline:none;border-color:var(--ui-accent);box-shadow:var(--ui-focus-ring);}',
      '.eom-foot{display:flex;align-items:center;justify-content:flex-end;gap:var(--ui-space-2);padding:var(--ui-space-2) var(--ui-space-3);background:transparent;border-top:none;}',
      '.eom-btn{height:var(--ui-h-md);padding:0 var(--ui-pad-x-md);border-radius:var(--ui-radius-control);border:1px solid var(--ui-border-default);background:var(--ui-bg-surface);color:var(--ui-text-secondary);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);line-height:var(--ui-leading-tight);cursor:pointer;}',
      '.eom-btn:hover{background:var(--ui-bg-subtle);border-color:var(--ui-border-strong);color:var(--ui-text-primary);}',
      '.eom-btn.primary{background:var(--ui-accent);border-color:var(--ui-accent);color:var(--ui-text-inverse);}',
      '.eom-btn.primary:hover{background:var(--ui-accent-hover);border-color:var(--ui-accent-hover);}',
      '.eom-btn.accent{background:var(--ui-success-solid);border-color:var(--ui-success-solid);color:var(--ui-text-inverse);}',
      '.eom-btn.accent:hover{background:var(--ui-success-hover);border-color:var(--ui-success-hover);}',
    ].join('\n');
    (doc.head || doc.documentElement).appendChild(style);
  }

  function ensureModal(doc) {
    const en = isEnLocale();
    let modal = doc.getElementById(MODAL_ID);
    if (modal && modal.dataset.locale === (en ? 'en' : 'zh')) return modal;
    if (modal) modal.remove();
    injectStyles(doc);
    modal = doc.createElement('div');
    modal.id = MODAL_ID;
    modal.dataset.locale = en ? 'en' : 'zh';
    modal.className = 'eom-backdrop';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.innerHTML = [
      '<div class="eom-card">',
      `  <div class="eom-head"><h3>${en ? 'Export Report Options' : '导出报告选项（可选）'}</h3><button type="button" class="eom-close" data-eom-close aria-label="${en ? 'Close' : '关闭'}" title="${en ? 'Close' : '关闭'}">×</button></div>`,
      '  <div class="eom-body">',
      `    <p class="eom-hint">${en ? 'All fields are optional. Leave blank for instant export.' : '所有抬头字段均为可选；不填写任何内容也可直接一键导出。'}</p>`,
      '    <div class="eom-grid">',
      `      <div class="eom-field"><label for="eom-order-no">${en ? 'Order No.' : '订单号'}</label><input id="eom-order-no" type="text" maxlength="64" placeholder="SO-2026-001"></div>`,
      `      <div class="eom-field"><label for="eom-container-no">${en ? 'Container No.' : '柜号'}</label><input id="eom-container-no" type="text" maxlength="64" placeholder="MSCU1234567"></div>`,
      '    </div>',
      `    <div class="eom-field"><label for="eom-customer">${en ? 'Customer' : '客户名称'}</label><input id="eom-customer" type="text" maxlength="80" placeholder="${en ? 'Customer / Consignee' : '客户或收货方名称'}"></div>`,
      `    <div class="eom-field"><label for="eom-remark">${en ? 'Remark' : '备注'}</label><input id="eom-remark" type="text" maxlength="160" placeholder="${en ? 'Loading or customs notes' : '装柜注意事项或封关备注'}"></div>`,
      '    <div class="eom-grid">',
      `      <div class="eom-field"><label for="eom-edition">${en ? 'Edition' : '报告版本'}</label>`,
      '        <select id="eom-edition">',
      `          <option value="full">${en ? 'Full Ops (All Steps / 5 Sheets)' : '完整作业版（含分步/5表）'}</option>`,
      `          <option value="client">${en ? 'Client Brief (Summary / 2 Sheets)' : '精简客户版（总览+清单）'}</option>`,
      '        </select>',
      '      </div>',
      `      <div class="eom-field"><label for="eom-dpi">${en ? 'PDF Resolution' : 'PDF 清晰度'}</label>`,
      '        <select id="eom-dpi">',
      `          <option value="150">${en ? 'Standard (150 DPI)' : '标准 150 DPI'}</option>`,
      `          <option value="200">${en ? 'Print HD (200 DPI)' : '打印高清 200 DPI'}</option>`,
      '        </select>',
      '      </div>',
      '    </div>',
      '  </div>',
      '  <div class="eom-foot">',
      `    <button type="button" class="eom-btn" data-eom-close>${en ? 'Cancel' : '取消'}</button>`,
      `    <button type="button" class="eom-btn primary" data-eom-export="pdf">${en ? 'Export PDF' : '📄 导出 PDF 图纸'}</button>`,
      `    <button type="button" class="eom-btn accent" data-eom-export="excel">${en ? 'Export Excel' : '📊 导出 Excel 指导书'}</button>`,
      '  </div>',
      '</div>',
    ].join('\n');
    doc.body.appendChild(modal);

    modal.addEventListener('click', function (ev) {
      if (ev.target === modal || (ev.target && ev.target.hasAttribute('data-eom-close'))) {
        close();
        return;
      }
      const fmt = ev.target && ev.target.getAttribute && ev.target.getAttribute('data-eom-export');
      if (fmt === 'pdf' || fmt === 'excel') {
        const opts = readValues(doc);
        const cb = activeCallback;
        close();
        if (typeof cb === 'function') cb(fmt, opts);
      }
    });
    return modal;
  }

  function readValues(doc) {
    const val = (id) => {
      const el = doc && doc.getElementById(id);
      return el ? String(el.value || '').trim() : '';
    };
    const dpiVal = Number(val('eom-dpi') || 150);
    return {
      order_no: val('eom-order-no'),
      container_no: val('eom-container-no'),
      customer: val('eom-customer'),
      remark: val('eom-remark'),
      edition: val('eom-edition') === 'client' ? 'client' : 'full',
      dpi: dpiVal >= 180 ? 200 : 150,
      unit_system: currentUnitSystem(),
    };
  }

  function open(onExport) {
    const doc = root.document;
    if (!doc || !doc.body) return;
    activeCallback = typeof onExport === 'function' ? onExport : null;
    const modal = ensureModal(doc);
    modal.classList.add('open');
  }

  function close() {
    const doc = root.document;
    const modal = doc && doc.getElementById(MODAL_ID);
    if (modal) modal.classList.remove('open');
    activeCallback = null;
  }

  return { open, close, readValues };
});
