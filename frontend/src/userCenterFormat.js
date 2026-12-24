/**
 * userCenterFormat.js — 用户中心共享格式化与文案工具（无 DOM 依赖）
 *
 * 用途：
 * - 统一用户中心各面板的转义、i18n 插值、日期/金额/配额格式与套餐/订单状态映射；
 * - 供 userCenterPanels.js 与 userCenter.js 复用，并便于 node 测试直接断言。
 *
 * 导出：UMD 挂载 window.UserCenterFormat（同时支持 CommonJS module.exports）。
 * 被谁调用：frontend/src/userCenterPanels.js、frontend/src/userCenter.js 与前端测试。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UserCenterFormat = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const ORDER_STATUS = {
    pending: ['uc.orderPending', 'warning'],
    paid: ['uc.orderPaid', 'success'],
    refunded: ['uc.orderRefunded', 'info'],
    failed: ['uc.orderFailed', 'danger'],
  };
  const USAGE_SOURCE = { monthly_plan: 'uc.sourceMonthly', extra_credits: 'uc.sourceExtra' };

  function t(key, vars) {
    let text = root.I18N && typeof root.I18N.t === 'function' ? root.I18N.t(key) : key;
    if (vars) Object.keys(vars).forEach((name) => {
      text = String(text).split('{' + name + '}').join(String(vars[name]));
    });
    return text;
  }

  function esc(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function icon(name) {
    return root.UIIcons && typeof root.UIIcons.getSvg === 'function'
      ? root.UIIcons.getSvg(name) : '';
  }

  function localeTag() {
    return root.I18N && root.I18N.getLocale && root.I18N.getLocale() === 'en-US' ? 'en-US' : 'zh-CN';
  }

  function num(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed.toLocaleString(localeTag()) : '-';
  }

  function formatDate(value) {
    if (!value) return '-';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value).slice(0, 10);
    return date.toLocaleDateString(localeTag());
  }

  function formatDateTime(value) {
    if (!value) return '-';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value).replace('T', ' ').slice(0, 16);
    return date.toLocaleString(localeTag(), {
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    });
  }

  function formatMoney(amount, currency) {
    const value = Number(amount);
    const code = String(currency || 'CNY').toUpperCase();
    try {
      return new Intl.NumberFormat(localeTag(), { style: 'currency', currency: code }).format(
        Number.isFinite(value) ? value : 0,
      );
    } catch (_) {
      return code + ' ' + (Number.isFinite(value) ? value.toFixed(2) : '0.00');
    }
  }

  function quotaPercent(quota) {
    const total = Number((quota || {}).monthly_quota) || 0;
    const used = Number((quota || {}).monthly_used) || 0;
    if (total <= 0) return used > 0 ? 100 : 0;
    return Math.max(0, Math.min(100, Math.round((used / total) * 100)));
  }

  function progressClass(percent) {
    if (percent >= 100) return 'ui-progress ui-progress--danger';
    if (percent >= 80) return 'ui-progress ui-progress--warning';
    return 'ui-progress';
  }

  function accountInitial(user) {
    const email = String((user || {}).email || '').trim();
    return email ? email.charAt(0).toUpperCase() : 'U';
  }

  function planName(entry) {
    if (!entry) return '-';
    const name = entry.name;
    if (name && typeof name === 'object') {
      return name[localeTag()] || name['zh-CN'] || name['en-US'] || entry.id || '-';
    }
    return String(name || entry.id || '-');
  }

  function catalogItem(data, itemType, itemId) {
    const pool = itemType === 'credit_pack' ? (data.credit_packs || []) : (data.plans || []);
    return pool.find((item) => item && item.id === itemId) || null;
  }

  function orderItemLabel(data, order) {
    const found = catalogItem(data, order.item_type, order.item_id);
    return found ? planName(found) : String(order.item_id || '-');
  }

  function orderStatusMeta(status) {
    const meta = ORDER_STATUS[status] || [null, 'info'];
    return { label: meta[0] ? t(meta[0]) : String(status || '-'), tone: meta[1] };
  }

  function usageSourceLabel(source) {
    return USAGE_SOURCE[source] ? t(USAGE_SOURCE[source]) : String(source || '-');
  }

  function badge(label, tone) {
    return '<span class="ui-badge ui-badge--' + esc(tone) + '">' + esc(label) + '</span>';
  }

  function planLimitText(plan) {
    const maxSkus = (plan || {}).max_skus;
    return maxSkus === null || maxSkus === undefined
      ? t('uc.unlimited') : t('uc.planSkus', { skus: num(maxSkus) });
  }

  return {
    t, esc, icon, num, formatDate, formatDateTime, formatMoney, quotaPercent, progressClass,
    accountInitial, planName, orderItemLabel, orderStatusMeta, usageSourceLabel, badge, planLimitText,
  };
});
