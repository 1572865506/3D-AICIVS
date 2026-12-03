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
      '.eom-backdrop{position:fixed;inset:0;display:none;align-items:center;justify-content:center;background:rgba(15,23,42,0.48);backdrop-filter:blur(2px);z-index:var(--z-modal, 500);padding:16px;}',
      '.eom-backdrop.open{display:flex;}',
      '.eom-card{width:100%;max-width:460px;background:#ffffff;border:1px solid #cbd5e1;border-radius:14px;box-shadow:0 20px 44px rgba(15,23,42,0.22);overflow:hidden;font-family:inherit;color:#0f172a;}',
      '.eom-head{display:flex;align-items:center;justify-content:space-between;padding:14px 18px;background:#13315c;color:#ffffff;}',
      '.eom-head h3{margin:0;font-size:15px;font-weight:700;}',
      '.eom-close{border:none;background:transparent;color:#cbd5e1;font-size:18px;cursor:pointer;line-height:1;padding:2px 6px;}',
      '.eom-close:hover{color:#ffffff;}',
      '.eom-body{padding:16px 18px;display:flex;flex-direction:column;gap:12px;}',
      '.eom-hint{margin:0;font-size:12px;color:#475569;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:8px 10px;}',
      '.eom-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;}',
      '.eom-field{display:flex;flex-direction:column;gap:4px;}',
      '.eom-field label{font-size:12px;font-weight:700;color:#334155;}',
      '.eom-field input,.eom-field select{height:34px;padding:0 10px;border:1px solid #cbd5e1;border-radius:8px;font-size:13px;color:#0f172a;background:#ffffff;}',
      '.eom-field input:focus,.eom-field select:focus{outline:none;border-color:#2563eb;box-shadow:0 0 0 2px rgba(37,99,235,0.16);}',
      '.eom-foot{display:flex;align-items:center;justify-content:flex-end;gap:8px;padding:12px 18px;background:#f8fafc;border-top:1px solid #e2e8f0;}',
      '.eom-btn{height:34px;padding:0 14px;border-radius:8px;border:1px solid #cbd5e1;background:#ffffff;color:#334155;font-size:12.5px;font-weight:700;cursor:pointer;}',
      '.eom-btn:hover{background:#f1f5f9;}',
      '.eom-btn.primary{background:#13315c;border-color:#13315c;color:#ffffff;}',
      '.eom-btn.primary:hover{background:#1e3a5f;}',
      '.eom-btn.accent{background:#059669;border-color:#059669;color:#ffffff;}',
      '.eom-btn.accent:hover{background:#047857;}',
    ].join('\n');
    (doc.head || doc.documentElement).appendChild(style);
  }

  function ensureModal(doc) {
    let modal = doc.getElementById(MODAL_ID);
    if (modal) return modal;
    injectStyles(doc);
    const en = isEnLocale();
    modal = doc.createElement('div');
    modal.id = MODAL_ID;
    modal.className = 'eom-backdrop';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.innerHTML = [
      '<div class="eom-card">',
      `  <div class="eom-head"><h3>${en ? 'Export Report Options' : '导出报告选项（可选）'}</h3><button type="button" class="eom-close" data-eom-close aria-label="Close">×</button></div>`,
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
