/**
 * jobProgress.js
 * 非阻塞式顶部胶囊装柜进度条（无全屏遮罩，计算期间 3D 视口可正常旋转缩放）。
 * 挂载 window.JobProgressUI，展示阶段文案（预检 → 装柜计算 → 安全校验）、计时器与取消按钮。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.JobProgressUI = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STYLE_ID = 'ux-job-progress-style';
  const BAR_ID = 'ux-job-progress-pill';
  const STAGES = [{ idx: 1, label: '预检' }, { idx: 2, label: '装柜计算' }, { idx: 3, label: '安全校验' }];
  const CSS = `
    #${BAR_ID}{position:fixed;top:var(--header-bottom,4.25rem);left:var(--canvas-left,1.25rem);right:var(--canvas-right,1.25rem);margin:0 auto;width:fit-content;z-index:var(--z-popover);display:none;align-items:center;gap:var(--ui-space-2);padding:var(--ui-space-1) var(--ui-space-3);border-radius:var(--ui-radius-pill);background:var(--ui-hud-bg);backdrop-filter:var(--ui-blur-hud);-webkit-backdrop-filter:var(--ui-blur-hud);color:var(--ui-hud-text);border:1px solid var(--ui-hud-border);box-shadow:var(--ui-shadow-hud);font-family:inherit;font-size:var(--ui-text-sm);pointer-events:auto;max-width:calc(100vw - 2rem);}
    #${BAR_ID}.visible{display:inline-flex;} #${BAR_ID}.done .jp-spinner{display:none;}
    .jp-spinner{width:0.8125rem;height:0.8125rem;border-radius:50%;border:2px solid var(--ui-hud-border);border-top-color:var(--ui-hud-accent);animation:jpSpin .75s linear infinite;flex:0 0 0.8125rem;}
    .jp-stages{display:inline-flex;align-items:center;gap:var(--ui-space-1);white-space:nowrap;}
    .jp-stage{color:var(--ui-text-subtle);font-weight:var(--ui-weight-semibold);} .jp-stage.active{color:var(--ui-hud-accent);font-weight:var(--ui-weight-bold);} .jp-stage.done{color:var(--ui-success-border);}
    .jp-sep{color:var(--ui-slate-600);font-size:var(--ui-text-xs);}
    .jp-note{color:var(--ui-hud-muted);font-size:var(--ui-text-xs);max-width:13.75rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .jp-elapsed{color:var(--ui-slate-200);font-variant-numeric:tabular-nums;font-weight:var(--ui-weight-semibold);font-size:var(--ui-text-xs);min-width:2.125rem;text-align:right;}
    .jp-cancel{border:1px solid color-mix(in srgb,var(--ui-danger) 55%,transparent);background:color-mix(in srgb,var(--ui-danger) 18%,transparent);color:var(--ui-danger-border);border-radius:var(--ui-radius-pill);padding:2px var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;white-space:nowrap;}
    .jp-cancel:hover{background:color-mix(in srgb,var(--ui-danger) 35%,transparent);color:var(--ui-text-inverse);}
    @keyframes jpSpin{to{transform:rotate(360deg);}}
  `;

  function createJobProgressUI(win) {
    const doc = win && win.document;
    let el = null, timer = null, hideTimer = null, startTs = 0, running = false, cancelCb = null;

    function ensureEl() {
      if (!doc || !doc.body) return null;
      if (doc.head && !doc.getElementById(STYLE_ID)) {
        const st = doc.createElement('style');
        st.id = STYLE_ID;
        st.textContent = CSS;
        doc.head.appendChild(st);
      }
      if (!el) {
        el = doc.getElementById(BAR_ID);
        if (!el) {
          el = doc.createElement('div');
          el.id = BAR_ID;
          el.setAttribute('role', 'status');
          el.setAttribute('aria-live', 'polite');
          el.innerHTML =
            '<span class="jp-spinner"></span>' +
            '<span class="jp-stages">' + STAGES.map((s, i) =>
              '<span class="jp-stage" data-jp-stage="' + s.idx + '">' + s.label + '</span>' +
              (i < STAGES.length - 1 ? '<span class="jp-sep">→</span>' : '')
            ).join('') + '</span>' +
            '<span class="jp-note"></span><span class="jp-elapsed">0.0s</span>' +
            '<button type="button" class="jp-cancel" data-jp-cancel="1">取消</button>';
          doc.body.appendChild(el);
          const btn = el.querySelector('[data-jp-cancel]');
          if (btn) btn.addEventListener('click', function () {
            const fn = cancelCb;
            finish({ ok: false, summary: '已取消', holdMs: 250 });
            if (typeof fn === 'function') fn();
          });
        }
      }
      return el;
    }

    function applyStage(idx, note) {
      const stage = Math.max(1, Math.min(3, Number(idx) || 1));
      if (!el) return;
      const nodes = el.querySelectorAll('.jp-stage');
      for (let i = 0; i < nodes.length; i++) {
        const sIdx = Number(nodes[i].getAttribute('data-jp-stage'));
        nodes[i].classList.toggle('active', sIdx === stage);
        nodes[i].classList.toggle('done', sIdx < stage);
      }
      if (note !== undefined) { const n = el.querySelector('.jp-note'); if (n) n.textContent = String(note || ''); }
    }

    function elapsedSec() { return startTs > 0 ? (Date.now() - startTs) / 1000 : 0; }

    function start(opts) {
      const o = (opts && typeof opts === 'object') ? opts : {};
      if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
      if (timer) { clearInterval(timer); timer = null; }
      running = true;
      startTs = Date.now();
      cancelCb = typeof o.onCancel === 'function' ? o.onCancel : null;
      const node = ensureEl();
      if (doc && doc.body && doc.body.classList) doc.body.classList.add('has-job-progress');
      if (node) {
        node.classList.add('visible');
        node.classList.remove('done');
        const btn = node.querySelector('[data-jp-cancel]');
        if (btn) btn.style.display = '';
        const elap = node.querySelector('.jp-elapsed');
        if (elap) elap.textContent = '0.0s';
        applyStage(o.stage || 1, o.note || '');
        timer = setInterval(function () { if (running && elap) elap.textContent = elapsedSec().toFixed(1) + 's'; }, 100);
      }
      return { elapsedSec };
    }

    function setStage(stageOrIdx, note) {
      if (!running) return;
      const idx = typeof stageOrIdx === 'number' ? stageOrIdx : (stageOrIdx === 'solving' ? 2 : (stageOrIdx === 'validating' ? 3 : 1));
      applyStage(idx, note);
    }

    function setNote(text) {
      if (!running || !el) return;
      const n = el.querySelector('.jp-note');
      if (n) n.textContent = String(text || '');
    }

    function finish(opts) {
      const o = (opts && typeof opts === 'object') ? opts : {};
      running = false;
      cancelCb = null;
      if (timer) { clearInterval(timer); timer = null; }
      if (!el) return;
      el.classList.add('done');
      const btn = el.querySelector('[data-jp-cancel]');
      if (btn) btn.style.display = 'none';
      if (o.ok) {
        const nodes = el.querySelectorAll('.jp-stage');
        for (let i = 0; i < nodes.length; i++) { nodes[i].classList.add('done'); nodes[i].classList.remove('active'); }
      }
      if (o.summary) { const n = el.querySelector('.jp-note'); if (n) n.textContent = String(o.summary); }
      const holdMs = o.holdMs !== undefined ? Number(o.holdMs) : (o.ok ? 1200 : 300);
      const clearBodyFlag = function () { if (doc && doc.body && doc.body.classList) doc.body.classList.remove('has-job-progress'); };
      if (holdMs <= 0) { el.classList.remove('visible'); clearBodyFlag(); }
      else hideTimer = setTimeout(function () { if (el && !running) { el.classList.remove('visible'); clearBodyFlag(); } }, holdMs);
    }

    return { start, setStage, setNote, finish, elapsedSec, isRunning: () => running, createJobProgressUI };
  }

  return createJobProgressUI(root);
});
