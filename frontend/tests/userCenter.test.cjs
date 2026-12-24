/**
 * userCenter.test.cjs — 用户中心渲染与接线契约测试
 *
 * 用途：验证用户中心纯渲染函数、账单元数据格式、弹窗外壳标签，
 *       以及 saasClient / index.html / 后端的接线不被回退。
 * 输入：无（构造最小账户 payload）。
 * 输出：node:test 断言结果；失败即说明用户中心界面或接口契约被破坏。
 * 被谁调用：CI / 人工 `node --test frontend/tests/userCenter.test.cjs`。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

require('../src/i18n.js');
const Format = require('../src/userCenterFormat.js');
const Panels = require('../src/userCenterPanels.js');
const Shell = require('../src/userCenterShell.js');
const UserCenter = require('../src/userCenter.js');

const SAMPLE = {
  user: {
    id: 'usr_demo123', email: 'alice@example.com', region: 'CN', locale: 'zh-CN',
    unit_system: 'metric', role: 'user', created_at: '2026-01-02T03:04:05Z',
  },
  quota: {
    plan_id: 'free', month_key: '2026-12', monthly_quota: 10, monthly_used: 3,
    monthly_remaining: 7, extra_credits: 2, total_remaining: 9,
  },
  plan: {
    id: 'free', name: { 'zh-CN': '免费版', 'en-US': 'Free' }, monthly_quota: 10,
    max_skus: 15, seats: 1, allow_export: false, allow_share_link: false, watermark: true,
  },
  plans: [
    { id: 'free', name: { 'zh-CN': '免费版' }, monthly_quota: 10, max_skus: 15, prices: { CNY: 0, USD: 0 } },
    { id: 'pro', name: { 'zh-CN': '专业版' }, monthly_quota: 200, max_skus: null, prices: { CNY: 249, USD: 49 } },
  ],
  credit_packs: [
    { id: 'pack_30', name: { 'zh-CN': '30次加油包' }, credits: 30, prices: { CNY: 99, USD: 15 } },
  ],
  orders: [{
    order_id: 'ord_demo123', item_type: 'plan', item_id: 'pro', currency: 'CNY',
    amount: 249, status: 'paid', created_at: '2026-12-01T02:03:04Z',
  }],
  usage: [{
    id: 1, month_key: '2026-12', delta: 1, source: 'monthly_plan', sku_count: 5,
    algorithm_mode: 'unified', created_at: '2026-12-02T03:04:05Z',
  }],
  stats: {
    member_since: '2026-01-02T03:04:05Z', total_orders: 1, paid_orders: 1,
    pending_orders: 0, total_solves: 5, monthly_solves: 3, total_skus: 20,
  },
};

test('格式化工具：配额百分比、进度语义色与套餐名', () => {
  assert.equal(Format.quotaPercent({ monthly_quota: 10, monthly_used: 3 }), 30);
  assert.equal(Format.quotaPercent({ monthly_quota: 0, monthly_used: 2 }), 100);
  assert.equal(Format.progressClass(100), 'ui-progress ui-progress--danger');
  assert.equal(Format.progressClass(85), 'ui-progress ui-progress--warning');
  assert.equal(Format.planName({ name: { 'zh-CN': '专业版' } }), '专业版');
  assert.equal(Format.accountInitial({ email: 'alice@example.com' }), 'A');
  assert.equal(Format.planLimitText({ max_skus: null }), 'SKU 不限');
});

test('概览面板展示套餐、配额进度与快捷操作', () => {
  const html = Panels.renderOverview(SAMPLE);
  assert.match(html, /免费版/);
  assert.match(html, /3 \/ 10/);
  assert.match(html, /本月算柜配额/);
  assert.match(html, /data-uc-quota-fill/);
  assert.match(html, /data-uc-action="billing"/);
  assert.doesNotMatch(html, /undefined|NaN/);
});

test('订单面板展示订单号、商品、金额与支付状态', () => {
  const html = Panels.renderOrders(SAMPLE);
  assert.match(html, /ord_demo123/);
  assert.match(html, /专业版/);
  assert.match(html, /已支付/);
  assert.match(html, /data-uc-action="refresh"/);
  assert.doesNotMatch(html, /undefined|NaN/);
});

test('用量面板展示扣减来源、SKU 数与算法模式', () => {
  const html = Panels.renderUsage(SAMPLE);
  assert.match(html, /套餐额度/);
  assert.match(html, /unified/);
  assert.match(html, />5</);
  assert.match(html, /本月算柜配额|用量明细/);
});

test('设置面板包含偏好与改密表单，并展示账户信息', () => {
  const html = Panels.renderSettings(SAMPLE);
  assert.match(html, /alice@example\.com/);
  assert.match(html, /usr_demo123/);
  assert.match(html, /id="uc-prefs-form"/);
  assert.match(html, /id="uc-password-form"/);
  assert.match(html, /minlength="8"/);
  assert.match(html, /id="uc-region"/);
  assert.match(html, /id="uc-unit"/);
});

test('弹窗外壳包含 5 个标签页与无障碍对话框语义', () => {
  const html = Shell.render('overview');
  assert.match(html, /role="dialog"/);
  assert.match(html, /aria-modal="true"/);
  assert.match(html, /id="uc-content"/);
  assert.equal((html.match(/data-uc-tab=/g) || []).length, 5);
  assert.match(html, /data-uc-tab="orders"/);
  assert.deepEqual(Shell.TABS, ['overview', 'plan', 'orders', 'usage', 'settings']);
});

test('未登录时打开用户中心回退到登录弹窗', () => {
  let opened = 0;
  globalThis.SaasClient = {
    getToken: () => '',
    openAuthModal: () => { opened += 1; },
  };
  try {
    assert.equal(UserCenter.open(), false);
    assert.equal(opened, 1);
  } finally {
    delete globalThis.SaasClient;
  }
});

test('index 与 saasClient 已接入用户中心，账户接口契约不变', () => {
  const root = path.join(__dirname, '..', '..');
  const index = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
  assert.match(index, /\/frontend\/src\/design\/user-center\.css/);
  assert.match(index, /\/frontend\/src\/design\/user-center-overview\.css/);
  assert.match(index, /\/frontend\/src\/design\/user-center-account\.css/);
  ['userCenterFormat.js', 'userCenterPanels.js', 'userCenterShell.js', 'userCenter.js']
    .forEach((file) => assert.match(index, new RegExp('/frontend/src/' + file.replace('.', '\\.'))));

  const saas = fs.readFileSync(path.join(root, 'frontend', 'src', 'saasClient.js'), 'utf8');
  assert.match(saas, /openUserCenter/);
  assert.match(saas, /state\.token \? openUserCenter\(\) : openAuthModal\('login'\)/);
  assert.match(saas, /getQuota: \(\) => state\.quota/);

  const center = fs.readFileSync(path.join(root, 'frontend', 'src', 'userCenter.js'), 'utf8');
  assert.match(center, /\/api\/v1\/account\/overview/);
  assert.match(center, /\/api\/v1\/account\/password/);
  assert.match(center, /\/api\/v1\/auth\/me/);
});
