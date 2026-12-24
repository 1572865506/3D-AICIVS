/**
 * toastManager.js — 四级降噪通知管理器（S1 轻胶囊 + S2 Toast 栈）
 * 挂载 window.ToastManager 与向后兼容的 window.showToast(msg, type, customTitle)。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) {
    root.ToastManager = api;
    root.showToast = function (msg, type, customTitle) { return api.showToast(msg, type, customTitle); };
  }
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const STYLE_ID = 'ux-toast-manager-style', S1_ID = 'ux-slot-s1-capsule', S2_ID = 'global-toast-container';
  const MAX_S2_VISIBLE = 2, DEDUP_WINDOW_MS = 1500, T1_DURATION_MS = 1800;
  const CSS = `
    .tm-capsule{display:inline-flex;align-items:center;gap:var(--ui-space-2);padding:var(--ui-space-2) var(--ui-space-3);border-radius:var(--ui-radius-pill);background:var(--ui-hud-bg);backdrop-filter:var(--ui-blur-hud);-webkit-backdrop-filter:var(--ui-blur-hud);color:var(--ui-hud-text);border:1px solid var(--ui-hud-border);box-shadow:var(--ui-shadow-hud);font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);line-height:var(--ui-leading-tight);max-width:32.5rem;animation:tmIn var(--ui-duration-fast) var(--ui-ease);}
    .tm-capsule-dot{width:0.4375rem;height:0.4375rem;border-radius:50%;background:var(--ui-hud-accent);flex:0 0 0.4375rem;}
    .tm-card{width:min(21rem,100%);max-width:100%;box-sizing:border-box;background:var(--ui-hud-bg);backdrop-filter:var(--ui-blur-hud);-webkit-backdrop-filter:var(--ui-blur-hud);color:var(--ui-hud-text);border:1px solid var(--ui-hud-border);border-radius:var(--ui-radius-md);padding:var(--ui-space-3);box-shadow:var(--ui-shadow-hud);display:flex;align-items:flex-start;gap:var(--ui-space-2);font-size:var(--ui-text-sm);line-height:var(--ui-leading-normal);animation:tmIn var(--ui-duration-base) var(--ui-ease);}
    .tm-card.success{border-left:var(--ui-space-1) solid var(--ui-success);} .tm-card.warning{border-left:var(--ui-space-1) solid var(--ui-warning);}
    .tm-card.info{border-left:var(--ui-space-1) solid var(--ui-hud-accent);} .tm-card.error,.tm-card.danger{border-left:var(--ui-space-1) solid var(--ui-danger);}
    .tm-icon{width:1.375rem;height:1.375rem;border-radius:var(--ui-radius-control);display:flex;align-items:center;justify-content:center;flex:0 0 1.375rem;font-size:var(--ui-text-sm);font-weight:var(--ui-weight-semibold);}
    .tm-card.success .tm-icon{background:color-mix(in srgb,var(--ui-success) 20%,transparent);color:var(--ui-success);} .tm-card.warning .tm-icon{background:color-mix(in srgb,var(--ui-warning) 20%,transparent);color:var(--ui-warning);}
    .tm-card.info .tm-icon{background:var(--ui-hud-accent-bg);color:var(--ui-hud-accent);} .tm-card.error .tm-icon,.tm-card.danger .tm-icon{background:color-mix(in srgb,var(--ui-danger) 22%,transparent);color:var(--ui-danger);}
    .tm-body-wrap{flex:1;min-width:0;} .tm-head{display:flex;align-items:center;gap:var(--ui-space-1);margin-bottom:2px;}
    .tm-title{font-weight:var(--ui-weight-semibold);font-size:var(--ui-text-sm);color:var(--ui-hud-text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
    .tm-badge{display:inline-flex;align-items:center;padding:0 var(--ui-space-1);height:1.0625rem;border-radius:var(--ui-radius-pill);background:var(--ui-hud-accent-bg);color:var(--ui-hud-accent);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);flex:0 0 auto;}
    .tm-msg{font-size:var(--ui-text-xs);color:var(--ui-hud-muted);word-break:break-word;} .tm-actions{display:flex;align-items:center;gap:var(--ui-space-1);margin-top:var(--ui-space-2);}
    .tm-btn{border:1px solid var(--ui-hud-border);background:color-mix(in srgb,var(--ui-bg-surface) 8%,transparent);color:var(--ui-hud-text);border-radius:var(--ui-radius-control);padding:var(--ui-space-1) var(--ui-pad-x-sm);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer;}
    .tm-btn:hover{background:color-mix(in srgb,var(--ui-bg-surface) 18%,transparent);} .tm-close{color:var(--ui-text-subtle);background:transparent;border:none;font-size:var(--ui-text-md);cursor:pointer;padding:0 2px;line-height:1;}
    .tm-close:hover{color:var(--ui-hud-text);} @keyframes tmIn{from{opacity:0;transform:translateY(-0.375rem) scale(.97);}to{opacity:1;transform:none;}}
  `;

  const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  function createToastManager(win) {
    const doc = win && win.document;
    let seq = 0, s1Item = null;
    const s2Items = [];

    function ensureSlot(id, cls) {
      if (!doc || !doc.body || typeof doc.createElement !== 'function') return null;
      if (doc.head && !doc.getElementById(STYLE_ID)) {
        const st = doc.createElement('style'); st.id = STYLE_ID; st.textContent = CSS; doc.head.appendChild(st);
      }
      let el = doc.getElementById(id);
      if (!el) { el = doc.createElement('div'); el.id = id; el.className = cls; doc.body.appendChild(el); }
      else if (el.className !== cls) el.className = cls;
      return el;
    }

    function normalizeType(type) {
      const t = String(type || 'success').toLowerCase();
      return (t === 'danger' || t === 'error') ? 'error' : ((t === 'warning' || t === 'warn') ? 'warning' : (t === 'info' ? 'info' : 'success'));
    }

    function resolveLevel(opts, normType) {
      if (opts.level === 'T1' || opts.level === 'T2' || opts.level === 'T4') return opts.level;
      if (normType === 'error') return 'T4';
      return (normType === 'info' && !opts.detail && !opts.action) ? 'T1' : 'T2';
    }

    const defaultDuration = (lv, t) => lv === 'T4' ? 0 : (lv === 'T1' ? T1_DURATION_MS : (t === 'warning' ? 6000 : 4000));
    const defaultTitle = (t) => t === 'success' ? '操作成功' : (t === 'warning' ? '装载提示' : (t === 'error' ? '操作异常' : '系统提示'));

    function scheduleAutoDismiss(item) {
      if (item.timer) { clearTimeout(item.timer); item.timer = null; }
      if (!item.remaining || item.remaining <= 0 || item.paused) return;
      item.startedAt = Date.now();
      item.timer = setTimeout(function () { dismiss(item.id); }, item.remaining);
    }

    function pauseItem(item) {
      if (!item || item.paused || !item.timer) return;
      clearTimeout(item.timer); item.timer = null;
      item.remaining = Math.max(200, item.remaining - (Date.now() - item.startedAt));
      item.paused = true;
    }

    function resumeItem(item) {
      if (!item || !item.paused) return;
      item.paused = false;
      scheduleAutoDismiss(item);
    }

    function renderS1() {
      const slot = ensureSlot(S1_ID, 'slot-s1-capsule');
      if (!slot) return;
      if (!s1Item) { slot.innerHTML = ''; return; }
      const text = s1Item.title && s1Item.title !== '系统提示' ? (s1Item.title + ' · ' + s1Item.message) : s1Item.message;
      const badge = s1Item.count > 1 ? '<span class="tm-badge">×' + s1Item.count + '</span>' : '';
      slot.innerHTML = '<div class="tm-capsule" role="status" aria-live="polite" data-tm-id="' + s1Item.id + '"><span class="tm-capsule-dot"></span><span>' + esc(text) + '</span>' + badge + '</div>';
    }

    function renderS2() {
      const slot = ensureSlot(S2_ID, 'slot-s2-toast');
      if (!slot) return;
      slot.innerHTML = '';
      for (let i = 0; i < s2Items.length; i++) {
        const it = s2Items[i];
        const card = doc.createElement('div');
        card.className = 'tm-card ' + it.type;
        card.setAttribute('data-tm-id', it.id);
        card.setAttribute('role', it.level === 'T4' ? 'alert' : 'status');
        const icon = it.type === 'success' ? '✓' : (it.type === 'error' ? '✕' : (it.type === 'info' ? '⚡' : '!'));
        const badge = it.count > 1 ? '<span class="tm-badge">×' + it.count + '</span>' : '';
        const copyBtn = it.level === 'T4' ? '<button type="button" class="tm-btn" data-tm-copy="1">复制详情</button>' : '';
        const actBtn = it.action && it.action.label ? '<button type="button" class="tm-btn" data-tm-action="1">' + esc(it.action.label) + '</button>' : '';
        card.innerHTML = '<div class="tm-icon">' + icon + '</div><div class="tm-body-wrap"><div class="tm-head"><span class="tm-title">' + esc(it.title) + '</span>' + badge + '</div><div class="tm-msg">' + esc(it.message) + '</div>' + ((copyBtn || actBtn) ? '<div class="tm-actions">' + actBtn + copyBtn + '</div>' : '') + '</div><button type="button" class="tm-close" data-tm-close="1" title="关闭">✕</button>';
        card.addEventListener('mouseenter', function () { pauseItem(it); });
        card.addEventListener('mouseleave', function () { resumeItem(it); });
        card.addEventListener('click', function (e) {
          const t = e && e.target;
          if (!t || typeof t.closest !== 'function') return;
          if (t.closest('[data-tm-close]')) { dismiss(it.id); return; }
          if (t.closest('[data-tm-copy]')) {
            const payload = '[' + it.timestamp + '] ' + it.title + '\n' + it.message + (it.detail ? '\n' + it.detail : '');
            if (win && win.navigator && win.navigator.clipboard && win.navigator.clipboard.writeText) win.navigator.clipboard.writeText(payload).catch(function () {});
            t.closest('[data-tm-copy]').textContent = '已复制';
            return;
          }
          if (t.closest('[data-tm-action]') && it.action && typeof it.action.onClick === 'function') it.action.onClick(it);
        });
        slot.appendChild(card);
      }
    }

    function notify(rawOpts) {
      const opts = (rawOpts && typeof rawOpts === 'object') ? rawOpts : { message: String(rawOpts || '') };
      const normType = normalizeType(opts.type);
      const level = resolveLevel(opts, normType);
      const message = String(opts.message || '');
      const title = String(opts.title || defaultTitle(normType));
      const key = String(opts.key || (level + '|' + normType + '|' + title + '|' + message));
      const duration = opts.duration !== undefined ? Number(opts.duration) : defaultDuration(level, normType);
      const now = Date.now();

      if (level === 'T1') {
        if (s1Item && s1Item.timer) clearTimeout(s1Item.timer);
        const count = (s1Item && s1Item.key === key && (now - s1Item.updatedAt) <= DEDUP_WINDOW_MS) ? s1Item.count + 1 : 1;
        s1Item = { id: 'tm-' + (++seq), level, type: normType, title, message, key, count, updatedAt: now, remaining: duration, paused: false, timer: null };
        renderS1();
        scheduleAutoDismiss(s1Item);
        return s1Item.id;
      }

      const existing = s2Items.find(function (it) { return it.key === key && (now - it.updatedAt) <= DEDUP_WINDOW_MS; });
      if (existing) {
        existing.count += 1; existing.updatedAt = now; existing.message = message;
        if (duration > 0) { existing.remaining = duration; if (!existing.paused) scheduleAutoDismiss(existing); }
        renderS2();
        return existing.id;
      }

      while (s2Items.length >= MAX_S2_VISIBLE) {
        const evictIdx = s2Items.findIndex(function (it) { return it.level !== 'T4'; });
        const [dropped] = s2Items.splice(evictIdx >= 0 ? evictIdx : 0, 1);
        if (dropped && dropped.timer) clearTimeout(dropped.timer);
      }

      const item = {
        id: 'tm-' + (++seq), level, type: normType, title, message, key,
        detail: opts.detail ? String(opts.detail) : '', action: opts.action || null,
        count: 1, updatedAt: now, timestamp: new Date(now).toISOString(),
        remaining: duration, paused: false, timer: null,
      };
      s2Items.push(item);
      renderS2();
      scheduleAutoDismiss(item);
      return item.id;
    }

    function dismiss(id) {
      if (s1Item && s1Item.id === id) { if (s1Item.timer) clearTimeout(s1Item.timer); s1Item = null; renderS1(); return true; }
      const idx = s2Items.findIndex(function (it) { return it.id === id; });
      if (idx >= 0) { const [r] = s2Items.splice(idx, 1); if (r && r.timer) clearTimeout(r.timer); renderS2(); return true; }
      return false;
    }

    function clear() {
      if (s1Item && s1Item.timer) clearTimeout(s1Item.timer);
      s1Item = null;
      while (s2Items.length) { const it = s2Items.pop(); if (it && it.timer) clearTimeout(it.timer); }
      renderS1(); renderS2();
    }

    function showToast(msg, type, customTitle) {
      return notify({ message: String(msg == null ? '' : msg), type: type || 'success', title: customTitle || '' });
    }

    function getState() {
      return {
        s1: s1Item ? { id: s1Item.id, level: s1Item.level, message: s1Item.message, count: s1Item.count } : null,
        s2: s2Items.map(function (it) { return { id: it.id, level: it.level, type: it.type, title: it.title, message: it.message, count: it.count, remaining: it.remaining, paused: it.paused }; }),
      };
    }

    return { notify, dismiss, clear, showToast, getState, createToastManager };
  }

  return createToastManager(root);
});
