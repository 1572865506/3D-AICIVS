(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.SaasClient = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const TOKEN_KEY = 'aicivs_jwt';
  const USER_KEY = 'aicivs_user';

  const FALLBACK_PLANS = [
    { id: 'free', name_zh: '免费试用版', name_en: 'Free Trial', price_cny: 0, price_usd: 0, quota_monthly: 5, watermark: true, desc_zh: '每月 5 次算柜 · 含试用水印', desc_en: '5 runs/mo · Trial watermark' },
    { id: 'pro_monthly', name_zh: 'Pro 专业版 (月付)', name_en: 'Pro Monthly', price_cny: 199, price_usd: 29, quota_monthly: 200, watermark: false, desc_zh: '200 次/月 · 去水印 · 完整报告导出', desc_en: '200 runs/mo · No watermark · Exports' },
    { id: 'business_monthly', name_zh: 'Business 团队版', name_en: 'Business Monthly', price_cny: 599, price_usd: 89, quota_monthly: 1000, watermark: false, desc_zh: '1000 次/月 · 只读 3D 分享链接', desc_en: '1000 runs/mo · 3D Share Links' },
    { id: 'pack_20', name_zh: '按次加油包 (20次)', name_en: '20-Run Top-up Pack', price_cny: 39, price_usd: 6, quota_pack: 20, watermark: false, desc_zh: '永不过期 · 即买即用', desc_en: 'Never expires · Instant credit' }
  ];

  let state = {
    token: readStorage(TOKEN_KEY) || '',
    user: readJsonStorage(USER_KEY),
    plans: FALLBACK_PLANS,
    creditPacks: [],
    quota: null,
    currency: 'CNY',
    provider: 'wechat',
    pendingOrder: null,
    watermarkVisible: true
  };
  if (state.token) root.__AICIVS_JWT__ = state.token;

  const t = (key) => (root.I18N && typeof root.I18N.t === 'function' ? root.I18N.t(key) : key);
  const isEn = () => root.I18N && root.I18N.getLocale() === 'en-US';

  function readStorage(k) {
    try { return root.localStorage ? root.localStorage.getItem(k) : ''; } catch (_) { return ''; }
  }
  function writeStorage(k, v) {
    try {
      if (!root.localStorage) return;
      if (v === null || v === undefined || v === '') root.localStorage.removeItem(k);
      else root.localStorage.setItem(k, String(v));
    } catch (_) { /* ignore */ }
  }
  function readJsonStorage(k) {
    try { const raw = readStorage(k); return raw ? JSON.parse(raw) : null; } catch (_) { return null; }
  }

  function apiUrl(path) {
    let base = '';
    try { if (root.BLK007D && typeof root.BLK007D.configuredBase === 'function') base = root.BLK007D.configuredBase(); } catch (_) { base = ''; }
    // 后端基址可能是 ''、'/api'、'/api/v1' 或完整 URL；避免把 /api/v1 再拼一次。
    if (base.endsWith('/api/v1') && path.startsWith('/api/v1')) return `${base}${path.slice('/api/v1'.length)}`;
    if (base.endsWith('/api') && path.startsWith('/api')) return `${base}${path.slice('/api'.length)}`;
    return `${base}${path}`;
  }

  async function apiFetch(path, options) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, (options && options.headers) || {});
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    const res = await root.fetch(apiUrl(path), Object.assign({}, options || {}, { headers }));
    let data = null;
    try { data = await res.json(); } catch (_) { /* ignore */ }
    if (!res.ok) {
      const msg = (data && (data.detail || data.error || data.message)) || `HTTP ${res.status}`;
      const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function setToken(token, user) {
    const previous = state.token;
    state.token = token || '';
    root.__AICIVS_JWT__ = state.token;
    writeStorage(TOKEN_KEY, state.token);
    if (user !== undefined) {
      state.user = user;
      writeStorage(USER_KEY, user ? JSON.stringify(user) : '');
    }
    if (!state.token) state.quota = null;
    updateEntitlements(user);
    refreshUi();
    // 账号状态变化广播：货单库等依赖登录态的模块据此自动刷新
    if (previous !== state.token && root.dispatchEvent && typeof root.CustomEvent === 'function') {
      root.dispatchEvent(new root.CustomEvent('aicivs:auth-change', {
        detail: { loggedIn: Boolean(state.token) },
      }));
    }
  }

  function logout() {
    if (root.UserCenter && typeof root.UserCenter.close === 'function') root.UserCenter.close();
    setToken('', null);
    state.watermarkVisible = true;
    closeModal();
    refreshUi();
  }

  function updateEntitlements(payload) {
    if (!payload) { state.watermarkVisible = true; return; }
    const ent = payload.quota || payload.entitlements || payload;
    if (typeof ent.watermark === 'boolean') state.watermarkVisible = ent.watermark;
    else if (ent.plan_id) state.watermarkVisible = ent.plan_id === 'free';
  }

  function syncRegionCurrency(user) {
    const region = String((user || {}).region || '').toUpperCase();
    if (region === 'CN') { state.currency = 'CNY'; state.provider = 'wechat'; }
    else if (region) { state.currency = 'USD'; state.provider = 'stripe'; }
  }

  function applyAccount(payload) {
    if (!payload) return;
    const user = payload.user || null;
    const quota = payload.quota || null;
    if (user) {
      state.user = user;
      writeStorage(USER_KEY, JSON.stringify(user));
      syncRegionCurrency(user);
    }
    if (quota) state.quota = quota;
    updateEntitlements(payload);
    refreshUi();
  }

  async function refreshMe() {
    if (!state.token) return null;
    try {
      const payload = await apiFetch('/api/v1/auth/me', { method: 'GET' });
      const user = (payload && payload.user) || payload;
      const quota = (payload && payload.quota) || state.quota || null;
      state.user = user;
      state.quota = quota;
      writeStorage(USER_KEY, JSON.stringify(user));
      syncRegionCurrency(user);
      updateEntitlements(payload);
      refreshUi();
      return user;
    } catch (err) {
      if (err && err.status === 401) setToken('', null);
      return null;
    }
  }

  function ensureStyles() {
    const doc = root.document;
    if (!doc || doc.getElementById('aicivs-saas-style')) return;
    const style = doc.createElement('style');
    style.id = 'aicivs-saas-style';
    style.textContent = `.aicivs-watermark{position:fixed;right:var(--ui-space-6);bottom:5.25rem;z-index:var(--z-dock);pointer-events:none;padding:var(--ui-space-1) var(--ui-space-3);border-radius:var(--ui-radius-pill);background:var(--ui-hud-bg);backdrop-filter:var(--ui-blur-hud);-webkit-backdrop-filter:var(--ui-blur-hud);box-shadow:var(--ui-shadow-hud);color:var(--ui-hud-text);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);border:1px solid var(--ui-hud-border);user-select:none}`
      + `.saas-modal-body{display:flex;flex-direction:column;gap:var(--ui-space-3)}`
      + `.saas-form{display:flex;flex-direction:column;gap:var(--ui-space-3)}`
      + `.saas-grid-2{display:grid;grid-template-columns:1fr 1fr;gap:var(--ui-space-3)}`
      + `.saas-user-bar{display:flex;justify-content:space-between;align-items:center;gap:var(--ui-space-2);flex-wrap:wrap}`
      + `.saas-user-actions{display:flex;gap:var(--ui-space-2);flex-wrap:wrap}`
      + `.saas-inline-field{display:flex;flex-direction:row;align-items:center;gap:var(--ui-space-2)}`
      + `.saas-inline-field .ui-label{margin:0;white-space:nowrap}`
      + `.saas-inline-field .ui-select{flex:1}`
      + `.saas-plan-grid{display:grid;grid-template-columns:1fr 1fr;gap:var(--ui-space-3)}`
      + `.saas-plan-card{border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-card);padding:var(--ui-space-3);display:flex;flex-direction:column;justify-content:space-between;gap:var(--ui-space-2);background:var(--ui-bg-subtle)}`
      + `.saas-plan-name{font-size:var(--ui-text-sm);font-weight:var(--ui-weight-bold);color:var(--ui-text-primary)}`
      + `.saas-plan-price{font-size:var(--ui-text-xl);font-weight:var(--ui-weight-bold);color:var(--ui-accent);margin:var(--ui-space-1) 0}`
      + `.saas-plan-desc{font-size:var(--ui-text-xs);color:var(--ui-text-muted)}`
      + `.saas-alert{padding:var(--ui-space-2) var(--ui-space-3);border-radius:var(--ui-radius-md);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold)}`
      + `.saas-alert.warn{background:var(--ui-warning-bg);border:1px solid var(--ui-warning-border);color:var(--ui-warning-text)}`
      + `.saas-alert.ok{background:var(--ui-success-bg);border:1px solid var(--ui-success-border);color:var(--ui-success-text)}`
      + `.saas-alert.err{background:var(--ui-danger-bg);border:1px solid var(--ui-danger-border);color:var(--ui-danger-text)}`
      + `.saas-sandbox-msg{margin-bottom:var(--ui-space-2)}`
      + `.saas-btn-block{width:100%}`
      + `.saas-btn-success{background:var(--ui-success-solid);border-color:var(--ui-success-solid);color:var(--ui-text-inverse)}`
      + `.saas-btn-success:hover:not(:disabled){background:var(--ui-success-hover);border-color:var(--ui-success-hover);color:var(--ui-text-inverse)}`
      + `.saas-plan-section-title{font-size:var(--ui-text-xs);font-weight:var(--ui-weight-bold);color:var(--ui-text-muted);margin:var(--ui-space-2) 0 0}`;
    doc.head.appendChild(style);
  }

  function renderWatermark() {
    const doc = root.document;
    if (!doc || !doc.body) return;
    ensureStyles();
    let el = doc.getElementById('aicivs-trial-watermark');
    if (!el) {
      el = doc.createElement('div');
      el.id = 'aicivs-trial-watermark';
      el.className = 'aicivs-watermark';
      el.setAttribute('aria-hidden', 'true');   // 装饰性水印：不参与对比度与可读性要求
      doc.body.appendChild(el);
    }
    el.textContent = t('saas.watermark');
    el.style.display = state.watermarkVisible ? 'block' : 'none';
  }

  function refreshUi() {
    const doc = root.document;
    if (!doc) return;
    const accBtn = doc.getElementById('btn-saas-account');
    if (accBtn) {
      const labelEl = accBtn.querySelector('[data-i18n="header.account"]')
        || accBtn.querySelector('span:not([data-ui-icon])')
        || accBtn;
      const signedIn = !!(state.token && state.user);
      const quota = state.quota || {};
      const user = state.user || {};
      const remaining = quota.total_remaining != null
        ? quota.total_remaining
        : (user.remaining_quota != null ? user.remaining_quota : (user.quota_remaining ?? '∞'));
      const planLabel = String(user.plan_id || quota.plan_id || 'free').toUpperCase();
      const summaryText = signedIn
        ? `${planLabel} · ${remaining} ${t('nav.accountQuota')}`
        : t('nav.accountGuest');
      labelEl.textContent = summaryText;
      accBtn.title = signedIn ? `${t('uc.openTitle')} · ${summaryText}` : t('header.accountTitle');
      accBtn.setAttribute('aria-label', accBtn.title);
      accBtn.classList.toggle('is-signed-in', signedIn);
    }
    renderWatermark();
  }

  function closeModal() {
    const old = root.document && root.document.getElementById('aicivs-saas-modal');
    if (old) old.remove();
  }

  function mountModal(innerHtml) {
    const doc = root.document;
    if (!doc) return null;
    ensureStyles();
    closeModal();
    const wrap = doc.createElement('div');
    wrap.id = 'aicivs-saas-modal';
    wrap.className = 'ui-modal-backdrop open';
    wrap.innerHTML = `<div class="ui-modal ui-modal--md" role="dialog" aria-modal="true">${innerHtml}</div>`;
    wrap.addEventListener('click', (e) => { if (e.target === wrap) closeModal(); });
    doc.body.appendChild(wrap);
    return wrap;
  }

  function openAuthModal(defaultTab) {
    let tab = defaultTab === 'register' ? 'register' : 'login';
    const render = (errorMsg) => {
      const isReg = tab === 'register';
      const shieldIcon = root.UIIcons ? root.UIIcons.getSvg('shield') : '';
      const isEn = root.I18N && root.I18N.getLocale && root.I18N.getLocale() === 'en-US';
      const adminEntry = state.user && state.user.role === 'admin'
        ? `<a class="ui-btn ui-btn--secondary ui-btn--sm" href="/admin.html" target="_blank" rel="noopener">${shieldIcon}<span>${isEn ? 'Admin Console' : '运营后台'}</span></a>`
        : '';
      const userBar = state.token && state.user ? `<div class="saas-alert ok saas-user-bar"><span>${state.user.email || ''} · ${t('saas.currentPlan')}: <b>${(state.user.plan_id || 'free').toUpperCase()}</b>${state.user.role === 'admin' ? ` · <b>${isEn ? 'Admin' : '管理员'}</b>` : ''}</span><div class="saas-user-actions">${adminEntry}<button type="button" class="ui-btn ui-btn--secondary ui-btn--sm" id="saas-go-billing">${t('saas.goUpgrade')}</button><button type="button" class="ui-btn ui-btn--secondary ui-btn--sm" id="saas-do-logout">${t('saas.logout')}</button></div></div>` : '';
      const regFields = isReg ? `<div class="saas-grid-2"><div class="ui-field"><label class="ui-label">${t('saas.region')}</label><select class="ui-select" id="saas-region"><option value="cn">${t('saas.regionCn')}</option><option value="global">${t('saas.regionGlobal')}</option></select></div><div class="ui-field"><label class="ui-label">${t('saas.defaultLang')}</label><select class="ui-select" id="saas-locale"><option value="zh-CN">简体中文</option><option value="en-US">English</option></select></div></div>` : '';
      const modal = mountModal(`
        <div class="ui-modal-head"><h3 class="ui-modal-title">${isReg ? t('saas.authTitleReg') : t('saas.authTitleLogin')}</h3><button type="button" class="ui-btn ui-btn--ghost ui-btn--sm ui-btn--icon" id="saas-modal-close" aria-label="${t('saas.close')}" title="${t('saas.close')}">✕</button></div>
        <div class="ui-modal-body saas-modal-body">
          ${userBar}
          <div class="ui-tabs"><button type="button" class="ui-tab ${!isReg ? 'is-active' : ''}" id="saas-tab-login">${t('saas.tabLogin')}</button><button type="button" class="ui-tab ${isReg ? 'is-active' : ''}" id="saas-tab-reg">${t('saas.tabReg')}</button></div>
          ${errorMsg ? `<div class="saas-alert err">${errorMsg}</div>` : ''}
          <form class="saas-form" id="saas-auth-form">
            <div class="ui-field"><label class="ui-label">${t('saas.email')}</label><input class="ui-input" type="email" id="saas-email" required placeholder="name@company.com"></div>
            <div class="ui-field"><label class="ui-label">${t('saas.password')}</label><input class="ui-input" type="password" id="saas-pwd" required minlength="6" placeholder="••••••"></div>
            ${regFields}
            <button type="submit" class="ui-btn ui-btn--primary ui-btn--lg saas-btn-block">${isReg ? t('saas.submitReg') : t('saas.submitLogin')}</button>
          </form>
        </div>`);
      modal.querySelector('#saas-modal-close').onclick = closeModal;
      modal.querySelector('#saas-tab-login').onclick = () => { tab = 'login'; render(); };
      modal.querySelector('#saas-tab-reg').onclick = () => { tab = 'register'; render(); };
      const goBill = modal.querySelector('#saas-go-billing');
      if (goBill) goBill.onclick = () => openBillingModal();
      const doOut = modal.querySelector('#saas-do-logout');
      if (doOut) doOut.onclick = logout;
      if (isReg) {
        const regSel = modal.querySelector('#saas-region'), locSel = modal.querySelector('#saas-locale');
        regSel.onchange = () => { locSel.value = regSel.value === 'global' ? 'en-US' : 'zh-CN'; };
      }
      modal.querySelector('#saas-auth-form').onsubmit = async (e) => {
        e.preventDefault();
        const email = modal.querySelector('#saas-email').value.trim();
        const password = modal.querySelector('#saas-pwd').value;
        try {
          if (isReg) {
            const region = modal.querySelector('#saas-region').value;
            const locale = modal.querySelector('#saas-locale').value;
            const unit_system = region === 'global' ? 'imperial' : 'metric';
            const res = await apiFetch('/api/v1/auth/register', { method: 'POST', body: JSON.stringify({ email, password, region, locale, unit_system }) });
            setToken(res.access_token || res.token, res.user || res);
            if (root.I18N) { root.I18N.setLocale(locale); root.I18N.setUnitSystem(unit_system); }
            state.currency = region === 'global' ? 'USD' : 'CNY';
            state.provider = region === 'global' ? 'stripe' : 'wechat';
          } else {
            const res = await apiFetch('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) });
            setToken(res.access_token || res.token, res.user || res);
          }
          await refreshMe();
          closeModal();
        } catch (err) { render(err.message || 'Authentication failed'); }
      };
    };
    render();
  }

  async function openBillingModal(warnMsg) {
    try {
      const data = await apiFetch('/api/v1/billing/plans', { method: 'GET' });
      if (data && Array.isArray(data.plans) && data.plans.length) state.plans = data.plans;
      if (data && Array.isArray(data.credit_packs)) state.creditPacks = data.credit_packs;
    } catch (_) { /* use fallback plans */ }

    const render = (notice, isOk) => {
      const isUsd = state.currency === 'USD';
      const providers = isUsd ? [['stripe', 'Stripe'], ['paddle', 'Paddle']] : [['wechat', '微信支付 WeChat'], ['alipay', '支付宝 Alipay']];
      if (!providers.some(([id]) => id === state.provider)) state.provider = providers[0][0];

      const locale = isEn() ? 'en-US' : 'zh-CN';
      const itemName = (item) => {
        if (item.name && typeof item.name === 'object') return item.name[locale] || item.name['zh-CN'] || item.id;
        return isEn() ? (item.name_en || item.name || item.id) : (item.name_zh || item.name || item.id);
      };
      const itemPrice = (item) => {
        const value = Number((item.prices ? item.prices[isUsd ? 'USD' : 'CNY'] : (isUsd ? item.price_usd : item.price_cny)) || 0);
        return isUsd ? `$${value.toLocaleString('en-US')}` : `¥${value.toLocaleString('zh-CN')}`;
      };
      const cards = state.plans.filter(p => p.id !== 'free').map(p => {
        const desc = p.monthly_quota != null
          ? `${p.monthly_quota} ${isEn() ? 'runs/mo' : '次/月'}`
          : (isEn() ? (p.desc_en || '') : (p.desc_zh || ''));
        return `<div class="saas-plan-card"><div><div class="saas-plan-name">${itemName(p)}</div><div class="saas-plan-price">${itemPrice(p)}</div><div class="saas-plan-desc">${desc}</div></div><button type="button" class="ui-btn ui-btn--primary ui-btn--sm saas-btn-block" data-buy-item="${p.id}" data-buy-type="plan">${t('saas.buyNow')}</button></div>`;
      }).join('');
      const packCards = state.creditPacks.map(p => `<div class="saas-plan-card"><div><div class="saas-plan-name">${itemName(p)}</div><div class="saas-plan-price">${itemPrice(p)}</div><div class="saas-plan-desc">${Number(p.credits || p.quota_pack || 0)} ${isEn() ? 'runs' : '次'}</div></div><button type="button" class="ui-btn ui-btn--secondary ui-btn--sm saas-btn-block" data-buy-item="${p.id}" data-buy-type="credit_pack">${t('saas.buyNow')}</button></div>`).join('');

      const sandboxBox = state.pendingOrder ? `<div class="saas-alert ok"><div class="saas-sandbox-msg">${t('saas.sandboxReady')}: <code>${state.pendingOrder.order_id}</code> (${state.pendingOrder.provider})</div><button type="button" class="ui-btn ui-btn--primary ui-btn--md saas-btn-block saas-btn-success" id="saas-sandbox-pay">${t('saas.sandboxBtn')}</button></div>` : '';

      const modal = mountModal(`
        <div class="ui-modal-head"><h3 class="ui-modal-title">${t('saas.billingTitle')}</h3><button type="button" class="ui-btn ui-btn--ghost ui-btn--sm ui-btn--icon" id="saas-modal-close">✕</button></div>
        <div class="ui-modal-body saas-modal-body">
          ${warnMsg ? `<div class="saas-alert warn">${warnMsg}</div>` : ''}
          ${notice ? `<div class="saas-alert ${isOk ? 'ok' : 'err'}">${notice}</div>` : ''}
          <div class="ui-tabs"><button type="button" class="ui-tab ${!isUsd ? 'is-active' : ''}" id="saas-cur-cny">${t('saas.currencyCn')}</button><button type="button" class="ui-tab ${isUsd ? 'is-active' : ''}" id="saas-cur-usd">${t('saas.currencyUsd')}</button></div>
          <div class="ui-field saas-inline-field"><label class="ui-label">${t('saas.payMethod')}:</label><select class="ui-select" id="saas-provider-sel">${providers.map(([id, label]) => `<option value="${id}" ${state.provider === id ? 'selected' : ''}>${label}</option>`).join('')}</select></div>
          <div class="saas-plan-grid">${cards}</div>
          ${packCards ? `<div class="saas-plan-section-title">${t('saas.creditPacksTitle')}</div><div class="saas-plan-grid">${packCards}</div>` : ''}
          ${sandboxBox}
        </div>`);
      modal.querySelector('#saas-modal-close').onclick = closeModal;
      modal.querySelector('#saas-cur-cny').onclick = () => { state.currency = 'CNY'; state.provider = 'wechat'; render(); };
      modal.querySelector('#saas-cur-usd').onclick = () => { state.currency = 'USD'; state.provider = 'stripe'; render(); };
      modal.querySelector('#saas-provider-sel').onchange = (e) => { state.provider = e.target.value; };
      modal.querySelectorAll('[data-buy-item]').forEach(btn => {
        btn.onclick = async () => {
          const itemId = btn.getAttribute('data-buy-item');
          const itemType = btn.getAttribute('data-buy-type') || 'plan';
          try {
            const ord = await apiFetch('/api/v1/billing/checkout', { method: 'POST', body: JSON.stringify({ item_type: itemType, item_id: itemId, currency: state.currency, provider: state.provider }) });
            state.pendingOrder = { order_id: ord.order_id, provider: state.provider, item_id: itemId, item_type: itemType };
            render();
            if (root.UserCenter && typeof root.UserCenter.refresh === 'function') root.UserCenter.refresh();
          } catch (err) { render(err.message || 'Checkout failed', false); }
        };
      });
      const sbBtn = modal.querySelector('#saas-sandbox-pay');
      if (sbBtn) {
        sbBtn.onclick = async () => {
          try {
            const p = state.pendingOrder;
            await apiFetch(`/api/v1/billing/webhook/${encodeURIComponent(p.provider)}`, {
              method: 'POST', body: JSON.stringify({ order_id: p.order_id, event_id: `evt_sb_${Date.now()}`, status: 'paid' })
            });
            state.pendingOrder = null;
            await refreshMe();
            if (root.UserCenter && typeof root.UserCenter.refresh === 'function') root.UserCenter.refresh();
            render(t('saas.paySuccess'), true);
          } catch (err) { render(err.message || 'Webhook simulation failed', false); }
        };
      }
    };
    render();
  }

  function handleQuotaExceeded(status, details) {
    const msg = (details && (details.message || details.error || details.detail)) || t('saas.quotaExceededDesc');
    openBillingModal(`[HTTP ${status}] ${msg}`);
  }

  function openUserCenter(tab) {
    if (!state.token) { openAuthModal('login'); return false; }
    if (root.UserCenter && typeof root.UserCenter.open === 'function') return root.UserCenter.open(tab);
    openAuthModal('login');
    return false;
  }

  if (root.document) {
    const boot = () => { refreshUi(); if (state.token) refreshMe(); };
    if (root.document.readyState === 'loading') root.document.addEventListener('DOMContentLoaded', boot);
    else setTimeout(boot, 0);
  }

  return {
    getToken: () => state.token, setToken, logout, refreshMe, refreshUi,
    getUser: () => state.user, getQuota: () => state.quota,
    request: apiFetch, applyAccount,
    updateEntitlements, openAuthModal, openBillingModal, openUserCenter,
    openSmartModal: () => (state.token ? openUserCenter() : openAuthModal('login')),
    handleQuotaExceeded
  };
});
