/**
 * userCenter.js — 前台用户中心弹窗（账户概览 / 套餐配额 / 订单 / 用量 / 设置）
 *
 * 用途：
 * - 在单页应用内以模态对话框展示登录用户的账户信息、配额与订单用量；
 * - 支持偏好保存、自助改密、退出登录，并复用 SaasClient 的会话与鉴权；
 * - 打开时请求 GET /api/v1/account/overview，改密走 POST /api/v1/account/password。
 *
 * 导出：UMD 挂载 window.UserCenter（同时支持 CommonJS module.exports）。
 * 被谁调用：frontend/src/saasClient.js、index.html 顶栏账号按钮与前端测试。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UserCenter = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const F = root.UserCenterFormat
    || (typeof require === 'function' ? require('./userCenterFormat.js') : {});
  const P = root.UserCenterPanels
    || (typeof require === 'function' ? require('./userCenterPanels.js') : {});
  const S = root.UserCenterShell
    || (typeof require === 'function' ? require('./userCenterShell.js') : {});
  const { t, esc, icon, accountInitial, planName } = F;
  const TABS = S.TABS;

  const state = {
    open: false,
    tab: 'overview',
    data: null,
    loading: false,
    error: null,
    flash: null,
    el: null,
    lastFocus: null,
    shellLocale: null,
  };
  function doc() { return root.document || null; }
  function client() { return root.SaasClient || root.SaaSClient || null; }
  function request(path, options) {
    const api = client();
    if (!api || typeof api.request !== 'function') {
      return Promise.reject(new Error('SaasClient.request is unavailable'));
    }
    return api.request(path, options);
  }
  function normalizeData(payload) {
    const data = (payload && payload.data) || payload || {};
    const api = client();
    return {
      user: data.user || (api && api.getUser ? api.getUser() : null) || {},
      quota: data.quota || (api && api.getQuota ? api.getQuota() : null) || {},
      plan: data.plan || {},
      plans: Array.isArray(data.plans) ? data.plans : [],
      credit_packs: Array.isArray(data.credit_packs) ? data.credit_packs : [],
      orders: Array.isArray(data.orders) ? data.orders : [],
      usage: Array.isArray(data.usage) ? data.usage : [],
      stats: data.stats || {},
      partial: Boolean(data.partial),
    };
  }
  function flashHtml() {
    if (!state.flash) return '';
    return '<div class="uc-alert uc-alert--' + esc(state.flash.tone) + '" role="status">'
      + icon(state.flash.tone === 'success' ? 'check' : 'alert')
      + '<span>' + esc(state.flash.text) + '</span></div>';
  }
  function bindShell() {
    if (!state.el) return;
    const closeBtn = state.el.querySelector('#uc-close');
    if (closeBtn) closeBtn.addEventListener('click', close);
    const refreshBtn = state.el.querySelector('#uc-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', () => load());
  }
  function mountShell() {
    const document = doc();
    if (!document || !document.body) return null;
    const wrap = document.createElement('div');
    wrap.id = 'aicivs-user-center';
    wrap.className = 'ui-modal-backdrop open uc-backdrop';
    wrap.setAttribute('role', 'presentation');
    wrap.innerHTML = S.render(state.tab);
    document.body.appendChild(wrap);
    state.el = wrap;
    state.shellLocale = S.currentLocale();
    wrap.addEventListener('click', onShellClick);
    bindShell();
    return wrap;
  }
  function onShellClick(event) {
    if (event.target === state.el) { close(); return; }
    const target = event.target && event.target.closest ? event.target : null;
    if (!target) return;
    const actionEl = target.closest('[data-uc-action]');
    if (actionEl) {
      event.preventDefault();
      handleAction(actionEl.getAttribute('data-uc-action'));
      return;
    }
    const tabEl = target.closest('[data-uc-tab]');
    if (tabEl) switchTab(tabEl.getAttribute('data-uc-tab'));
  }

  function handleAction(action) {
    if (action === 'billing') {
      const api = client();
      if (api && typeof api.openBillingModal === 'function') api.openBillingModal();
      return;
    }
    if (action === 'refresh' || action === 'retry') { load(); return; }
    if (action === 'logout') {
      const api = client();
      if (api && typeof api.logout === 'function') api.logout();
      close();
    }
  }

  function switchTab(tab) {
    if (TABS.indexOf(tab) < 0 || tab === state.tab) return;
    state.tab = tab;
    state.flash = null;
    render();
  }

  function updateChrome() {
    if (!state.el) return;
    const user = (state.data && state.data.user) || {};
    const plan = (state.data && state.data.plan) || {};
    const avatar = state.el.querySelector('#uc-avatar');
    const email = state.el.querySelector('#uc-email');
    const chip = state.el.querySelector('#uc-plan-chip');
    if (avatar) avatar.textContent = accountInitial(user);
    if (email) email.textContent = user.email || '-';
    if (chip) chip.textContent = planName(plan);
    const admin = state.el.querySelector('#uc-admin');
    if (admin) admin.hidden = user.role !== 'admin';
    state.el.querySelectorAll('.uc-nav [data-uc-tab]').forEach((btn) => {
      const active = btn.getAttribute('data-uc-tab') === state.tab;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    const refreshBtn = state.el.querySelector('#uc-refresh');
    if (refreshBtn) {
      refreshBtn.disabled = state.loading;
      refreshBtn.classList.toggle('is-busy', state.loading);
    }
  }

  function bindContent() {
    const content = state.el && state.el.querySelector('#uc-content');
    if (!content) return;
    const progress = content.querySelector('[data-uc-quota-progress]');
    const fill = content.querySelector('[data-uc-quota-fill]');
    if (progress && fill && state.data) {
      const percent = P.quotaPercent(state.data.quota);
      fill.style.width = percent + '%';
      progress.setAttribute('role', 'progressbar');
      progress.setAttribute('aria-valuemin', '0');
      progress.setAttribute('aria-valuemax', '100');
      progress.setAttribute('aria-valuenow', String(percent));
    }
    const prefsForm = content.querySelector('#uc-prefs-form');
    if (prefsForm) prefsForm.addEventListener('submit', savePreferences);
    const passwordForm = content.querySelector('#uc-password-form');
    if (passwordForm) passwordForm.addEventListener('submit', changePassword);
  }

  function render() {
    if (!state.el) return;
    const locale = S.currentLocale();
    if (state.shellLocale !== locale) {
      state.shellLocale = locale;
      state.el.innerHTML = S.render(state.tab);
      bindShell();
      const navTarget = state.el.querySelector('.uc-nav-item.is-active');
      if (navTarget) navTarget.focus();
    }
    updateChrome();
    const content = state.el.querySelector('#uc-content');
    if (!content) return;
    if (state.loading && !state.data) content.innerHTML = P.renderLoading();
    else if (state.error && !state.data) content.innerHTML = P.renderError(state.error.message);
    else content.innerHTML = flashHtml() + P.renderTab(state.tab, state.data);
    bindContent();
  }

  function setFormStatus(el, text, tone) {
    if (!el) return;
    el.textContent = text || '';
    el.className = 'uc-form-status' + (tone ? ' is-' + tone : '');
  }

  function setBusy(button, busy) {
    if (!button) return;
    button.disabled = Boolean(busy);
    button.setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  async function savePreferences(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const status = doc().getElementById('uc-prefs-status');
    const button = form.querySelector('button[type="submit"]');
    const region = form.querySelector('#uc-region').value;
    const locale = form.querySelector('#uc-locale').value;
    const unit = form.querySelector('#uc-unit').value;
    setBusy(button, true);
    setFormStatus(status, '');
    try {
      const res = await request('/api/v1/auth/me', {
        method: 'PATCH',
        body: JSON.stringify({ region: region === 'global' ? 'GLOBAL' : 'CN', locale, unit_system: unit }),
      });
      if (state.data) {
        state.data.user = (res && res.user) || state.data.user;
        state.data.quota = (res && res.quota) || state.data.quota;
      }
      const api = client();
      if (api && typeof api.applyAccount === 'function') api.applyAccount(res);
      if (root.I18N) {
        if (typeof root.I18N.setLocale === 'function') root.I18N.setLocale(locale);
        if (typeof root.I18N.setUnitSystem === 'function') root.I18N.setUnitSystem(unit);
      }
      state.flash = { tone: 'success', text: t('uc.saved') };
      render();
    } catch (err) {
      setFormStatus(status, (err && err.message) || t('uc.saveFail'), 'error');
    } finally {
      setBusy(button, false);
    }
  }

  async function changePassword(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const status = doc().getElementById('uc-password-status');
    const button = form.querySelector('button[type="submit"]');
    const oldPassword = form.querySelector('#uc-old-password').value;
    const newPassword = form.querySelector('#uc-new-password').value;
    const confirmPassword = form.querySelector('#uc-confirm-password').value;
    if (newPassword.length < 8) {
      setFormStatus(status, t('uc.passwordTooShort'), 'error');
      return;
    }
    if (newPassword !== confirmPassword) {
      setFormStatus(status, t('uc.passwordMismatch'), 'error');
      return;
    }
    setBusy(button, true);
    setFormStatus(status, '');
    try {
      const res = await request('/api/v1/account/password', {
        method: 'POST',
        body: JSON.stringify({
          old_password: oldPassword, new_password: newPassword, confirm_password: confirmPassword,
        }),
      });
      form.reset();
      setFormStatus(status, (res && res.message) || t('uc.passwordChanged'), 'success');
    } catch (err) {
      setFormStatus(status, (err && err.message) || t('uc.passwordFail'), 'error');
    } finally {
      setBusy(button, false);
    }
  }

  async function load() {
    if (!state.open || state.loading) return;
    state.loading = true;
    state.error = null;
    render();
    try {
      const res = await request('/api/v1/account/overview');
      state.data = normalizeData(res);
      const api = client();
      if (api && typeof api.applyAccount === 'function') api.applyAccount(res);
    } catch (err) {
      if (err && err.status === 401) {
        close();
        const api = client();
        if (api && typeof api.openAuthModal === 'function') api.openAuthModal('login');
        return;
      }
      state.error = err || new Error(t('uc.loadFail'));
    } finally {
      state.loading = false;
      if (state.open) render();
    }
  }

  function onKeydown(event) {
    if (!state.open) return;
    if (event.key === 'Escape') { event.preventDefault(); close(); return; }
    if (event.key === 'Tab') S.trapFocus(event, state.el, doc().activeElement);
  }

  function open(tab) {
    const api = client();
    if (!api || typeof api.getToken !== 'function' || !api.getToken()) {
      if (api && typeof api.openAuthModal === 'function') api.openAuthModal('login');
      return false;
    }
    if (state.open) {
      if (tab && TABS.indexOf(tab) >= 0) switchTab(tab);
      load();
      return true;
    }
    state.open = true;
    state.tab = TABS.indexOf(tab) >= 0 ? tab : 'overview';
    state.data = null;
    state.error = null;
    state.flash = null;
    state.loading = false;
    state.lastFocus = doc() ? doc().activeElement : null;
    if (!mountShell()) { state.open = false; return false; }
    doc().addEventListener('keydown', onKeydown);
    render();
    load();
    const focusTarget = state.el && (state.el.querySelector('.uc-nav-item.is-active') || state.el.querySelector('#uc-close'));
    if (focusTarget && typeof focusTarget.focus === 'function') focusTarget.focus();
    return true;
  }

  function close() {
    if (!state.open) return;
    state.open = false;
    if (state.el && state.el.parentNode) state.el.parentNode.removeChild(state.el);
    state.el = null;
    state.data = null;
    state.error = null;
    state.flash = null;
    if (doc()) doc().removeEventListener('keydown', onKeydown);
    if (state.lastFocus && typeof state.lastFocus.focus === 'function') {
      try { state.lastFocus.focus(); } catch (_) { /* ignore */ }
    }
    state.lastFocus = null;
  }

  if (root.addEventListener) {
    root.addEventListener('aicivs:auth-change', (event) => {
      if (!(event && event.detail && event.detail.loggedIn)) close();
    });
    root.addEventListener('aicivs:localechange', () => {
      if (state.open) render();
    });
  }

  return { open, close, refresh: load, isOpen: () => state.open, switchTab, TABS };
});
