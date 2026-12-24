/**
 * userCenterShell.js — 用户中心模态外壳模板（侧栏、标签导航与内容容器）
 *
 * 用途：集中维护用户中心弹窗骨架 HTML，避免主逻辑与模板字符串混杂；
 *       标签顺序由 TABS 单一来源导出，供 userCenter.js 复用。
 *
 * 导出：UMD 挂载 window.UserCenterShell（同时支持 CommonJS module.exports）。
 * 被谁调用：frontend/src/userCenter.js。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.UserCenterShell = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const F = root.UserCenterFormat
    || (typeof require === 'function' ? require('./userCenterFormat.js') : {});
  const { t, esc, icon } = F;
  const TABS = ['overview', 'plan', 'orders', 'usage', 'settings'];
  const TAB_ICONS = {
    overview: 'layers', plan: 'shield', orders: 'receipt', usage: 'activity', settings: 'settings',
  };

  function render(tab) {
    const active = TABS.indexOf(tab) >= 0 ? tab : 'overview';
    const tabs = TABS.map((name) => (
      '<button type="button" class="uc-nav-item' + (active === name ? ' is-active' : '')
      + '" data-uc-tab="' + name + '" role="tab" aria-selected="' + (active === name) + '">'
      + icon(TAB_ICONS[name]) + '<span>' + esc(t('uc.tab.' + name)) + '</span></button>'
    )).join('');
    return '<div class="ui-modal ui-modal--xl uc-modal" role="dialog" aria-modal="true" '
      + 'aria-labelledby="uc-title" tabindex="-1"><div class="ui-modal-body uc-shell">'
      + '<aside class="uc-sidebar"><div class="uc-profile">'
      + '<span class="uc-avatar" id="uc-avatar">U</span><div class="uc-profile-meta">'
      + '<span class="uc-profile-email" id="uc-email">-</span>'
      + '<span class="uc-profile-plan" id="uc-plan-chip">-</span></div></div>'
      + '<nav class="uc-nav" role="tablist" aria-label="' + esc(t('uc.navLabel')) + '">' + tabs + '</nav>'
      + '<div class="uc-side-foot">'
      + '<a class="uc-side-link" id="uc-admin" href="/admin.html" target="_blank" rel="noopener" hidden>'
      + icon('shield') + '<span>' + esc(t('uc.admin')) + '</span></a>'
      + '<button type="button" class="uc-side-link" data-uc-action="logout">' + icon('lock')
      + '<span>' + esc(t('uc.logout')) + '</span></button></div></aside>'
      + '<section class="uc-main"><header class="uc-main-head"><div class="uc-heading">'
      + '<h2 class="uc-title" id="uc-title">' + esc(t('uc.title')) + '</h2>'
      + '<p class="uc-subtitle">' + esc(t('uc.subtitle')) + '</p></div>'
      + '<div class="uc-head-actions">'
      + '<button type="button" class="ui-btn ui-btn--ghost ui-btn--icon" id="uc-refresh" title="' + esc(t('uc.refresh')) + '" aria-label="' + esc(t('uc.refresh')) + '">' + icon('refresh') + '</button>'
      + '<button type="button" class="ui-btn ui-btn--ghost ui-btn--icon" id="uc-close" title="' + esc(t('uc.close')) + '" aria-label="' + esc(t('uc.close')) + '">' + icon('close') + '</button>'
      + '</div></header><div class="uc-content" id="uc-content" role="tabpanel"></div></section>'
      + '</div></div>';
  }

  function currentLocale() {
    return root.I18N && typeof root.I18N.getLocale === 'function' ? root.I18N.getLocale() : 'zh-CN';
  }

  function trapFocus(event, container, activeElement) {
    if (!container) return;
    const nodes = Array.from(container.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )).filter((node) => node.offsetParent !== null);
    if (!nodes.length) return;
    const first = nodes[0];
    const last = nodes[nodes.length - 1];
    if (event.shiftKey && activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && activeElement === last) { event.preventDefault(); first.focus(); }
  }

  return { TABS, render, currentLocale, trapFocus };
});
