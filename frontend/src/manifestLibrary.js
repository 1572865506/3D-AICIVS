/**
 * manifestLibrary.js — 用户货单库（保存 / 载入 / 删除已保存货单）
 *
 * 用途：
 * - 登录用户可把当前货单存进自己的货单库，下次直接「载入」，无需重复导入 Excel；
 * - 未登录时展示引导态，点击即唤起 SaaS 登录弹窗；
 * - 所有请求走 /api/v1/manifests（后端 backend/saas/manifests.py + server.py 路由）。
 *
 * 入口：window.ManifestLibrary.init({ getItems, getContainerType, applyItems })
 *   - getItems()           返回当前货单 SKU 数组
 *   - getContainerType()   返回当前柜型代码（如 '40HQ'）
 *   - applyItems(items, meta) 由宿主页面把货单灌入主状态并重绘
 * 被谁调用：index.html 主脚本在 DOM 就绪后调用 init()。
 */
(function (root) {
  'use strict';

  const API_BASE = '/api/v1/manifests';
  const TOKEN_KEY = 'aicivs_jwt';
  const LIST_LIMIT_NOTE = 50;

  let host = null;      // { getItems, getContainerType, applyItems }
  let bound = false;
  let loading = false;

  function doc() { return root.document; }

  function t(key, fallback) {
    const i18n = root.I18N;
    if (i18n && typeof i18n.t === 'function') {
      const val = i18n.t(key);
      if (val && val !== key) return val;
    }
    return fallback;
  }

  function token() {
    if (root.__AICIVS_JWT__) return root.__AICIVS_JWT__;
    try { return root.localStorage ? root.localStorage.getItem(TOKEN_KEY) || '' : ''; } catch (_) { return ''; }
  }

  function isLoggedIn() {
    return Boolean(token());
  }

  async function request(path, options) {
    const headers = { 'Content-Type': 'application/json' };
    const tk = token();
    if (tk) headers.Authorization = 'Bearer ' + tk;
    const res = await root.fetch(path, Object.assign({}, options || {}, { headers }));
    let data = null;
    try { data = await res.json(); } catch (_) { /* 空响应 */ }
    if (!res.ok) {
      const raw = data || {};
      const msg = raw.error || raw.detail || ('HTTP ' + res.status);
      const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
      err.status = res.status;
      err.data = raw;
      throw err;
    }
    return data || {};
  }

  function el(tag, cls, text) {
    const node = doc().createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function toast(msg, type) {
    if (typeof root.showToast === 'function') root.showToast(msg, type || 'info');
  }

  function renderEmpty(title, desc, actionLabel, onAction) {
    const wrap = el('div', 'ml-empty');
    wrap.appendChild(el('div', 'ml-empty-title', title));
    if (desc) wrap.appendChild(el('div', 'ml-empty-desc', desc));
    if (actionLabel && onAction) {
      const btn = el('button', 'ui-btn ui-btn--primary ui-btn--sm ml-empty-action', actionLabel);
      btn.type = 'button';
      btn.addEventListener('click', onAction);
      wrap.appendChild(btn);
    }
    return wrap;
  }

  function renderSkeleton(count) {
    const wrap = el('div', 'ml-skeleton-row');
    for (let i = 0; i < count; i += 1) wrap.appendChild(el('div', 'ml-skeleton-cell'));
    return wrap;
  }

  function renderList(manifests) {
    const hostEl = doc().getElementById('manifest-library-list');
    if (!hostEl) return;
    hostEl.innerHTML = '';
    setCount(manifests.length);
    if (!manifests.length) {
      hostEl.appendChild(renderEmpty(
        t('manifestLib.emptyTitle', '还没有保存过货单'),
        t('manifestLib.emptyDesc', '导入货单后点「保存当前货单」，下次可直接载入，不必重新上传表格。'),
      ));
      return;
    }
    manifests.forEach((item) => hostEl.appendChild(renderRow(item)));
  }

  function renderRow(item) {
    const row = el('div', 'ml-item');
    row.dataset.manifestId = item.id;

    const main = el('div', 'ml-item-main');
    main.appendChild(el('div', 'ml-item-name', item.name || t('manifestLib.untitled', '未命名货单')));
    const meta = el('div', 'ml-item-meta');
    const isEn = root.I18N && root.I18N.getLocale && root.I18N.getLocale() === 'en-US';
    meta.appendChild(el('span', 'ml-meta-chip', (item.sku_count || 0) + (isEn ? ' SKUs' : ' 种 SKU')));
    if (item.total_quantity) meta.appendChild(el('span', 'ml-meta-chip', (item.total_quantity || 0) + (isEn ? ' pcs' : ' 箱')));
    if (item.container_type) meta.appendChild(el('span', 'ml-meta-chip ml-meta-chip--type', item.container_type));
    meta.appendChild(el('span', 'ml-meta-time', formatTime(item.updated_at || item.created_at)));
    main.appendChild(meta);

    const actions = el('div', 'ml-item-actions');
    const loadBtn = el('button', 'ui-btn ui-btn--secondary ui-btn--sm', t('manifestLib.load', '载入'));
    loadBtn.type = 'button';
    loadBtn.addEventListener('click', () => loadItem(item.id, loadBtn));
    const delBtn = el('button', 'ui-btn ui-btn--ghost ui-btn--sm ml-item-del', t('manifestLib.delete', '删除'));
    delBtn.type = 'button';
    delBtn.addEventListener('click', () => removeItem(item.id, item.name, delBtn));
    actions.appendChild(loadBtn);
    actions.appendChild(delBtn);

    row.appendChild(main);
    row.appendChild(actions);
    return row;
  }

  async function loadItem(id, btn) {
    if (!host || typeof host.applyItems !== 'function') return;
    btn.disabled = true;
    try {
      const data = await request(API_BASE + '/' + encodeURIComponent(id), { method: 'GET' });
      const record = data.manifest || {};
      const items = Array.isArray(record.items) ? record.items : [];
      if (!items.length) {
        toast(t('manifestLib.loadEmpty', '该货单没有可载入的 SKU'), 'warning');
        return;
      }
      host.applyItems(items, record);
    } catch (err) {
      toast(err.message || t('manifestLib.loadFail', '载入货单失败'), 'error');
    } finally {
      btn.disabled = false;
    }
  }

  async function removeItem(id, name, btn) {
    const ok = root.confirm
      ? root.confirm(t('manifestLib.deleteConfirm', '确定删除货单「{name}」吗？').replace('{name}', name || ''))
      : true;
    if (!ok) return;
    btn.disabled = true;
    try {
      await request(API_BASE + '/' + encodeURIComponent(id) + '/delete', { method: 'POST' });
      toast(t('manifestLib.deleted', '货单已删除'), 'success');
      await refresh();
    } catch (err) {
      toast(err.message || t('manifestLib.deleteFail', '删除失败'), 'error');
      btn.disabled = false;
    }
  }

  async function refresh() {
    const hostEl = doc().getElementById('manifest-library-list');
    if (!hostEl) return;
    if (!isLoggedIn()) {
      hostEl.innerHTML = '';
      setCount(0);
      hostEl.appendChild(renderEmpty(
        t('manifestLib.guestTitle', '登录后可保存货单'),
        t('manifestLib.guestDesc', '登录账号后，货单会存进你的货单库，换台电脑也能直接载入。'),
        t('manifestLib.login', '登录 / 注册'),
        () => { if (root.SaasClient && root.SaasClient.openSmartModal) root.SaasClient.openSmartModal(); },
      ));
      setSaveEnabled(false);
      return;
    }
    if (loading) return;
    loading = true;
    hostEl.innerHTML = '';
    hostEl.appendChild(renderSkeleton(3));
    setSaveEnabled(true);
    try {
      const data = await request(API_BASE, { method: 'GET' });
      renderList(Array.isArray(data.manifests) ? data.manifests : []);
    } catch (err) {
      hostEl.innerHTML = '';
      if (err.status === 401) {
        hostEl.appendChild(renderEmpty(
          t('manifestLib.guestTitle', '登录后可保存货单'),
          t('manifestLib.guestDesc', '登录账号后，货单会存进你的货单库，换台电脑也能直接载入。'),
          t('manifestLib.login', '登录 / 注册'),
          () => { if (root.SaasClient && root.SaasClient.openSmartModal) root.SaasClient.openSmartModal(); },
        ));
        setSaveEnabled(false);
      } else {
        hostEl.appendChild(renderEmpty(
          t('manifestLib.errorTitle', '货单库加载失败'),
          err.message || '',
          t('manifestLib.retry', '重试'),
          () => { refresh(); },
        ));
      }
    } finally {
      loading = false;
    }
  }

  function setCount(n) {
    const badge = doc().getElementById('manifest-lib-count');
    if (badge) badge.textContent = String(n);
  }

  function setSaveEnabled(enabled) {
    const btn = doc().getElementById('manifest-lib-save');
    if (btn) {
      btn.disabled = !enabled;
      btn.title = enabled ? '' : t('manifestLib.saveHint', '登录后可保存到货单库');
    }
  }

  async function saveCurrent() {
    if (!host || typeof host.getItems !== 'function') return;
    if (!isLoggedIn()) {
      toast(t('manifestLib.loginFirst', '请先登录，再保存货单'), 'warning');
      if (root.SaasClient && root.SaasClient.openSmartModal) root.SaasClient.openSmartModal();
      return;
    }
    const items = host.getItems() || [];
    if (!items.length) {
      toast(t('manifestLib.nothingToSave', '当前货单为空，没有可保存的 SKU'), 'warning');
      return;
    }
    const nameInput = doc().getElementById('manifest-lib-name');
    const name = (nameInput && nameInput.value ? nameInput.value : '').trim();
    const btn = doc().getElementById('manifest-lib-save');
    if (btn) btn.disabled = true;
    try {
      const payload = {
        name: name || defaultName(),
        container_type: typeof host.getContainerType === 'function' ? host.getContainerType() : '',
        items,
      };
      await request(API_BASE, { method: 'POST', body: JSON.stringify(payload) });
      if (nameInput) nameInput.value = '';
      toast(t('manifestLib.saved', '货单已保存到货单库'), 'success');
      await refresh();
    } catch (err) {
      toast(err.message || t('manifestLib.saveFail', '保存失败'), 'error');
    } finally {
      if (btn) btn.disabled = false;
      setSaveEnabled(isLoggedIn());
    }
  }

  function defaultName() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `货单 ${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function bind() {
    if (bound) return;
    bound = true;
    const saveBtn = doc().getElementById('manifest-lib-save');
    if (saveBtn) saveBtn.addEventListener('click', saveCurrent);
    const refreshBtn = doc().getElementById('manifest-lib-refresh');
    if (refreshBtn) refreshBtn.addEventListener('click', refresh);
    const nameInput = doc().getElementById('manifest-lib-name');
    if (nameInput) {
      nameInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); saveCurrent(); }
      });
    }
    // 登录 / 登出后自动刷新列表
    if (typeof root.addEventListener === 'function') {
      root.addEventListener('aicivs:auth-change', refresh);
      root.addEventListener('aicivs:locale-change', refresh);
    }
  }

  function init(options) {
    host = options || {};
    if (!doc()) return;
    bind();
    refresh();
  }

  root.ManifestLibrary = {
    init,
    refresh,
    saveCurrent,
    isLoggedIn,
    MAX_MANIFESTS: LIST_LIMIT_NOTE,
  };
})(typeof window !== 'undefined' ? window : globalThis);
