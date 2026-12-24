/**
 * rsiHealthLayer.test.cjs — 进化告警位置与练功房层级契约测试
 *
 * 用途：锁定告警挂在实时进度条下方（而非独立面板），并防止卡片 / 覆盖层 z-index 回退。
 * 输入：无。
 * 输出：node:test 断言结果。
 * 被谁调用：CI / 人工 `node --test frontend/tests/rsiHealthLayer.test.cjs`。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const view = require('../src/admin/rsiView.js');

test('进化告警内联渲染到实时条下方，且无独立 health 面板', () => {
  const html = view.renderHealthInline({
    status: 'warn',
    alerts: [{ code: 'PHASE_NO_GATE_ENTRY', level: 'warn', message: 'distill 长期未进入门禁' }],
  });
  assert.match(html, /进化告警/);
  assert.match(html, /PHASE_NO_GATE_ENTRY/);
  assert.match(html, /distill 长期未进入门禁/);
  assert.equal(view.renderHealthInline({ alerts: [] }), '');

  const rsiView = fs.readFileSync(path.join(__dirname, '..', 'src', 'admin', 'rsiView.js'), 'utf8');
  assert.doesNotMatch(rsiView, /rsi-health-slot/);
  assert.match(rsiView, /renderHealthInline/);

  const wb = fs.readFileSync(path.join(__dirname, '..', 'src', 'admin', 'rsiWorkbench.js'), 'utf8');
  assert.match(wb, /rsi-wb__live-stack/);
  assert.match(wb, /wb-health-slot/);
  assert.match(wb, /patchHealth/);
  const strip = wb.slice(wb.indexOf('function liveStrip'), wb.indexOf('function cardData'));
  assert.ok(strip.indexOf('rsi-wb__live') < strip.indexOf('wb-health-slot'), '告警 slot 必须在实时条之后');
});

test('练功房层级表固定：卡片 1 / 板块 2 / 遮罩 90 / 抽屉 91', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'src', 'admin', 'workbench.css'), 'utf8');
  assert.match(css, /--wb-z-card:\s*1;/);
  assert.match(css, /--wb-z-layer:\s*2;/);
  assert.match(css, /--wb-z-mask:\s*90;/);
  assert.match(css, /--wb-z-drawer:\s*91;/);
  assert.match(css, /\.rsi-wb__health\s*\{[^}]*z-index:\s*var\(--wb-z-layer\)/s);
  assert.match(css, /\.rsi-wb__live-stack\s*\{[^}]*z-index:\s*var\(--wb-z-layer\)/s);
});
