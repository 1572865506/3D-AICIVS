(function (root) {
  'use strict';

  const api = root.AdminApi;
  const V = root.AdminViews;
  const $ = (selector) => document.querySelector(selector);

  // 按功能域分组的页面元信息：驱动侧栏高亮、面包屑与页头
  const PAGES = {
    overview: { group: '概览', title: '运营总览', desc: '平台整体健康度：用户规模、算柜调用、收入与近期后台操作。' },
    users: { group: '商业化', title: '用户管理', desc: '检索账号、调整套餐与加油包、停用恢复与密码重置。所有改动写入审计日志。' },
    orders: { group: '商业化', title: '订单与收入', desc: '支付流水与订单状态，支持人工核销待支付订单。' },
    usage: { group: '商业化', title: '用量与配额', desc: '按月份查看算柜调用明细与配额消耗。' },
    feedback: { group: '质量与数据', title: '反馈与标注', desc: '真实装载结果的采纳、人工编辑与标注质量。' },
    audit: { group: '质量与数据', title: '审计日志', desc: '后台所有写操作留痕，可按时间追溯操作人与目标。' },
    rsi: { group: '算法进化', title: '进化舱 · 练功房', desc: '自进化引擎实时状态、代际上升曲线、盲测门禁与快照热回滚。' },
  };
  const TITLES = Object.fromEntries(Object.entries(PAGES).map(([k, v]) => [k, v.title]));

  const state = {
    view: 'overview',
    admin: null,
    modalUserId: null,
    rsiGenerations: [],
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
      who.innerHTML = `<strong>${V.esc(state.admin.email)}</strong><span>管理员</span>`;
    }
  }

  function pageHead(meta) {
    if (!meta) return '';
    return '<div class="page-head">' +
      '<div class="page-head-main">' +
        '<h2 class="page-head-title">' + V.esc(meta.title) + '</h2>' +
        '<p class="page-head-desc">' + V.esc(meta.desc) + '</p>' +
      '</div>' +
    '</div>';
  }

  function applyChrome(view) {
    const meta = PAGES[view] || PAGES.overview;
    const crumb = document.getElementById('crumb-group');
    if (crumb) crumb.textContent = meta.group;
    const title = document.getElementById('page-title');
    if (title) title.textContent = meta.title;
    document.title = '3D-AICIVS 运营控制台 · ' + meta.title;
    const stamp = document.getElementById('rsi-live-stamp');
    if (stamp) stamp.hidden = view !== 'rsi';
    document.querySelectorAll('[data-nav]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.nav === view);
    });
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
    applyChrome(state.view);
    const meta = PAGES[state.view] || PAGES.overview;
    const head = pageHead(meta);
    try {
      if (state.view === 'overview') {
        $('#view-root').innerHTML = head + V.overview(await api.overview());
      } else if (state.view === 'users') {
        const data = await api.users({ ...state.users, pageSize: 20 });
        $('#view-root').innerHTML = head + V.users(data, state.users);
      } else if (state.view === 'orders') {
        const data = await api.orders({ ...state.orders, pageSize: 20 });
        $('#view-root').innerHTML = head + V.orders(data, state.orders);
      } else if (state.view === 'usage') {
        const data = await api.usage({ ...state.usage, pageSize: 20 });
        $('#view-root').innerHTML = head + V.usage(data, state.usage.month, state.usage);
      } else if (state.view === 'audit') {
        $('#view-root').innerHTML = head + V.audit(await api.audit({ ...state.audit, pageSize: 20 }));
      } else if (state.view === 'feedback') {
        const [summary, adoptions, edits, sessions] = await Promise.all([
          api.feedbackSummary(), api.feedbackAdoptions(), api.feedbackEdits(), api.feedbackSessions(),
        ]);
        $('#view-root').innerHTML = head + V.feedback({ summary, adoptions, edits, sessions });
      } else if (state.view === 'rsi') {
        const dash = await api.rsiDashboard();
        state.rsiGenerations = dash.generations || [];
        $('#view-root').innerHTML = head + ((root.AdminRsiView && root.AdminRsiView.render(dash)) || '');
        stampLive(dash);
        const wbSlot = document.getElementById('rsi-live-slot');
        if (wbSlot && root.AdminRsiWorkbench) {
          root.AdminRsiWorkbench.mount(wbSlot, dash, { onRefresh: load });
        }
        if (root.AdminRsiPerf) root.AdminRsiPerf.start(api);
        startLive();
      }
    } catch (err) {
      handleError(err);
      $('#view-root').innerHTML = '<div class="empty">加载失败</div>';
    }
  }

  // --- 练功房实时刷新：增量更新，不整页重绘 ---
  const LIVE_INTERVAL = 2500;
  let liveTimer = null;
  let liveBusy = false;

  function stopLive() {
    if (liveTimer) { clearTimeout(liveTimer); liveTimer = null; }
  }

  function stampLive(dash) {
    const el = document.getElementById('rsi-live-stamp');
    if (!el) return;
    const running = Boolean(dash && (dash.running_job || (dash.tests && dash.tests.active && dash.tests.active.running)));
    const now = new Date();
    const hhmmss = [now.getHours(), now.getMinutes(), now.getSeconds()]
      .map((n) => String(n).padStart(2, '0')).join(':');
    el.dataset.state = running ? 'running' : 'idle';
    el.textContent = (running ? '实时采集中' : '已停止采集') + ' · 更新于 ' + hhmmss;
  }

  async function liveTick() {
    liveTimer = null;
    if (state.view !== 'rsi') return;
    if (document.hidden) { liveTimer = setTimeout(liveTick, LIVE_INTERVAL); return; }
    if (liveBusy) { liveTimer = setTimeout(liveTick, LIVE_INTERVAL); return; }
    liveBusy = true;
    try {
      const dash = await api.rsiDashboard();
      state.rsiGenerations = dash.generations || [];
      if (root.AdminRsiView && typeof root.AdminRsiView.update === 'function') {
        root.AdminRsiView.update(dash);
      }
      stampLive(dash);
      if (root.AdminRsiWorkbench) root.AdminRsiWorkbench.update(dash);
    } catch (err) {
      // 轮询失败保持静默，避免打断正在看数据的操作者；401 才登出
      if (err && err.status === 401) { handleError(err); return; }
    } finally {
      liveBusy = false;
      if (state.view === 'rsi') liveTimer = setTimeout(liveTick, LIVE_INTERVAL);
    }
  }

  function startLive() {
    stopLive();
    liveTimer = setTimeout(liveTick, LIVE_INTERVAL);
  }

  function navigate(view) {
    if (!TITLES[view]) return;
    stopLive();
    if (state.view === 'rsi' && view !== 'rsi') {
      if (root.AdminRsiPerf) root.AdminRsiPerf.stop();
    }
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
      if (!window.confirm(`确认将该用户的套餐修改为「${planId}」？`)) return;
      button.disabled = true;
      try {
        await api.patchUser(id, { plan_id: planId });
        await refreshAfterUserAction(id, '套餐已更新');
      } catch (err) { handleError(err); }
      finally { button.disabled = false; }
      return;
    }

    if (action === 'toggle-status') {
      const next = button.dataset.status;
      if (!window.confirm(next === 'disabled' ? '确认停用该账号？停用后无法登录与调用 API。' : '确认恢复该账号？')) return;
      button.disabled = true;
      try {
        await api.patchUser(id, { status: next });
        await refreshAfterUserAction(id, next === 'disabled' ? '账号已停用' : '账号已恢复');
      } catch (err) { handleError(err); }
      finally { button.disabled = false; }
      return;
    }

    if (action === 'adjust-credits') {
      const raw = $('#um-credits') && $('#um-credits').value;
      const delta = Number(raw);
      if (!Number.isFinite(delta) || delta === 0) { toast('请输入非零整数', true); return; }
      const reason = ($('#um-reason') && $('#um-reason').value.trim()) || '后台调整';
      if (!window.confirm(`确认${delta > 0 ? '增加' : '扣减'} ${Math.abs(delta)} 次加油包？（原因：${reason}）`)) return;
      button.disabled = true;
      try {
        await api.patchUser(id, { credits_delta: delta, reason });
        await refreshAfterUserAction(id, `加油包已调整 ${delta > 0 ? '+' : ''}${delta}`);
      } catch (err) { handleError(err); }
      finally { button.disabled = false; }
      return;
    }

    if (action === 'rsi-start-job') {
      const jobType = button.dataset.job;
      const niche = ($('#rsi-niche') && $('#rsi-niche').value) || 'all';
      const iters = Number(($('#rsi-iters') && $('#rsi-iters').value) || 4);
      button.disabled = true;
      try {
        await api.rsiStartJob({ job_type: jobType, niche, iters });
        toast('进化任务已启动，正在后台执行…');
        load();
      } catch (err) { handleError(err); button.disabled = false; }
      return;
    }

    if (action === 'rsi-cancel-job') {
      if (!window.confirm('确认中止当前正在运行的进化任务？')) return;
      button.disabled = true;
      try {
        await api.rsiCancelJob(id);
        toast('已发送中止指令');
        load();
      } catch (err) { handleError(err); button.disabled = false; }
      return;
    }


    if (action === 'rsi-test-run') {
      const profile = button.dataset.profile || 'smoke';
      const profileZh = { smoke: '冒烟', standard: '标准', full: '全量' }[profile] || profile;
      button.disabled = true;
      try {
        await api.rsiTestRun({ profile });
        toast(`已启动${profileZh}测试，实时进度见「算力与测试」分舱`);
        load();
      } catch (err) { handleError(err); button.disabled = false; }
      return;
    }

    if (action === 'rsi-test-stop') {
      if (!window.confirm('确认停止当前正在执行的测试任务？')) return;
      button.disabled = true;
      try {
        await api.rsiTestStop();
        toast('已发送停止指令');
        load();
      } catch (err) { handleError(err); button.disabled = false; }
      return;
    }

    if (action === 'rsi-test-detail') {
      try {
        const res = await api.rsiTestDetail(id);
        if (root.AdminRsiView) $('#modal-root').innerHTML = root.AdminRsiView.testDetailModal(res.run);
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'rsi-rollback') {
      if (!window.confirm(`确认将线上特种兵战队回滚至快照 ${id}？回滚将在 1 秒内生效。`)) return;
      try {
        await api.rsiRollback(id);
        toast(`已回滚至快照 ${id}`);
        load();
      } catch (err) { handleError(err); }
      return;
    }

    if (action === 'rsi-gen-detail') {
      const item = state.rsiGenerations[Number(button.dataset.idx)];
      if (item && root.AdminRsiView) {
        $('#modal-root').innerHTML = root.AdminRsiView.detailModal(item);
      }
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

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && state.view === 'rsi' && !liveTimer && !liveBusy) liveTick();
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      closeModal();
      if (root.AdminRsiWorkbench && typeof root.AdminRsiWorkbench.closeDrawer === 'function') {
        root.AdminRsiWorkbench.closeDrawer();
      }
    }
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
    const scaleSlot = $('#admin-scale-slot');
    if (scaleSlot && root.UIKit && typeof root.UIKit.createScaleSwitcher === 'function') {
      scaleSlot.appendChild(root.UIKit.createScaleSwitcher({ compact: true }));
    }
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
