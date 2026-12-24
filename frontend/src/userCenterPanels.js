/**
 * userCenterPanels.js — 用户中心各标签页的纯渲染函数（无 DOM 依赖）
 *
 * 用途：
 * - 将账户概览、套餐配额、订单、用量与设置页渲染为 HTML 字符串；
 * - 依赖 userCenterFormat.js 的转义、i18n 与格式化工具，便于 node 测试直接断言。
 *
 * 导出：UMD 挂载 window.UserCenterPanels（同时支持 CommonJS module.exports）。
 * 被谁调用：frontend/src/userCenter.js 与 frontend/tests/userCenter.test.cjs。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UserCenterPanels = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const F = root.UserCenterFormat
    || (typeof require === 'function' ? require('./userCenterFormat.js') : {});
  const { t, esc, icon, num, formatDate, formatDateTime, formatMoney, quotaPercent,
    progressClass, planName, orderItemLabel, orderStatusMeta, usageSourceLabel,
    badge, planLimitText } = F;

  const PLAN_FEATURES = [
    ['allow_export', 'uc.featureExport'],
    ['allow_dirty_import', 'uc.featureDirty'],
    ['allow_advanced_algo', 'uc.featureAdvanced'],
    ['allow_share_link', 'uc.featureShare'],
    ['allow_api_key', 'uc.featureApi'],
    ['allow_palletization', 'uc.featurePallet'],
    ['allow_industrial_tolerances', 'uc.featureTolerance'],
  ];

  function statCard(label, value, hint) {
    return '<div class="uc-stat"><span class="uc-stat-label">' + esc(label) + '</span>'
      + '<strong class="uc-stat-value">' + esc(num(value)) + '</strong>'
      + (hint ? '<span class="uc-stat-hint">' + esc(hint) + '</span>' : '') + '</div>';
  }

  function featureChip(label, enabled) {
    return '<span class="uc-feature ' + (enabled ? 'is-on' : 'is-off') + '">'
      + icon(enabled ? 'check' : 'close') + '<span>' + esc(label) + '</span></span>';
  }

  function renderPlanFeatures(plan) {
    const safePlan = plan || {};
    return PLAN_FEATURES.map(([key, labelKey]) => featureChip(t(labelKey), Boolean(safePlan[key]))).join('');
  }

  function renderRecentOrders(data) {
    const orders = (data.orders || []).slice(0, 3);
    if (!orders.length) {
      return '<div class="uc-mini-empty">' + esc(t('uc.ordersEmpty')) + '</div>';
    }
    return '<div class="uc-recent-list">' + orders.map((order) => {
      const status = orderStatusMeta(order.status);
      return '<div class="uc-recent-item"><div class="uc-recent-main">'
        + '<span class="uc-recent-title">' + esc(orderItemLabel(data, order)) + '</span>'
        + '<span class="uc-recent-sub">' + esc(formatDateTime(order.created_at)) + '</span></div>'
        + '<div class="uc-recent-side"><strong>' + esc(formatMoney(order.amount, order.currency)) + '</strong>'
        + badge(status.label, status.tone) + '</div></div>';
    }).join('') + '</div>';
  }

  function renderRecentUsage(data) {
    const usage = (data.usage || []).slice(0, 4);
    if (!usage.length) {
      return '<div class="uc-mini-empty">' + esc(t('uc.usageEmpty')) + '</div>';
    }
    return '<div class="uc-recent-list">' + usage.map((entry) => (
      '<div class="uc-recent-item"><div class="uc-recent-main">'
      + '<span class="uc-recent-title">' + esc(usageSourceLabel(entry.source)) + '</span>'
      + '<span class="uc-recent-sub">' + esc(formatDateTime(entry.created_at)) + '</span></div>'
      + '<div class="uc-recent-side"><strong>' + esc(num(entry.sku_count)) + ' SKU</strong></div></div>'
    )).join('') + '</div>';
  }

  function renderOverview(data) {
    const quota = data.quota || {};
    const plan = data.plan || {};
    const stats = data.stats || {};
    const percent = quotaPercent(quota);
    const remaining = quota.monthly_remaining === undefined ? 0 : quota.monthly_remaining;
    const credits = quota.extra_credits === undefined ? 0 : quota.extra_credits;
    const exhausted = percent >= 100 && Number(credits) <= 0;
    return '<div class="uc-hero">'
      + '<div class="uc-hero-main"><span class="uc-eyebrow">' + esc(t('uc.currentPlan')) + '</span>'
      + '<div class="uc-plan-row"><strong class="uc-plan-name">' + esc(planName(plan)) + '</strong>'
      + '<span class="ui-badge ui-badge--primary">' + esc(String(plan.id || 'free').toUpperCase()) + '</span></div>'
      + '<p class="uc-plan-desc">' + esc(t('uc.planDesc', { quota: num(plan.monthly_quota || quota.monthly_quota) })) + '</p>'
      + '<div class="uc-hero-actions">'
      + '<button type="button" class="ui-btn ui-btn--primary ui-btn--md" data-uc-action="billing">'
      + icon('arrow-up-right') + '<span>' + esc(t('uc.upgrade')) + '</span></button>'
      + '<button type="button" class="ui-btn ui-btn--secondary ui-btn--md" data-uc-action="billing" data-uc-focus="credit">'
      + icon('credit-card') + '<span>' + esc(t('uc.buyCredits')) + '</span></button></div></div>'
      + '<div class="uc-quota-card"><div class="uc-quota-head"><span>' + esc(t('uc.quotaTitle')) + '</span>'
      + '<strong class="uc-quota-count">' + esc(num(quota.monthly_used)) + ' / ' + esc(num(quota.monthly_quota)) + '</strong></div>'
      + '<div class="' + progressClass(percent) + '" data-uc-quota-progress><span class="ui-progress-fill" data-uc-quota-fill></span></div>'
      + '<div class="uc-quota-foot"><span>' + esc(t('uc.quotaRemain')) + ' <b>' + esc(num(remaining)) + '</b></span>'
      + '<span>' + esc(t('uc.extraCredits')) + ' <b>' + esc(num(credits)) + '</b></span></div>'
      + (exhausted ? '<div class="uc-alert uc-alert--warning">' + icon('alert') + '<span>' + esc(t('uc.quotaExhausted')) + '</span></div>' : '')
      + '</div></div>'
      + '<div class="uc-stat-grid">'
      + statCard(t('uc.monthlyRemaining'), remaining, t('uc.quotaReset'))
      + statCard(t('uc.extraCredits'), credits, t('uc.creditUnit'))
      + statCard(t('uc.usageThisMonth'), quota.monthly_used)
      + statCard(t('uc.totalSolves'), stats.total_solves, t('uc.totalSkus', { count: num(stats.total_skus) }))
      + '</div>'
      + '<div class="uc-overview-grid"><section class="uc-card">'
      + '<div class="uc-card-head"><h3 class="uc-card-title">' + esc(t('uc.ordersTitle')) + '</h3>'
      + '<button type="button" class="ui-btn ui-btn--ghost ui-btn--sm" data-uc-tab="orders">' + esc(t('uc.viewAll')) + '</button></div>'
      + renderRecentOrders(data) + '</section>'
      + '<section class="uc-card"><div class="uc-card-head"><h3 class="uc-card-title">' + esc(t('uc.usageTitle')) + '</h3>'
      + '<button type="button" class="ui-btn ui-btn--ghost ui-btn--sm" data-uc-tab="usage">' + esc(t('uc.viewAll')) + '</button></div>'
      + renderRecentUsage(data) + '</section></div>';
  }

  function renderPlan(data) {
    const plan = data.plan || {};
    const quota = data.quota || {};
    const catalog = data.plans || [];
    const currentId = plan.id || quota.plan_id || 'free';
    const currency = String((data.user || {}).region || '').toUpperCase() === 'CN' ? 'CNY' : 'USD';
    const cards = catalog.filter((item) => item.id !== 'free').map((item) => {
      const isCurrent = item.id === currentId;
      const price = (item.prices || {})[currency];
      return '<div class="uc-plan-card' + (isCurrent ? ' is-current' : '') + '">'
        + '<div class="uc-plan-card-head"><strong>' + esc(planName(item)) + '</strong>'
        + (isCurrent ? '<span class="ui-badge ui-badge--success">' + esc(t('uc.current')) + '</span>' : '') + '</div>'
        + '<div class="uc-plan-price">' + esc(price === undefined ? '-' : formatMoney(price, currency))
        + ' <span>/ ' + esc(t('uc.perMonth')) + '</span></div>'
        + '<div class="uc-plan-meta">' + esc(t('uc.planDesc', { quota: num(item.monthly_quota) })) + '</div>'
        + '<div class="uc-plan-meta">' + esc(planLimitText(item)) + '</div>'
        + '<button type="button" class="ui-btn ui-btn--secondary ui-btn--sm" data-uc-action="billing">'
        + esc(isCurrent ? t('uc.renew') : t('uc.choosePlan')) + '</button></div>';
    }).join('');
    return '<section class="uc-card"><div class="uc-card-head"><div>'
      + '<h3 class="uc-card-title">' + esc(t('uc.currentPlan')) + '</h3>'
      + '<p class="uc-card-sub">' + esc(t('uc.planDescLong')) + '</p></div>'
      + '<button type="button" class="ui-btn ui-btn--primary ui-btn--sm" data-uc-action="billing">' + esc(t('uc.viewPlans')) + '</button></div>'
      + '<div class="uc-plan-summary"><div><span class="uc-meta-label">' + esc(t('uc.planLabel')) + '</span>'
      + '<strong class="uc-meta-value">' + esc(planName(plan)) + '</strong></div>'
      + '<div><span class="uc-meta-label">' + esc(t('uc.quotaTitle')) + '</span>'
      + '<strong class="uc-meta-value">' + esc(num(quota.monthly_used)) + ' / ' + esc(num(quota.monthly_quota)) + '</strong></div>'
      + '<div><span class="uc-meta-label">' + esc(t('uc.extraCredits')) + '</span>'
      + '<strong class="uc-meta-value">' + esc(num(quota.extra_credits)) + '</strong></div>'
      + '<div><span class="uc-meta-label">' + esc(t('uc.seatsLabel')) + '</span>'
      + '<strong class="uc-meta-value">' + esc(t('uc.seats', { count: num(plan.seats) })) + '</strong></div></div>'
      + '<div class="uc-feature-grid">' + renderPlanFeatures(plan) + '</div></section>'
      + '<section class="uc-card"><div class="uc-card-head"><h3 class="uc-card-title">' + esc(t('uc.creditTitle')) + '</h3></div>'
      + '<p class="uc-card-sub">' + esc(t('uc.creditDesc')) + '</p>'
      + '<div class="uc-credit-row"><strong class="uc-credit-value">' + esc(num(quota.extra_credits)) + '</strong>'
      + '<span class="uc-credit-unit">' + esc(t('uc.creditUnit')) + '</span>'
      + '<button type="button" class="ui-btn ui-btn--secondary ui-btn--md" data-uc-action="billing" data-uc-focus="credit">'
      + esc(t('uc.buyCredits')) + '</button></div></section>'
      + '<section class="uc-card"><div class="uc-card-head"><h3 class="uc-card-title">' + esc(t('uc.planCompare')) + '</h3></div>'
      + '<div class="uc-plan-grid">' + (cards || '<div class="uc-mini-empty">' + esc(t('uc.loadFail')) + '</div>') + '</div></section>';
  }

  function renderOrders(data) {
    const orders = data.orders || [];
    const body = orders.length ? orders.map((order) => {
      const status = orderStatusMeta(order.status);
      return '<tr><td class="uc-mono" title="' + esc(order.order_id) + '">' + esc(order.order_id) + '</td>'
        + '<td>' + esc(orderItemLabel(data, order)) + '</td>'
        + '<td class="is-num">' + esc(formatMoney(order.amount, order.currency)) + '</td>'
        + '<td>' + badge(status.label, status.tone) + '</td>'
        + '<td>' + esc(formatDateTime(order.created_at)) + '</td></tr>';
    }).join('') : '';
    return '<div class="uc-section-head"><div><h3>' + esc(t('uc.ordersTitle')) + '</h3>'
      + '<p>' + esc(t('uc.ordersDesc')) + '</p></div>'
      + '<button type="button" class="ui-btn ui-btn--secondary ui-btn--sm" data-uc-action="refresh">'
      + icon('refresh') + '<span>' + esc(t('uc.refresh')) + '</span></button></div>'
      + (orders.length
        ? '<div class="ui-table-wrap uc-table-wrap"><table class="ui-table"><thead><tr>'
          + '<th>' + esc(t('uc.orderNo')) + '</th><th>' + esc(t('uc.orderItem')) + '</th>'
          + '<th class="is-num">' + esc(t('uc.orderAmount')) + '</th><th>' + esc(t('uc.orderStatus')) + '</th>'
          + '<th>' + esc(t('uc.orderTime')) + '</th></tr></thead><tbody>' + body + '</tbody></table></div>'
        : '<div class="ui-empty"><div class="ui-empty-title">' + esc(t('uc.ordersEmpty')) + '</div>'
          + '<div class="ui-empty-desc">' + esc(t('uc.ordersEmptyDesc')) + '</div>'
          + '<button type="button" class="ui-btn ui-btn--primary ui-btn--sm" data-uc-action="billing">'
          + esc(t('uc.viewPlans')) + '</button></div>');
  }

  function renderUsage(data) {
    const usage = data.usage || [];
    const body = usage.length ? usage.map((entry) => (
      '<tr><td>' + esc(formatDateTime(entry.created_at)) + '</td>'
      + '<td>' + esc(usageSourceLabel(entry.source)) + '</td>'
      + '<td class="is-num">' + esc(num(entry.sku_count)) + '</td>'
      + '<td class="uc-mono">' + esc(entry.algorithm_mode || '-') + '</td></tr>'
    )).join('') : '';
    return '<div class="uc-section-head"><div><h3>' + esc(t('uc.usageTitle')) + '</h3>'
      + '<p>' + esc(t('uc.usageDesc')) + '</p></div>'
      + '<button type="button" class="ui-btn ui-btn--secondary ui-btn--sm" data-uc-action="refresh">'
      + icon('refresh') + '<span>' + esc(t('uc.refresh')) + '</span></button></div>'
      + (usage.length
        ? '<div class="ui-table-wrap uc-table-wrap"><table class="ui-table"><thead><tr>'
          + '<th>' + esc(t('uc.usageTime')) + '</th><th>' + esc(t('uc.usageSource')) + '</th>'
          + '<th class="is-num">' + esc(t('uc.usageSku')) + '</th><th>' + esc(t('uc.usageAlgo')) + '</th>'
          + '</tr></thead><tbody>' + body + '</tbody></table></div>'
        : '<div class="ui-empty"><div class="ui-empty-title">' + esc(t('uc.usageEmpty')) + '</div>'
          + '<div class="ui-empty-desc">' + esc(t('uc.usageEmptyDesc')) + '</div></div>');
  }

  function renderSettings(data) {
    const user = data.user || {};
    const plan = data.plan || {};
    const region = String(user.region || 'CN').toUpperCase();
    const isGlobal = region !== 'CN';
    return '<section class="uc-card"><div class="uc-card-head"><h3 class="uc-card-title">' + esc(t('uc.accountTitle')) + '</h3></div>'
      + '<dl class="uc-detail-list">'
      + '<div><dt>' + esc(t('uc.email')) + '</dt><dd>' + esc(user.email || '-') + '</dd></div>'
      + '<div><dt>' + esc(t('uc.userId')) + '</dt><dd class="uc-mono">' + esc(user.id || '-') + '</dd></div>'
      + '<div><dt>' + esc(t('uc.planLabel')) + '</dt><dd>' + esc(planName(plan)) + '</dd></div>'
      + '<div><dt>' + esc(t('uc.memberSince')) + '</dt><dd>' + esc(formatDate(user.created_at)) + '</dd></div>'
      + '<div><dt>' + esc(t('uc.role')) + '</dt><dd>' + esc(user.role === 'admin' ? t('uc.roleAdmin') : t('uc.roleUser')) + '</dd></div>'
      + '</dl></section>'
      + '<section class="uc-card"><div class="uc-card-head"><div>'
      + '<h3 class="uc-card-title">' + esc(t('uc.settingsTitle')) + '</h3>'
      + '<p class="uc-card-sub">' + esc(t('uc.settingsDesc')) + '</p></div></div>'
      + '<form class="uc-form" id="uc-prefs-form"><div class="uc-form-grid">'
      + '<div class="ui-field"><label class="ui-label" for="uc-region">' + esc(t('uc.region')) + '</label>'
      + '<select class="ui-select" id="uc-region"><option value="cn"' + (isGlobal ? '' : ' selected') + '>' + esc(t('uc.regionCn')) + '</option>'
      + '<option value="global"' + (isGlobal ? ' selected' : '') + '>' + esc(t('uc.regionGlobal')) + '</option></select></div>'
      + '<div class="ui-field"><label class="ui-label" for="uc-locale">' + esc(t('uc.locale')) + '</label>'
      + '<select class="ui-select" id="uc-locale"><option value="zh-CN"' + (user.locale === 'en-US' ? '' : ' selected') + '>简体中文</option>'
      + '<option value="en-US"' + (user.locale === 'en-US' ? ' selected' : '') + '>English</option></select></div>'
      + '<div class="ui-field"><label class="ui-label" for="uc-unit">' + esc(t('uc.unit')) + '</label>'
      + '<select class="ui-select" id="uc-unit"><option value="metric"' + (user.unit_system === 'imperial' ? '' : ' selected') + '>' + esc(t('uc.unitMetric')) + '</option>'
      + '<option value="imperial"' + (user.unit_system === 'imperial' ? ' selected' : '') + '>' + esc(t('uc.unitImperial')) + '</option></select></div>'
      + '</div><div class="uc-form-actions"><button type="submit" class="ui-btn ui-btn--primary ui-btn--md">' + esc(t('uc.save')) + '</button>'
      + '<span class="uc-form-status" id="uc-prefs-status" aria-live="polite"></span></div></form></section>'
      + '<section class="uc-card"><div class="uc-card-head"><div>'
      + '<h3 class="uc-card-title">' + esc(t('uc.securityTitle')) + '</h3>'
      + '<p class="uc-card-sub">' + esc(t('uc.securityDesc')) + '</p></div></div>'
      + '<form class="uc-form" id="uc-password-form"><div class="uc-form-grid">'
      + '<div class="ui-field"><label class="ui-label" for="uc-old-password">' + esc(t('uc.oldPassword')) + '</label>'
      + '<input class="ui-input" type="password" id="uc-old-password" autocomplete="current-password" required></div>'
      + '<div class="ui-field"><label class="ui-label" for="uc-new-password">' + esc(t('uc.newPassword')) + '</label>'
      + '<input class="ui-input" type="password" id="uc-new-password" autocomplete="new-password" minlength="8" required></div>'
      + '<div class="ui-field"><label class="ui-label" for="uc-confirm-password">' + esc(t('uc.confirmPassword')) + '</label>'
      + '<input class="ui-input" type="password" id="uc-confirm-password" autocomplete="new-password" minlength="8" required></div>'
      + '</div><div class="uc-form-actions"><button type="submit" class="ui-btn ui-btn--secondary ui-btn--md">' + esc(t('uc.changePassword')) + '</button>'
      + '<span class="uc-form-status" id="uc-password-status" aria-live="polite"></span></div></form></section>'
      + '<section class="uc-card uc-danger-card"><div class="uc-card-head"><div>'
      + '<h3 class="uc-card-title">' + esc(t('uc.sessionTitle')) + '</h3>'
      + '<p class="uc-card-sub">' + esc(t('uc.sessionDesc')) + '</p></div>'
      + '<button type="button" class="ui-btn ui-btn--danger-subtle ui-btn--sm" data-uc-action="logout">' + esc(t('uc.logout')) + '</button></div></section>';
  }

  function renderTab(tab, data) {
    if (!data) return renderLoading();
    if (tab === 'plan') return renderPlan(data);
    if (tab === 'orders') return renderOrders(data);
    if (tab === 'usage') return renderUsage(data);
    if (tab === 'settings') return renderSettings(data);
    return renderOverview(data);
  }

  function renderLoading() {
    return '<div class="uc-loading"><span class="uc-spinner" aria-hidden="true"></span>'
      + '<span>' + esc(t('uc.loading')) + '</span></div>';
  }

  function renderError(message) {
    return '<div class="uc-error"><div class="uc-alert uc-alert--danger">' + icon('alert')
      + '<span>' + esc(message || t('uc.loadFail')) + '</span></div>'
      + '<button type="button" class="ui-btn ui-btn--primary ui-btn--md" data-uc-action="retry">'
      + esc(t('uc.retry')) + '</button></div>';
  }

  return {
    t, esc, icon, num, formatDate, formatDateTime, formatMoney, quotaPercent, progressClass,
    planName, orderItemLabel, orderStatusMeta, usageSourceLabel, planLimitText,
    renderTab, renderOverview, renderPlan, renderOrders, renderUsage, renderSettings, renderLoading, renderError,
  };
});
