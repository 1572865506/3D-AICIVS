/**
 * rsiPerfAxis.test.cjs — 实时算力走势坐标字号回归测试
 *
 * 用途：锁定「算力与测试」实时算力走势图的坐标文本使用 9 号 SVG 字号，
 *       避免样式表再次以 12px 覆盖导致坐标文字过大。
 * 输入：无。
 * 输出：node:test 断言结果。
 * 被谁调用：CI / 人工 `node --test frontend/tests/rsiPerfAxis.test.cjs`。
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const perf = require('../src/admin/rsiPerf.js');

test('实时算力走势的 6 个坐标文本统一使用 9 号 SVG 字号', () => {
  const html = perf.renderCard();
  const axes = html.match(/class="rsi-spark-axis"[^>]*font-size="9"/g) || [];
  assert.equal(axes.length, 6, '应包含 3 个 Y 轴刻度 + 3 个 X 轴刻度');
});

test('样式表不再用固定 font-size 覆盖坐标字号', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'src', 'admin', 'admin.css'), 'utf8');
  const rule = css.match(/\.rsi-spark-axis\s*\{[^}]*\}/);
  assert.ok(rule, '缺少 .rsi-spark-axis 规则');
  assert.doesNotMatch(rule[0], /font-size\s*:/, '坐标字号应由 SVG font-size 属性控制');
});
