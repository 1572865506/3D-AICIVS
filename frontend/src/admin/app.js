(function (root) {
  'use strict';

  const api = root.AdminApi;
  const V = root.AdminViews;
  const $ = (selector) => document.querySelector(selector);

  const TITLES = {
    overview: '运营概览', users: '用户管理', orders: '订单管理', usage: '用量统计',
    audit: '审计日志', feedback: '反馈数据',
  };

  const state = {
    view: 'overview',
    admin: null,
    modalUserId: null,
    users: { page: 1, q: '', plan: '', status: '' },
    orders: { page: 1, q: '', status: '' },
    usage: { page: 1, month: '', q: '' },
    audit: { page: 1 },
  };

  function toast(message, isError) {
    const host = $('#toast');
    if (!host) return;
    const item = document.createElement('div');
    item.className = 'toast-item' + (isError ? ' err' : '');
    item.textContent = message;
    host.appendChild(item);
    setTimeout(() => item.remove(), 3200);
  }

  function showLogin(message) {
    $('#admin-app').hidden = true;
    $('#admin-login').hidden = false;
    const err = $('#login-error');
    if (err) err.textContent = message || '';
  }

  function showApp() {
    $('#admin-login').hidden = true;
    $('#admin-app').hidden = false;
    const who = $('#who');
    if (who && state.admin) {
      who.innerHTML = `<strong>${V.esc(state.admin.email)}</strong>管理员`;
    }
  }

  function setLoading() {
    $('#view-root').innerHTML = '<div class="empty">加载中…</div>';
  }

  function handleError(err) {
    if (err && err.status === 401) {
      api.logout();
      showLogin('登录已过期，请重新登录');
      return;
    }
    toast((err && err.message) || '请求失败', true);
  }

  async function load() {
    setLoading();
    $('#page-title').textContent = TITLES[state.view] || '';
    document.querySelectorAll('[data-nav]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.nav === state.view);
    });
    try {
      if (state.view === 'overview') {
        $('#view-root').innerHTML = V.overview(await api.overview());
      } else if (state.view === 'users') {
        const data = await api.users({ ...state.users, pageSize: 20 });
        $('#view-root').innerHTML = V.users(data, state.users);
      } else if (state.view === 'orders') {
        const data = await api.orders({ ...state.orders, pageSize: 20 });
        $('#view-root').innerHTML = V.orders(data, state.orders);
      } else if (state.view === 'usage') {
        const data = await api.usage({ ...state.usage, pageSize: 20 });
        $('#view-root').innerHTML = V.usage(data, state.usage.month, state.usage);
      } else if (state.view === 'audit') {
        $('#view-root').innerHTML = V.audit(await api.audit({ ...state.audit, pageSize: 20 }));
      } else if (state.view === 'feedback') {
        const [summary, adoptions, edits, sessions] = await Promise.all([
          api.feedbackSummary(), api.feedbackAdoptions(), api.feedbackEdits(), api.feedbackSessions(),
        ]);
        $('#view-root').innerHTML = V.feedback({ summary, adoptions, edits, sessions });
      }
    } catch (err) {
      handleError(err);
      $('#view-root').innerHTML = '<div class="empty">加载失败</div>';
    }
  }

  function navigate(view) {
    if (!TITLES[view]) return;
    state.view = view;
    load();
  }

  function closeModal() {
    state.modalUserId = null;
    $('#modal-root').innerHTML = '';
  }

  async function openUser(userId) {
    try {
      const detail = await api.user(userId);
      state.modalUserId = userId;
      $('#modal-root').innerHTML = V.userModal(detail, userId);
    } catch (err) {
      handleError(err);
    }
  }

  async function refreshAfterUserAction(userId, message) {
    toast(message);
    await load();
    if (state.modalUserId === userId) await openUser(userId);
  }

  async function onAction(button) {
    const action = button.dataset.action;
    const id = button.dataset.id;
    if (action === 'close-modal') { closeModal(); return; }
    if (action === 'user') { openUser(id); return; }

    if (action === 'reset-filters') {
      if (state.view === 'users') state.users = { page: 1, q: '', plan: '', status: '' };
      else if (state.view === 'orders') state.orders = { page: 1, q: '', status: '' };
      else if (state.view === 'usage') state.usage = { page: 1, month: '', q: '' };
      load();
      return;
    }

    if (action === 'pay-order') {
      if (!window.confirm(`确认订单 ${id} 已支付？将立即生效会员权益。`)) return;
      try {
        await api.payOrder(id, 'admin-manual');
        toast('订单已标记为已支付');
        load();
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'revoke-key') {
      if (!window.confirm(`确认吊销 API Key ${button.dataset.prefix}…？该操作不可恢复。`)) return;
      try {
        await api.revokeKey(id, button.dataset.prefix);
        await refreshAfterUserAction(id, 'API Key 已吊销');
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'revoke-share') {
      if (!window.confirm('确认吊销该 3D 分享链接？')) return;
      try {
        await api.revokeShare(button.dataset.token);
        await refreshAfterUserAction(state.modalUserId, '分享链接已吊销');
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'save-plan') {
      const planId = $('#um-plan') && $('#um-plan').value;
      try {
        await api.patchUser(id, { plan_id: planId });
        await refreshAfterUserAction(id, '套餐已更新');
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'toggle-status') {
      const next = button.dataset.status;
      if (!window.confirm(next === 'disabled' ? '确认停用该账号？停用后无法登录与调用 API。' : '确认恢复该账号？')) return;
      try {
        await api.patchUser(id, { status: next });
        await refreshAfterUserAction(id, next === 'disabled' ? '账号已停用' : '账号已恢复');
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'adjust-credits') {
      const raw = $('#um-credits') && $('#um-credits').value;
      const delta = Number(raw);
      if (!Number.isFinite(delta) || delta === 0) { toast('请输入非零整数', true); return; }
      const reason = ($('#um-reason') && $('#um-reason').value.trim()) || '后台调整';
      try {
        await api.patchUser(id, { credits_delta: delta, reason });
        await refreshAfterUserAction(id, `加油包已调整 ${delta > 0 ? '+' : ''}${delta}`);
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'reset-password') {
      const input = $('#um-password');
      const password = input && input.value;
      if (!password || password.length < 8) { toast('新密码至少 8 位', true); return; }
      if (!window.confirm('确认重置该用户密码？重置后用户需使用新密码登录（已签发的登录凭证在过期前仍有效）。')) return;
      try {
        await api.patchUser(id, { password });
        if (input) input.value = '';
        await refreshAfterUserAction(id, '密码已重置');
      } catch (err) { handleError(err); }
    }
  }

  document.addEventListener('click', (event) => {
    const nav = event.target.closest('[data-nav]');
    if (nav) { navigate(nav.dataset.nav); return; }

    if (event.target.closest('#btn-logout')) {
      api.logout();
      showLogin('');
      return;
    }

    if (event.target.closest('#btn-refresh')) { load(); return; }

    const action = event.target.closest('[data-action]');
    if (action) {
      // 弹层背景自带 close-modal；只有直接点背景时才关闭，点弹层内部不触发
      if (action.dataset.action === 'close-modal' && event.target !== action) return;
      onAction(action);
      return;
    }

    const pageBtn = event.target.closest('[data-page]');
    if (pageBtn && !pageBtn.disabled) {
      const page = Number(pageBtn.dataset.page);
      if (page > 0 && state[state.view]) {
        state[state.view].page = page;
        load();
      }
    }
  });

  document.addEventListener('submit', (event) => {
    const form = event.target.closest('[data-form]');
    if (!form) return;
    event.preventDefault();
    const data = new FormData(form);
    if (form.dataset.form === 'users') {
      state.users = {
        page: 1,
        q: String(data.get('q') || '').trim(),
        plan: String(data.get('plan') || ''),
        status: String(data.get('status') || ''),
      };
      load();
    } else if (form.dataset.form === 'orders') {
      state.orders = {
        page: 1,
        q: String(data.get('q') || '').trim(),
        status: String(data.get('status') || ''),
      };
      load();
    } else if (form.dataset.form === 'usage') {
      state.usage = {
        page: 1,
        month: String(data.get('month') || ''),
        q: String(data.get('q') || '').trim(),
      };
      load();
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeModal();
  });

  $('#login-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const email = $('#login-email').value.trim();
    const password = $('#login-password').value;
    const button = $('#login-submit');
    const errorBox = $('#login-error');
    errorBox.textContent = '';
    button.disabled = true;
    button.textContent = '登录中…';
    try {
      state.admin = await api.login(email, password);
      showApp();
      navigate('overview');
    } catch (err) {
      errorBox.textContent = (err && err.message) || '登录失败';
    } finally {
      button.disabled = false;
      button.textContent = '登录后台';
    }
  });

  (async function boot() {
    if (!api.hasToken()) { showLogin(''); return; }
    try {
      const user = await api.me();
      if (!user || user.role !== 'admin') throw new Error('该账号不是管理员');
      state.admin = user;
      showApp();
      load();
    } catch (err) {
      api.logout();
      showLogin((err && err.message) || '请重新登录');
    }
  })();
})(typeof window !== 'undefined' ? window : globalThis);
