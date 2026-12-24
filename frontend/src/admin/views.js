(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.AdminViews = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const PLAN_LABELS = { free: '免费版', pro: '专业版', business: '商业版', enterprise: '企业版' };
  const STATUS_LABELS = { active: '正常', disabled: '已停用' };
  const ORDER_STATUS = { pending: '待支付', paid: '已支付', refunded: '已退款', failed: '失败' };
  const ORDER_TONE = { pending: 'amber', paid: 'green', refunded: 'gray', failed: 'red' };

  function esc(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function num(value) { return Number(value || 0).toLocaleString('zh-CN'); }
  function money(value) {
    return Number(value || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function when(value) {
    if (!value) return '-';
    return String(value).replace('T', ' ').replace('Z', '').slice(0, 19);
  }

  function badge(text, tone) { return `<span class="badge ${tone || 'gray'}">${esc(text)}</span>`; }
  function planBadge(id) { return badge(PLAN_LABELS[id] || id || '-', id === 'free' ? 'gray' : 'blue'); }
  function statusBadge(status) {
    return badge(STATUS_LABELS[status] || status || '-', status === 'active' ? 'green' : 'red');
  }
  function roleBadge(role) { return role === 'admin' ? badge('管理员', 'amber') : badge('用户', 'gray'); }

  function pager(data) {
    const pages = Number(data.pages || 0);
    const page = Number(data.page || 1);
    if (pages <= 1) return '';
    return `<div class="pager">
      <span class="count">共 ${num(data.total)} 条 · 第 ${page} / ${pages} 页</span>
      <span class="spacer"></span>
      <button class="btn btn-sm btn-ghost" data-page="${page - 1}" ${page <= 1 ? 'disabled' : ''}>上一页</button>
      <button class="btn btn-sm btn-ghost" data-page="${page + 1}" ${page >= pages ? 'disabled' : ''}>下一页</button>
    </div>`;
  }

  function empty(text) { return `<div class="empty">${esc(text || '暂无数据')}</div>`; }

  function statCards(items) {
    return `<div class="cards">${items.map((item) => `
      <div class="card">
        <div class="label">${esc(item.label)}</div>
        <div class="value">${item.value}</div>
        ${item.hint ? `<div class="hint">${esc(item.hint)}</div>` : ''}
      </div>`).join('')}</div>`;
  }

  function bars(rows, total) {
    if (!rows || !rows.length) return empty('暂无分布数据');
    const max = Number(total || Math.max.apply(null, rows.map((r) => Number(r.count || 0))) || 1);
    return `<div class="bars">${rows.map((row) => `
      <div class="bar-row">
        <span>${esc(row.label || row.plan_id || row.region || '-')}</span>
        <span class="bar-track"><span class="bar-fill" style="width:${Math.max(2, Math.round(Number(row.count || 0) / max * 100))}%"></span></span>
        <span class="num">${num(row.count)}</span>
      </div>`).join('')}</div>`;
  }

  function overview(data) {
    const users = data.users || {}, usage = data.usage || {}, billing = data.billing || {};
    const cards = statCards([
      { label: '用户总数', value: num(users.total), hint: `停用 ${num(users.disabled)} · 7 日新增 ${num(users.new_7d)}` },
      { label: '本月活跃用户', value: num(usage.active_month), hint: `30 日新增 ${num(users.new_30d)}` },
      { label: '本月算柜次数', value: num(usage.solves_month), hint: data.month_key || '' },
      { label: '本月收入', value: '¥' + money(billing.revenue_month), hint: `累计 ¥${money(billing.revenue_total)}` },
      { label: '待支付订单', value: num(billing.pending_orders), hint: `已支付 ${num(billing.paid_orders)} 单` },
    ]);
    const planRows = (data.plan_distribution || []).map((r) => ({ ...r, label: PLAN_LABELS[r.plan_id] || r.plan_id }));
    const topRows = (data.top_users || []).map((u) => `<tr>
      <td class="truncate" title="${esc(u.email)}">${esc(u.email)}</td>
      <td>${planBadge(u.plan_id)}</td>
      <td class="num">${num(u.used)}</td></tr>`).join('');
    const auditRows = (data.recent_audit || []).map((a) => `<tr>
      <td class="mono" title="${esc(a.target_type)} ${esc(a.target_id)}">${esc(a.action)}</td>
      <td class="truncate">${esc(a.actor_email || a.actor_id)}</td>
      <td class="mono" title="${esc(when(a.created_at))}">${esc(when(a.created_at).slice(5, 16))}</td></tr>`).join('');

    return `${cards}
      <div class="grid-2">
        <div class="panel">
          <div class="panel-head"><h2>套餐分布</h2></div>
          <div class="panel-body">${bars(planRows, users.total)}</div>
        </div>
        <div class="panel">
          <div class="panel-head"><h2>地区分布</h2></div>
          <div class="panel-body">${bars(data.region_distribution || [], users.total)}</div>
        </div>
      </div>
      <div class="grid-2">
        <div class="panel">
          <div class="panel-head"><h2>本月调用 Top 8</h2></div>
          ${topRows ? `<table><thead><tr><th>用户</th><th>套餐</th><th class="num">次数</th></tr></thead><tbody>${topRows}</tbody></table>` : empty('本月还没有调用记录')}
        </div>
        <div class="panel">
          <div class="panel-head"><h2>最近后台操作</h2></div>
          ${auditRows ? `<table><thead><tr><th>动作</th><th>操作人</th><th>时间</th></tr></thead><tbody>${auditRows}</tbody></table>` : empty('还没有后台操作记录')}
        </div>
      </div>`;
  }

  function users(data, filters) {
    const f = filters || {};
    const planOptions = ['', 'free', 'pro', 'business', 'enterprise'].map((id) =>
      `<option value="${id}" ${f.plan === id ? 'selected' : ''}>${id ? PLAN_LABELS[id] : '全部套餐'}</option>`).join('');
    const statusOptions = ['', 'active', 'disabled'].map((id) =>
      `<option value="${id}" ${f.status === id ? 'selected' : ''}>${id ? STATUS_LABELS[id] : '全部状态'}</option>`).join('');
    const rows = (data.items || []).map((u) => `<tr>
      <td class="truncate" title="${esc(u.email)}">${esc(u.email)}</td>
      <td>${roleBadge(u.role)}</td>
      <td>${planBadge(u.plan_id)}</td>
      <td class="num">${num(u.monthly_used)}</td>
      <td class="num">${num(u.extra_credits)}</td>
      <td>${esc(u.region || '-')}</td>
      <td>${statusBadge(u.status)}</td>
      <td class="mono">${when(u.created_at)}</td>
      <td><button class="btn btn-sm btn-ghost" data-action="user" data-id="${esc(u.id)}">详情</button></td>
    </tr>`).join('');

    return `<div class="panel">
      <div class="panel-head">
        <form class="toolbar" data-form="users" onsubmit="return false">
          <input name="q" placeholder="搜索邮箱或用户 ID" value="${esc(f.q || '')}" />
          <select name="plan">${planOptions}</select>
          <select name="status">${statusOptions}</select>
          <button class="btn btn-sm btn-primary" type="submit">筛选</button>
          <button class="btn btn-sm btn-ghost" type="button" data-action="reset-filters">重置</button>
        </form>
        <span class="spacer"></span>
        <span class="count">共 ${num(data.total)} 人</span>
      </div>
      ${rows ? `<table class="wide"><thead><tr><th>邮箱</th><th>角色</th><th>套餐</th><th class="num">本月已用</th><th class="num">加油包</th><th>地区</th><th>状态</th><th>注册时间</th><th></th></tr></thead><tbody>${rows}</tbody></table>` : empty('没有匹配的用户')}
      ${pager(data)}
    </div>`;
  }

  function userModal(detail, userId) {
    const u = detail.user || {};
    const q = detail.quota || {};
    const planOptions = ['free', 'pro', 'business', 'enterprise'].map((id) =>
      `<option value="${id}" ${u.plan_id === id ? 'selected' : ''}>${PLAN_LABELS[id]}</option>`).join('');
    const keys = (detail.api_keys || []).map((k) => `<tr>
      <td class="mono">${esc(k.key_prefix)}…</td>
      <td>${esc(k.name)}</td>
      <td class="mono">${when(k.created_at)}</td>
      <td class="mono">${when(k.last_used_at)}</td>
      <td><button class="btn btn-sm btn-danger" data-action="revoke-key" data-id="${esc(userId)}" data-prefix="${esc(k.key_prefix)}">吊销</button></td>
    </tr>`).join('');
    const shares = (detail.share_links || []).map((s) => `<tr>
      <td class="mono truncate">${esc(s.token)}</td>
      <td class="mono truncate">${esc(s.job_id)}</td>
      <td class="mono">${when(s.created_at)}</td>
      <td><button class="btn btn-sm btn-danger" data-action="revoke-share" data-token="${esc(s.token)}">吊销</button></td>
    </tr>`).join('');
    const ledger = (detail.ledger || []).slice(0, 10).map((l) => `<tr>
      <td class="mono">${esc(l.month_key)}</td>
      <td class="num">${l.delta > 0 ? '+' : ''}${num(l.delta)}</td>
      <td>${esc(l.source)}</td>
      <td class="num">${num(l.sku_count)}</td>
      <td class="mono">${when(l.created_at)}</td>
    </tr>`).join('');
    const orders = (detail.orders || []).slice(0, 10).map((o) => `<tr>
      <td class="mono truncate">${esc(o.order_id)}</td>
      <td>${esc(PLAN_LABELS[o.item_id] || o.item_id)}</td>
      <td class="num">${esc(o.currency)} ${money(o.amount)}</td>
      <td>${badge(ORDER_STATUS[o.status] || o.status, ORDER_TONE[o.status])}</td>
      <td class="mono">${when(o.created_at)}</td>
    </tr>`).join('');

    const nextStatus = u.status === 'disabled' ? 'active' : 'disabled';
    return `<div class="backdrop" data-action="close-modal">
      <div class="modal" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h2>${esc(u.email)}</h2>
          ${roleBadge(u.role)} ${statusBadge(u.status)} ${planBadge(u.plan_id)}
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" data-action="close-modal">关闭</button>
        </div>
        <div class="modal-body">
          <div class="modal-section">
            <h3>账号概览</h3>
            <dl class="kv">
              <dt>用户 ID</dt><dd class="mono">${esc(u.id)}</dd>
              <dt>地区 / 语言</dt><dd>${esc(u.region || '-')} / ${esc(u.locale || '-')} / ${esc(u.unit_system || '-')}</dd>
              <dt>注册时间</dt><dd>${when(u.created_at)}</dd>
              <dt>本月配额</dt><dd>已用 ${num(q.monthly_used)} / ${num(q.monthly_quota)} · 剩余 ${num(q.monthly_remaining)} · 加油包 ${num(q.extra_credits)}</dd>
            </dl>
          </div>

          <div class="modal-section">
            <h3>套餐与账号状态</h3>
            <div class="form-row">
              <select id="um-plan">${planOptions}</select>
              <button class="btn btn-sm btn-primary" data-action="save-plan" data-id="${esc(userId)}">保存套餐</button>
              <button class="btn btn-sm ${nextStatus === 'disabled' ? 'btn-danger' : 'btn-ghost'}"
                data-action="toggle-status" data-id="${esc(userId)}" data-status="${nextStatus}">
                ${nextStatus === 'disabled' ? '停用账号' : '恢复账号'}
              </button>
            </div>
          </div>

          <div class="modal-section">
            <h3>加油包次数</h3>
            <div class="form-row">
              <input id="um-credits" type="number" step="1" placeholder="正数增加 / 负数扣减" />
              <input id="um-reason" placeholder="调整原因（写入审计）" maxlength="120" />
              <button class="btn btn-sm btn-primary" data-action="adjust-credits" data-id="${esc(userId)}">调整</button>
            </div>
          </div>

          <div class="modal-section">
            <h3>重置密码</h3>
            <div class="form-row">
              <input id="um-password" type="password" minlength="8" placeholder="新密码（至少 8 位）" autocomplete="new-password" />
              <button class="btn btn-sm btn-danger" data-action="reset-password" data-id="${esc(userId)}">重置密码</button>
            </div>
          </div>

          <div class="modal-section">
            <h3>API Key（${(detail.api_keys || []).length}）</h3>
            ${keys ? `<table><thead><tr><th>前缀</th><th>名称</th><th>创建</th><th>最后使用</th><th></th></tr></thead><tbody>${keys}</tbody></table>` : empty('没有 API Key')}
          </div>

          <div class="modal-section">
            <h3>3D 分享链接（${(detail.share_links || []).length}）</h3>
            ${shares ? `<table><thead><tr><th>分享令牌</th><th>任务编号</th><th>创建</th><th></th></tr></thead><tbody>${shares}</tbody></table>` : empty('没有分享链接')}
          </div>

          <div class="modal-section">
            <h3>最近调用（最多 10 条）</h3>
            ${ledger ? `<table><thead><tr><th>月份</th><th class="num">扣减</th><th>来源</th><th class="num">SKU</th><th>时间</th></tr></thead><tbody>${ledger}</tbody></table>` : empty('没有调用记录')}
          </div>

          <div class="modal-section">
            <h3>最近订单（最多 10 条）</h3>
            ${orders ? `<table><thead><tr><th>订单号</th><th>商品</th><th class="num">金额</th><th>状态</th><th>时间</th></tr></thead><tbody>${orders}</tbody></table>` : empty('没有订单')}
          </div>
        </div>
      </div>
    </div>`;
  }

  function orders(data, filters) {
    const f = filters || {};
    const statusOptions = ['', 'pending', 'paid', 'refunded', 'failed'].map((id) =>
      `<option value="${id}" ${f.status === id ? 'selected' : ''}>${id ? (ORDER_STATUS[id] || id) : '全部状态'}</option>`).join('');
    const rows = (data.items || []).map((o) => `<tr>
      <td class="mono truncate" title="${esc(o.order_id)}">${esc(o.order_id)}</td>
      <td class="truncate">${esc(o.email)}</td>
      <td>${esc(o.item_type === 'plan' ? (PLAN_LABELS[o.item_id] || o.item_id) : o.item_id)}</td>
      <td class="num">${esc(o.currency)} ${money(o.amount)}</td>
      <td>${esc(o.provider)}</td>
      <td>${badge(ORDER_STATUS[o.status] || o.status, ORDER_TONE[o.status])}</td>
      <td class="mono">${when(o.created_at)}</td>
      <td>${o.status === 'pending'
        ? `<button class="btn btn-sm btn-primary" data-action="pay-order" data-id="${esc(o.order_id)}">标记已支付</button>`
        : `<span class="count">${when(o.paid_at)}</span>`}</td>
    </tr>`).join('');

    return `<div class="panel">
      <div class="panel-head">
        <form class="toolbar" data-form="orders" onsubmit="return false">
          <input name="q" placeholder="订单号或用户邮箱" value="${esc(f.q || '')}" />
          <select name="status">${statusOptions}</select>
          <button class="btn btn-sm btn-primary" type="submit">筛选</button>
          <button class="btn btn-sm btn-ghost" type="button" data-action="reset-filters">重置</button>
        </form>
        <span class="spacer"></span>
        <span class="count">共 ${num(data.total)} 单</span>
      </div>
      ${rows ? `<table class="wide"><thead><tr><th>订单号</th><th>用户</th><th>商品</th><th class="num">金额</th><th>渠道</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table>` : empty('没有匹配的订单')}
      ${pager(data)}
    </div>`;
  }

  function usage(data, month, filters) {
    const f = filters || {};
    const rows = (data.items || []).map((u) => `<tr>
      <td class="truncate">${esc(u.email)}</td>
      <td>${planBadge(u.plan_id)}</td>
      <td class="num">${num(u.solves)}</td>
      <td class="num">${num(u.skus)}</td>
      <td class="mono">${when(u.last_at)}</td>
    </tr>`).join('');
    const current = month || data.month_key || '';
    return `<div class="panel">
      <div class="panel-head">
        <form class="toolbar" data-form="usage" onsubmit="return false">
          <input name="month" type="month" value="${esc(current)}" />
          <input name="q" placeholder="搜索邮箱" value="${esc(f.q || '')}" />
          <button class="btn btn-sm btn-primary" type="submit">查询</button>
          <button class="btn btn-sm" type="button" data-action="reset-filters">重置</button>
        </form>
        <span class="spacer"></span>
        <span class="count">${esc(current)} · 活跃用户 ${num(data.total)}</span>
      </div>
      ${rows ? `<table><thead><tr><th>用户</th><th>套餐</th><th class="num">调用次数</th><th class="num">SKU 总量</th><th>最后调用</th></tr></thead><tbody>${rows}</tbody></table>` : empty('该月没有调用记录')}
      ${pager(data)}
    </div>`;
  }

  function audit(data) {
    const rows = (data.items || []).map((a) => `<tr>
      <td class="mono">${esc(a.action)}</td>
      <td>${esc(a.target_type)}</td>
      <td class="mono truncate">${esc(a.target_id)}</td>
      <td class="truncate">${esc(a.actor_email || a.actor_id)}</td>
      <td class="mono truncate" title="${esc(JSON.stringify(a.detail || {}))}">${esc(JSON.stringify(a.detail || {}))}</td>
      <td class="mono">${when(a.created_at)}</td>
    </tr>`).join('');
    return `<div class="panel">
      <div class="panel-head"><h2>审计日志</h2><span class="spacer"></span><span class="count">共 ${num(data.total)} 条</span></div>
      ${rows ? `<table class="wide"><thead><tr><th>动作</th><th>对象类型</th><th>对象</th><th>操作人</th><th>详情</th><th>时间</th></tr></thead><tbody>${rows}</tbody></table>` : empty('暂无审计记录')}
      ${pager(data)}
    </div>`;
  }

  function feedback(data) {
    const summary = (data && data.summary && data.summary.edits) || {};
    const adoptions = (data && data.adoptions && data.adoptions.adoptions) || [];
    const edits = (data && data.edits && data.edits.events) || [];
    const sessions = (data && data.sessions && data.sessions.sessions) || [];
    const gate = summary.gateCounts || {};
    const actionRows = Object.entries(summary.actionCounts || {}).map(([k, v]) =>
      `<span class="pill">${esc(k)} ${num(v)}</span>`).join(' ');
    const adoptionRows = adoptions.slice(0, 10).map((a) => `<tr>
      <td class="mono truncate">${esc(a.plan_id)}</td>
      <td class="mono">${esc(a.chosen_plan_key)}</td>
      <td class="mono">${esc(a.recommended_plan_key)}</td>
      <td class="truncate">${esc(a.operator)}</td>
      <td class="mono">${when(a.created_at)}</td>
    </tr>`).join('');
    const editRows = edits.slice(0, 10).map((e) => `<tr>
      <td class="mono">${esc(e.action)}</td>
      <td class="mono">${esc(e.sku_id)}</td>
      <td class="mono truncate">${esc(e.plan_id)}</td>
      <td>${e.accepted ? '✅' : '❌'}</td>
      <td class="mono">${esc((e.validation && e.validation.gateVerdict) || '—')}</td>
      <td class="mono">${when(e.created_at)}</td>
    </tr>`).join('');
    const sessionRows = sessions.slice(0, 10).map((s) => `<tr>
      <td class="mono truncate">${esc(s.plan_id)}</td>
      <td class="num">${s.initial_util == null ? '—' : Number(s.initial_util).toFixed(2) + '%'}</td>
      <td class="num">${s.final_util == null ? '—' : Number(s.final_util).toFixed(2) + '%'}</td>
      <td class="mono">${esc(s.initial_gate || '—')} → ${esc(s.final_gate || '—')}</td>
      <td class="num">${num(s.edit_count)}</td>
      <td class="mono">${when(s.created_at)}</td>
    </tr>`).join('');
    const gateSummary = Object.entries(gate).map(([k, v]) => `${esc(k)} ${num(v)}`).join(' · ') || '暂无门禁统计';
    return `<div class="panel">
      <div class="panel-head"><h2>反馈概览</h2><span class="spacer"></span><span class="count">编辑 ${num(summary.events)} · 接受率 ${summary.acceptanceRate == null ? '—' : (summary.acceptanceRate * 100).toFixed(1) + '%'}</span></div>
      <div class="cards">
        <div class="card"><div class="label">编辑事件</div><div class="val">${num(summary.events)}</div></div>
        <div class="card"><div class="label">接受 / 拒绝</div><div class="val">${num(summary.accepted)} / ${num(summary.rejected)}</div></div>
        <div class="card"><div class="label">采用反馈</div><div class="val">${num(adoptions.length)}</div></div>
        <div class="card"><div class="label">编辑会话</div><div class="val">${num(sessions.length)}</div></div>
      </div>
      <div class="panel-head"><h3>动作分布</h3><span class="spacer"></span><span class="count">门禁统计：${gateSummary}</span></div>
      <div class="action-rows">${actionRows || '<span class="muted">暂无动作</span>'}</div>
      <div class="panel-head"><h3>最近采用</h3></div>
      ${adoptionRows ? `<table><thead><tr><th>方案</th><th>采用</th><th>系统推荐</th><th>操作人</th><th>时间</th></tr></thead><tbody>${adoptionRows}</tbody></table>` : empty('暂无采用反馈')}
      <div class="panel-head"><h3>最近编辑</h3></div>
      ${editRows ? `<table><thead><tr><th>动作</th><th>SKU</th><th>方案</th><th>接受</th><th>门禁裁决</th><th>时间</th></tr></thead><tbody>${editRows}</tbody></table>` : empty('暂无编辑事件')}
      <div class="panel-head"><h3>编辑会话对比</h3></div>
      ${sessionRows ? `<table><thead><tr><th>方案</th><th class="num">初始利用率</th><th class="num">最终利用率</th><th>门禁变化</th><th class="num">编辑次数</th><th>时间</th></tr></thead><tbody>${sessionRows}</tbody></table>` : empty('暂无编辑会话')}
    </div>`;
  }

  return { overview, users, userModal, orders, usage, audit, feedback, esc, plan: planBadge };
});
