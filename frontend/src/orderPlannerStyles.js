/**
 * 订单级多柜规划 — 弹窗样式（M3）。
 *
 * 职责：集中维护 .op-* 样式，复用 design/tokens.css 令牌与 1920×1080 rem 标尺，避免污染全局 CSS。
 * 被谁调用：frontend/src/orderPlannerUI.js。
 */
(function (root) {
  'use strict';

  const CSS = `
  .op-overlay{position:fixed;inset:0;background:color-mix(in srgb,var(--ui-slate-900) 48%,transparent);z-index:var(--z-modal);display:flex;align-items:center;justify-content:center;padding:var(--ui-space-4);}
  .op-overlay[hidden]{display:none;}
  .op-panel{width:min(61.25rem,96vw);max-height:92vh;padding:var(--ui-space-2);background:var(--ui-modal-frame-bg);backdrop-filter:var(--ui-blur-modal-frame);-webkit-backdrop-filter:var(--ui-blur-modal-frame);border:1px solid var(--ui-modal-frame-border);border-radius:var(--ui-radius-card);box-shadow:var(--ui-shadow-modal-frame);display:flex;flex-direction:column;overflow:hidden;font-family:inherit;color:var(--ui-text-primary);}
  .op-header{display:flex;justify-content:space-between;align-items:flex-start;padding:var(--ui-space-2) var(--ui-space-3);border-bottom:none;background:transparent;}
  .op-title{font-size:var(--ui-text-lg);font-weight:var(--ui-weight-bold);color:var(--ui-text-primary);}
  .op-subtitle{font-size:var(--ui-text-xs);color:var(--ui-text-muted);margin-top:var(--ui-space-1);}
  .op-body{padding:var(--ui-space-4) var(--ui-space-5);overflow-y:auto;background:var(--ui-modal-content-bg);border:1px solid var(--ui-modal-content-border);border-radius:var(--ui-radius-md);box-shadow:var(--ui-shadow-card);}
  .op-section{border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-card);padding:var(--ui-space-3) var(--ui-space-4);margin-bottom:var(--ui-space-3);background:var(--ui-bg-surface);}
  .op-section[hidden]{display:none;}
  .op-section-title{font-size:var(--ui-text-sm);font-weight:var(--ui-weight-bold);color:var(--ui-text-primary);margin-bottom:var(--ui-space-2);display:flex;justify-content:space-between;gap:var(--ui-space-2);}
  .op-meta-muted{font-weight:var(--ui-weight-semibold);color:var(--ui-text-subtle);}
  .op-mt-3{margin-top:var(--ui-space-3);}
  .op-cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:var(--ui-space-2);}
  .op-card{background:var(--ui-bg-subtle);border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-md);padding:var(--ui-space-2) var(--ui-space-3);}
  .op-card-k{font-size:var(--ui-text-xs);color:var(--ui-text-muted);font-weight:var(--ui-weight-semibold);}
  .op-card-v{font-size:var(--ui-text-md);color:var(--ui-text-primary);font-weight:var(--ui-weight-bold);margin-top:2px;word-break:break-word;font-variant-numeric:tabular-nums;}
  .op-type-row{display:grid;grid-template-columns:1.5rem 3.75rem 1fr 9.625rem;align-items:center;gap:var(--ui-space-2);padding:var(--ui-space-2) 0;border-bottom:1px dashed var(--ui-border-subtle);}
  .op-type-row:last-child{border-bottom:none;}
  .op-type-code{font-weight:var(--ui-weight-bold);font-size:var(--ui-text-sm);color:var(--ui-text-primary);}
  .op-type-dims{font-size:var(--ui-text-xs);color:var(--ui-text-muted);}
  .op-type-cost{display:flex;align-items:center;gap:var(--ui-space-1);justify-content:flex-end;font-size:var(--ui-text-xs);color:var(--ui-text-subtle);font-weight:var(--ui-weight-semibold);}
  .op-cost{width:5.75rem;height:var(--ui-h-sm);padding:0 var(--ui-space-2);border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-control);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);color:var(--ui-text-primary);}
  .op-row{display:flex;gap:var(--ui-space-3);flex-wrap:wrap;margin-top:var(--ui-space-3);}
  .op-field{display:flex;flex-direction:column;gap:var(--ui-space-1);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);color:var(--ui-text-secondary);}
  .op-field select,.op-field input{height:var(--ui-h-sm);padding:0 var(--ui-space-2);border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-control);font-size:var(--ui-text-sm);color:var(--ui-text-primary);background:var(--ui-bg-surface);}
  .op-actions{display:flex;gap:var(--ui-space-2);margin-top:var(--ui-space-3);flex-wrap:wrap;}
  .op-hint{font-size:var(--ui-text-xs);color:var(--ui-text-subtle);margin-top:var(--ui-space-2);line-height:var(--ui-leading-normal);}
  .op-progress-head{display:flex;justify-content:space-between;font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);color:var(--ui-text-secondary);margin-bottom:var(--ui-space-1);gap:var(--ui-space-2);}
  .op-progress-bar{height:var(--ui-space-2);background:var(--ui-border-subtle);border-radius:var(--ui-radius-pill);overflow:hidden;}
  .op-progress-fill{height:100%;width:5%;background:linear-gradient(90deg,var(--ui-accent),var(--ui-hud-accent));transition:width var(--ui-duration-base) var(--ui-ease);}
  .op-container-row{display:flex;align-items:center;gap:var(--ui-space-2);flex-wrap:wrap;padding:var(--ui-space-2) 0;border-bottom:1px dashed var(--ui-border-subtle);}
  .op-container-row:last-child{border-bottom:none;}
  .op-container-main{font-size:var(--ui-text-sm);color:var(--ui-text-primary);font-weight:var(--ui-weight-semibold);}
  .op-container-stops{font-size:var(--ui-text-xs);color:var(--ui-text-muted);}
  .op-gate{display:inline-block;padding:2px var(--ui-space-2);border-radius:var(--ui-radius-pill);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-bold);}
  .op-gate.pass{background:var(--ui-success-bg);color:var(--ui-success-text);}
  .op-gate.warn{background:var(--ui-warning-bg);color:var(--ui-warning-text);}
  .op-gate.reject{background:var(--ui-danger-bg);color:var(--ui-danger-text);}
  .op-gate.unknown{background:var(--ui-border-subtle);color:var(--ui-text-secondary);}
  .op-view3d{margin-left:auto;}
  .op-list{margin:var(--ui-space-1) 0 0 0;padding-left:var(--ui-space-4);font-size:var(--ui-text-xs);color:var(--ui-text-secondary);line-height:var(--ui-leading-normal);}
  .op-chips{display:flex;flex-wrap:wrap;gap:var(--ui-space-1);margin-top:var(--ui-space-1);}
  .op-chip{background:var(--ui-warning-bg);border:1px solid var(--ui-warning-border);color:var(--ui-warning-text);border-radius:var(--ui-radius-pill);padding:2px var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);}
  .op-error{background:var(--ui-danger-bg);border:1px solid var(--ui-danger-border);color:var(--ui-danger-text);border-radius:var(--ui-radius-md);padding:var(--ui-space-2) var(--ui-space-3);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);white-space:pre-wrap;}
  .op-empty{color:var(--ui-text-subtle);font-size:var(--ui-text-sm);text-align:center;padding:var(--ui-space-3);}
  :root[data-layout="mini"] .op-cards{grid-template-columns:repeat(2,minmax(0,1fr));}
  :root[data-layout="mini"] .op-type-row{grid-template-columns:1.25rem 3.25rem 1fr;}
  :root[data-layout="mini"] .op-type-cost{grid-column:1/-1;justify-self:end;}
  :root[data-layout="mini"] .op-panel{max-height:96vh;}`;

  function inject() {
    if (document.getElementById('op-style')) return;
    const style = document.createElement('style');
    style.id = 'op-style';
    style.textContent = CSS;
    document.head.appendChild(style);
  }

  root.OrderPlannerStyles = { CSS, inject };
})(typeof window !== 'undefined' ? window : globalThis);
