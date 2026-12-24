(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.AdminApi = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const TOKEN_KEY = 'aicivs_admin_jwt';
  let token = readToken();

  function readToken() {
    try { return (root.localStorage && root.localStorage.getItem(TOKEN_KEY)) || ''; } catch (_) { return ''; }
  }

  function setToken(value) {
    token = value || '';
    try {
      if (!root.localStorage) return;
      if (token) root.localStorage.setItem(TOKEN_KEY, token);
      else root.localStorage.removeItem(TOKEN_KEY);
    } catch (_) { /* ignore */ }
  }

  async function request(path, options) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, (options && options.headers) || {});
    if (token) headers.Authorization = 'Bearer ' + token;
    const res = await root.fetch(path, Object.assign({}, options || {}, { headers }));
    let data = null;
    try { data = await res.json(); } catch (_) { /* ignore */ }
    if (!res.ok) {
      const err = new Error((data && (data.error || data.detail)) || ('HTTP ' + res.status));
      err.status = res.status;
      err.code = data && data.code;
      err.data = data;
      if (res.status === 401) setToken('');
      throw err;
    }
    return data;
  }

  function admin(path, options) {
    return request('/api/v1/admin' + path, options);
  }

  function qs(params) {
    const usp = new URLSearchParams();
    Object.keys(params || {}).forEach((key) => {
      const value = params[key];
      if (value !== '' && value !== null && value !== undefined) usp.set(key, value);
    });
    const text = usp.toString();
    return text ? '?' + text : '';
  }

  return {
    hasToken: () => Boolean(token),

    async login(email, password) {
      const res = await request('/api/v1/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      });
      if (!res || !res.token) throw new Error('登录响应异常');
      setToken(res.token);
      try {
        const me = await admin('/me');
        if (!me.user || me.user.role !== 'admin') {
          const err = new Error('该账号不是管理员，无权进入后台');
          err.code = 'ADMIN_REQUIRED';
          throw err;
        }
        return me.user;
      } catch (err) {
        setToken('');
        throw err;
      }
    },

    logout() { setToken(''); },

    me() {
      if (!token) return Promise.reject(Object.assign(new Error('未登录'), { status: 401 }));
      return admin('/me').then((res) => res.user);
    },

    overview: () => admin('/overview').then((res) => res.overview),
    users: (params) => admin('/users' + qs(params)),
    user: (id) => admin('/users/' + encodeURIComponent(id)),
    patchUser: (id, body) => admin('/users/' + encodeURIComponent(id), {
      method: 'PATCH', body: JSON.stringify(body),
    }),
    orders: (params) => admin('/orders' + qs(params)),
    payOrder: (id, ref) => admin('/orders/' + encodeURIComponent(id) + '/pay', {
      method: 'POST', body: JSON.stringify({ provider_ref: ref || 'admin-manual' }),
    }),
    usage: (params) => admin('/usage' + qs(params)),
    audit: (params) => admin('/audit' + qs(params)),
    revokeKey: (id, prefix) => admin('/users/' + encodeURIComponent(id) + '/api-keys/revoke', {
      method: 'POST', body: JSON.stringify({ key_prefix: prefix }),
    }),
    revokeShare: (shareToken) => admin('/shares/revoke', {
      method: 'POST', body: JSON.stringify({ token: shareToken }),
    }),
    feedbackSummary: () => request('/api/v1/feedback/summary'),
    feedbackAdoptions: () => request('/api/v1/feedback/plan-adoptions'),
    feedbackEdits: () => request('/api/v1/feedback/edits?limit=30'),
    feedbackSessions: () => request('/api/v1/feedback/edit-sessions'),
    rsiDashboard: () => admin('/rsi/dashboard'),
    rsiStartJob: (body) => admin('/rsi/jobs', {
      method: 'POST', body: JSON.stringify(body || {}),
    }),
    rsiCancelJob: (jobId) => admin('/rsi/jobs/' + encodeURIComponent(jobId) + '/cancel', {
      method: 'POST', body: '{}',
    }),
    rsiRollback: (snapshotId) => admin('/rsi/rollback', {
      method: 'POST', body: JSON.stringify({ snapshot_id: snapshotId }),
    }),
    rsiLive: () => admin('/rsi/live'),
    rsiNorthStar: () => admin('/rsi/north_star'),
    rsiHealth: () => admin('/rsi/health'),
    rsiPerf: () => admin('/rsi/perf'),
    rsiTests: () => admin('/rsi/tests'),
    rsiTestRun: (body) => admin('/rsi/tests/run', {
      method: 'POST', body: JSON.stringify(body || {}),
    }),
    rsiTestStop: () => admin('/rsi/tests/stop', {
      method: 'POST', body: '{}',
    }),
    rsiTestDetail: (runId) => admin('/rsi/tests/' + encodeURIComponent(runId)),
  };
});
