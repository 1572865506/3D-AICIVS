/**
 * rsiIncremental.test.cjs — 练功房看板「增量更新」契约测试
 *
 * 用途：验证 AdminRsiView.update() 只替换内容真正变化的段落，不整页重绘
 *       （整页重绘会导致闪烁、滚动位置丢失、性能折线历史清零）。
 * 输入：无（构造假 DOM 与最小 dashboard payload）。
 * 输出：node:test 断言结果；失败即说明实时刷新退化为整页刷新。
 * 被谁调用：CI / 人工 `node --test frontend/tests/rsiIncremental.test.cjs`。
 */
const test = require('node:test');
const assert = require('node:assert/strict');

const view = require('../src/admin/rsiView.js');

/** 极简假 DOM：按 id 记录写入次数，用于断言"哪些段落被重写"。 */
function makeFakeDom() {
  const nodes = new Map();
  const writes = [];
  const doc = {
    getElementById(id) {
      if (!nodes.has(id)) {
        const node = { id, innerHTML: '', dataset: {}, textContent: '' };
        Object.defineProperty(node, 'innerHTML', {
          get() { return node._html || ''; },
          set(v) { node._html = v; writes.push(id); },
        });
        nodes.set(id, node);
      }
      return nodes.get(id);
    },
    querySelectorAll() { return []; },
    hidden: false,
  };
  global.document = doc;
  return { doc, writes, nodes };
}

function baseDash(overrides) {
  return Object.assign({
    generation_num: 3,
    active_snapshot_id: 'snap-3',
    avg_utilization_pct: 88.4,
    avg_gap_to_ub_pct: 2.1,
    llm_status: { configured: false },
    running_job: null,
    tests: { active: { running: false, status: 'idle' }, runs: [] },
    curve: [{ generation_num: 1, avg_util_pct: 80 }, { generation_num: 2, avg_util_pct: 85 }],
    elites: [],
    generations: [],
    snapshots: [{ snapshot_id: 'snap-3', generation_num: 3, trigger_niche: 'all', avg_util_pct: 88.4, summary: 'ok' }],
    hard_cases: [],
  }, overrides || {});
}

test('相同数据重复 update 不产生任何 DOM 写入（避免无意义重绘）', () => {
  const { writes } = makeFakeDom();
  const dash = baseDash();
  const html = view.render(dash);
  assert.ok(html.includes('id="rsi-kpi-slot"'), 'render 必须输出各段落 slot 以便后续增量更新');
  assert.ok(html.includes('id="rsi-snap-slot"'), 'render 必须输出快照 slot');
  const afterRender = writes.length;

  const res1 = view.update(dash);
  assert.equal(res1.changed, 0, '数据未变时 changed 必须为 0');
  assert.equal(writes.length, afterRender, '数据未变时不得写 DOM');

  view.update(baseDash());
  assert.equal(writes.length, afterRender, '重复 update 不得写 DOM');
});

test('仅作业横幅变化时只重写作业 slot', () => {
  const { writes } = makeFakeDom();
  view.render(baseDash());
  const before = writes.length;

  const running = baseDash({
    running_job: { job_id: 'job-9', job_type: 'tune', message: '迭代 2/4', progress_pct: 50 },
  });
  const res = view.update(running);

  assert.equal(res.changed, 1, '只有作业横幅应发生变化');
  assert.equal(writes.length, before + 1, '只允许一次 DOM 写入');
  assert.equal(writes[writes.length - 1], 'rsi-job-slot', '写入目标必须是作业 slot');
});

test('快照表变化只重写快照 slot，性能面板不被触碰', () => {
  const { writes } = makeFakeDom();
  view.render(baseDash());
  const before = writes.length;

  const moreSnaps = baseDash({
    snapshots: [
      { snapshot_id: 'snap-4', generation_num: 4, trigger_niche: 'all', avg_util_pct: 89.1, summary: 'promoted' },
      { snapshot_id: 'snap-3', generation_num: 3, trigger_niche: 'all', avg_util_pct: 88.4, summary: 'ok' },
    ],
  });
  view.update(moreSnaps);

  const newWrites = writes.slice(before);
  assert.deepEqual(newWrites, ['rsi-snap-slot'], '只应重写快照 slot');
  assert.ok(!newWrites.includes('rsi-perf-panel'), '性能面板不得被重绘（否则折线历史清零）');
});

test('update 在页面结构缺失时报告 missing 而不是抛错', () => {
  makeFakeDom();
  const dash = baseDash();
  view.render(dash);
  // 模拟用户切走视图后 DOM 已被清空
  global.document.getElementById = () => null;
  const res = view.update(baseDash({ generation_num: 99 }));
  assert.ok(res.missing > 0, '缺少容器时应计入 missing');
  assert.equal(res.changed, 0, '无容器时不应声称已更新');
});

test('buildSections 覆盖看板全部段落', () => {
  makeFakeDom();
  const s = view.buildSections(baseDash());
  ['kpi', 'controls', 'job', 'tests', 'curve', 'team', 'snap', 'gen', 'hard'].forEach((key) => {
    assert.ok(key in s, '缺少段落: ' + key);
    assert.equal(typeof s[key], 'string', '段落必须为字符串: ' + key);
  });
});
