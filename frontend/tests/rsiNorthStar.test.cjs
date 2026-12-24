/**
 * rsiNorthStar.test.cjs — 练功房北极星看板渲染与接口接线契约测试
 *
 * 用途：验证看板裁决/KPI/双口径/分组/真实订单/历史渲染，以及 admin.html、
 *       AdminApi、rsiWorkbench 标签页的接线不被回退。
 * 输入：无（构造紧凑报告 payload）。
 * 输出：node:test 断言结果。
 * 被谁调用：CI / 人工 `node --test frontend/tests/rsiNorthStar.test.cjs`。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const NS = require('../src/admin/rsiNorthStar.js');

function metric(delta, ci, p) {
  return { delta, ci, p, wins: 6, ties: 1, losses: 3, significant: ci[0] > 0 || ci[1] < 0,
    direction: delta > 0 ? 'positive' : 'negative' };
}

function block(cases) {
  const seed = { util: metric(2.5, [0.4, 4.8], 0.01), gap: metric(-2.5, [-4.8, -0.4], 0.01),
    rigid: metric(1.2, [0.1, 2.1], 0.02) };
  const legacy = { util: metric(12, [8, 16], 0.0001), gap: metric(-12, [-16, -8], 0.0001),
    rigid: metric(3, [1, 5], 0.01) };
  return { cases, vs_seed: seed, vs_legacy: legacy, champion_invalid: 0, champion_hard: 0, champion_zero: 0 };
}

function payload() {
  return {
    report: {
      file: '2026-12-13.json', date: '2026-12-13', generated_at: '2026-12-13T00:00:00Z',
      cases: 10, fixed: 10, rotating: 0,
      budgets: { train_steps: 1000, prod_steps: 900, prod_budget_s: 3 },
      red_flags: [],
      summary: {
        train: { overall: block(10), profiles: { glass_panel: block(4) }, niches: { dense_thin_panel: block(6) } },
        prod: { overall: block(10), profiles: { glass_panel: block(4) }, niches: { dense_thin_panel: block(6) } },
      },
      real_holdout: { cases: 4, overall: block(4) },
      verdict: { status: 'win', title: '冠军显著优于种子', detail: '训练与生产口径均显著。' },
    },
    history: [
      { file: '2026-12-13.json', date: '2026-12-13', generated_at: '2026-12-13T00:00:00Z', cases: 10, latest: true },
      { file: '2026-12-12.json', date: '2026-12-12', generated_at: '2026-12-12T00:00:00Z', cases: 10, latest: false },
    ],
  };
}

test('完整看板渲染裁决、双口径、分组、真实订单与历史', () => {
  const html = NS.render({ loading: false, error: null, data: payload() });
  ['北极星评测报告', '冠军显著优于种子', '双口径总览', '画像拆解', '场景拆解',
    '真实订单 real_holdout', '报告历史', 'data-wb-refresh'].forEach((needle) => {
    assert.ok(html.includes(needle), '缺少: ' + needle);
  });
  assert.ok(html.includes('玻璃板材'));
  assert.ok(html.includes('高比例薄片'));
  assert.ok(!/undefined|NaN/.test(html));
});

test('加载中、错误与空报告都有稳定状态', () => {
  assert.ok(NS.render({ loading: true, data: null }).includes('正在加载北极星报告'));
  assert.ok(NS.render({ error: '接口超时' }).includes('北极星报告加载失败'));
  assert.ok(NS.render({ data: { report: null, message: '暂无北极星报告' } }).includes('暂无北极星报告'));
});

test('admin 页面、API 客户端和练功房标签页已接线', () => {
  const root = path.join(__dirname, '..', '..');
  const admin = fs.readFileSync(path.join(root, 'admin.html'), 'utf8');
  assert.match(admin, /\/frontend\/src\/admin\/northstar\.css/);
  assert.match(admin, /\/frontend\/src\/admin\/northstar-tables\.css/);
  assert.match(admin, /\/frontend\/src\/admin\/rsiNorthStar\.js/);

  const api = fs.readFileSync(path.join(root, 'frontend', 'src', 'admin', 'api.js'), 'utf8');
  assert.match(api, /rsiNorthStar:\s*\(\)\s*=>\s*admin\('\/rsi\/north_star'\)/);

  const wb = fs.readFileSync(path.join(root, 'frontend', 'src', 'admin', 'rsiWorkbench.js'), 'utf8');
  assert.match(wb, /northstar:北极星/);
  assert.match(wb, /api\.rsiNorthStar\(\)/);
  assert.match(wb, /state\.tab === 'northstar'/);
});
