/**
 * 订单级多柜规划 — 弹窗样式（M3）。
 *
 * 职责：集中维护 .op-* 样式，避免污染 index.html 的全局 CSS。
 * 被谁调用：frontend/src/orderPlannerUI.js。
 */
(function (root) {
  'use strict';

  const CSS = `
  .op-overlay{position:fixed;inset:0;background:rgba(15,23,42,.48);backdrop-filter:blur(4px);z-index:10000;display:flex;align-items:center;justify-content:center;padding:18px;}
  .op-overlay[hidden]{display:none!important;}
  .op-panel{width:min(980px,96vw);max-height:92vh;background:#fff;border-radius:18px;box-shadow:0 24px 80px rgba(15,23,42,.35);display:flex;flex-direction:column;overflow:hidden;font-family:inherit;color:#0f172a;}
  .op-header{display:flex;justify-content:space-between;align-items:flex-start;padding:18px 22px;border-bottom:1px solid #e2e8f0;background:linear-gradient(135deg,#f0fdfa,#f8fafc);}
  .op-title{font-size:17px;font-weight:800;color:#0f172a;}
  .op-subtitle{font-size:11px;color:#64748b;margin-top:4px;}
  .op-close{border:1px solid #e2e8f0;background:#fff;border-radius:8px;width:30px;height:30px;cursor:pointer;color:#475569;font-size:14px;}
  .op-body{padding:18px 22px;overflow-y:auto;}
  .op-section{border:1px solid #e2e8f0;border-radius:14px;padding:14px 16px;margin-bottom:14px;background:#fff;}
  .op-section[hidden]{display:none!important;}
  .op-section-title{font-size:12px;font-weight:800;color:#0f172a;margin-bottom:10px;display:flex;justify-content:space-between;gap:8px;}
  .op-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;}
  .op-card{background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:8px 10px;}
  .op-card-k{font-size:10px;color:#64748b;font-weight:700;}
  .op-card-v{font-size:14px;color:#0f172a;font-weight:800;margin-top:2px;word-break:break-word;}
  .op-type-row{display:grid;grid-template-columns:24px 60px 1fr 154px;align-items:center;gap:8px;padding:7px 0;border-bottom:1px dashed #e2e8f0;}
  .op-type-row:last-child{border-bottom:none;}
  .op-type-code{font-weight:800;font-size:12px;color:#0f172a;}
  .op-type-dims{font-size:11px;color:#64748b;}
  .op-type-cost{display:flex;align-items:center;gap:4px;justify-content:flex-end;font-size:10px;color:#94a3b8;font-weight:700;}
  .op-cost{width:92px;padding:5px 8px;border:1px solid #cbd5e1;border-radius:7px;font-size:12px;font-weight:700;color:#0f172a;}
  .op-row{display:flex;gap:14px;flex-wrap:wrap;margin-top:12px;}
  .op-field{display:flex;flex-direction:column;gap:4px;font-size:11px;font-weight:700;color:#475569;}
  .op-field select,.op-field input{padding:6px 8px;border:1px solid #cbd5e1;border-radius:8px;font-size:12px;color:#0f172a;background:#fff;}
  .op-actions{display:flex;gap:10px;margin-top:14px;flex-wrap:wrap;}
  .op-btn{border:none;border-radius:10px;padding:9px 16px;font-size:12px;font-weight:800;cursor:pointer;background:linear-gradient(135deg,#0d9488,#0f766e);color:#fff;}
  .op-btn:disabled{opacity:.5;cursor:not-allowed;}
  .op-btn.secondary{background:#fff;border:1px solid #cbd5e1;color:#475569;}
  .op-btn-sm{padding:6px 10px;font-size:11px;border-radius:8px;}
  .op-hint{font-size:10px;color:#94a3b8;margin-top:8px;line-height:1.5;}
  .op-progress-head{display:flex;justify-content:space-between;font-size:11px;font-weight:700;color:#475569;margin-bottom:6px;gap:10px;}
  .op-progress-bar{height:8px;background:#e2e8f0;border-radius:999px;overflow:hidden;}
  .op-progress-fill{height:100%;width:5%;background:linear-gradient(90deg,#14b8a6,#0ea5e9);transition:width .3s ease;}
  .op-container-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:9px 0;border-bottom:1px dashed #e2e8f0;}
  .op-container-row:last-child{border-bottom:none;}
  .op-container-main{font-size:12px;color:#0f172a;font-weight:700;}
  .op-container-stops{font-size:10px;color:#64748b;}
  .op-gate{display:inline-block;padding:2px 7px;border-radius:999px;font-size:10px;font-weight:800;}
  .op-gate.pass{background:#dcfce7;color:#166534;}
  .op-gate.warn{background:#fef3c7;color:#92400e;}
  .op-gate.reject{background:#fee2e2;color:#991b1b;}
  .op-gate.unknown{background:#e2e8f0;color:#475569;}
  .op-view3d{margin-left:auto;}
  .op-list{margin:6px 0 0 0;padding-left:18px;font-size:11px;color:#475569;line-height:1.6;}
  .op-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;}
  .op-chip{background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;border-radius:999px;padding:3px 8px;font-size:10px;font-weight:700;}
  .op-error{background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:10px;padding:10px 12px;font-size:11px;font-weight:700;white-space:pre-wrap;}
  .op-empty{color:#94a3b8;font-size:12px;text-align:center;padding:12px;}
  @media(max-width:720px){
    .op-cards{grid-template-columns:repeat(2,minmax(0,1fr));}
    .op-type-row{grid-template-columns:20px 52px 1fr;}
    .op-type-cost{grid-column:1/-1;justify-self:end;}
    .op-panel{max-height:96vh;}
  }`;

  function inject() {
    if (document.getElementById('op-style')) return;
    const style = document.createElement('style');
    style.id = 'op-style';
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  root.OrderPlannerStyles = { CSS, inject };
})(typeof window !== 'undefined' ? window : globalThis);
