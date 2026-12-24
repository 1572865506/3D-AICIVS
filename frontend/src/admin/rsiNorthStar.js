/**
 * rsiNorthStar.js — 练功房「北极星报告」看板渲染器
 *
 * 用途：
 * - 将 /api/v1/admin/rsi/north_star 返回的紧凑报告渲染为裁决、KPI、
 *   双口径总览、画像/场景拆解、真实订单子集与历史报告列表；
 * - 纯字符串渲染，不持有 DOM，便于节点测试直接断言。
 *
 * 导出：UMD 挂载 window.AdminRsiNorthStar（同时支持 CommonJS module.exports）。
 * 被谁调用：frontend/src/admin/rsiWorkbench.js 与前端契约测试。
 */
(function (root, factory) {
  const mod = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = mod;
  if (root) root.AdminRsiNorthStar = mod;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const PROFILE_ZH = {
    building_materials: '建材', consumer_goods: '消费品', ecommerce_parcels: '电商包裹',
    furniture_flatpack: '家具平板', glass_panel: '玻璃板材', home_appliance: '家电',
    industrial_equipment: '工业设备', retail_replenishment: '零售补货',
  };
  const NICHE_ZH = {
    dense_thin_panel: '高比例薄片', door_thin_seal: '薄板封门', fragile_top_cap: '易碎/压底',
    high_hetero_mixed: '杂货混装', multistop_lifo: '多站 LIFO', unknown: '未知场景',
  };

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function num(v, digits) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(digits == null ? 2 : digits) : '—';
  }

  function signed(v, digits) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '—';
    return (n >= 0 ? '+' : '') + n.toFixed(digits == null ? 2 : digits);
  }

  function ciText(metric) {
    const ci = (metric && metric.ci) || [];
    if (ci.length < 2 || ci[0] == null || ci[1] == null) return 'CI —';
    return 'CI ' + signed(ci[0]) + ' ~ ' + signed(ci[1]);
  }

  function pText(p) {
    if (p == null || !Number.isFinite(Number(p))) return 'p —';
    return Number(p) < 0.0001 ? 'p <0.0001' : 'p ' + Number(p).toFixed(4);
  }

  function metricTone(metric, higherBetter) {
    if (!metric || !metric.significant) return 'is-flat';
    const good = higherBetter ? Number(metric.delta) > 0 : Number(metric.delta) < 0;
    return good ? 'is-good' : 'is-bad';
  }

  function deltaCell(metric, higherBetter) {
    const m = metric || {};
    const tone = metricTone(m, higherBetter);
    return '<span class="rsi-ns-delta ' + tone + '">' + signed(m.delta) + 'pp</span>' +
      '<span class="rsi-ns-ci">' + esc(ciText(m)) + '</span>';
  }

  function statusChip(metric, higherBetter) {
    if (!metric || !metric.significant) return '<span class="rsi-ns-chip">未达显著</span>';
    const good = higherBetter ? Number(metric.delta) > 0 : Number(metric.delta) < 0;
    return '<span class="rsi-ns-chip ' + (good ? 'is-good' : 'is-bad') + '">' +
      (good ? '显著改善' : '显著退化') + '</span>';
  }

  function fmtTime(value) {
    if (!value) return '—';
    return String(value).replace('T', ' ').replace(/\.\d+Z?$/, '').replace(/Z$/, ' UTC');
  }

  function kpiCard(label, metric, higherBetter, note) {
    const m = metric || {};
    const tone = metricTone(m, higherBetter);
    return '<div class="rsi-ns-kpi ' + tone + '">' +
      '<span class="rsi-ns-kpi-label">' + esc(label) + '</span>' +
      '<strong class="rsi-ns-kpi-value">' + signed(m.delta) + '<small>pp</small></strong>' +
      '<span class="rsi-ns-kpi-ci">' + esc(ciText(m)) + ' · ' + esc(pText(m.p)) + '</span>' +
      '<span class="rsi-ns-kpi-foot">W/T/L ' + esc(m.wins) + '/' + esc(m.ties) + '/' + esc(m.losses) +
      (note ? ' · ' + esc(note) : '') + '</span></div>';
  }

  function overallTable(report) {
    const rows = ['train', 'prod'].map((budget) => {
      const b = (report.summary[budget] || {}).overall || {};
      const seed = b.vs_seed || {};
      const legacy = b.vs_legacy || {};
      return '<tr><td><b>' + (budget === 'train' ? '训练口径' : '生产口径') + '</b></td>' +
        '<td>' + deltaCell(seed.util, true) + statusChip(seed.util, true) + '</td>' +
        '<td>' + deltaCell(seed.gap, false) + '</td>' +
        '<td>' + deltaCell(seed.rigid, true) + '</td>' +
        '<td>' + deltaCell(legacy.util, true) + '</td>' +
        '<td>' + deltaCell(legacy.gap, false) + '</td>' +
        '<td class="rsi-ns-mono">' + esc(b.champion_invalid) + ' / ' + esc(b.champion_hard) + ' / ' + esc(b.champion_zero) + '</td></tr>';
    }).join('');
    return '<section class="rsi-ns-card"><div class="rsi-ns-card-head"><div>' +
      '<h3>双口径总览</h3><p>Δ 为冠军减基线；gap 越低越好，util / rigid 越高越好。</p></div></div>' +
      '<div class="rsi-ns-table-wrap"><table class="rsi-ns-table"><thead><tr>' +
      '<th>口径</th><th>vs seed Δutil</th><th>vs seed Δgap</th><th>vs seed Δrigid</th>' +
      '<th>vs legacy Δutil</th><th>vs legacy Δgap</th><th>无效 / 硬违规 / 零装箱</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div></section>';
  }

  function groupTable(title, groupKey, report) {
    const summary = report.summary || {};
    const train = ((summary.train || {})[groupKey]) || {};
    const prod = ((summary.prod || {})[groupKey]) || {};
    const labels = groupKey === 'profiles' ? PROFILE_ZH : NICHE_ZH;
    const keys = Array.from(new Set(Object.keys(train).concat(Object.keys(prod)))).filter((key) => {
      const cases = Number((train[key] || {}).cases || (prod[key] || {}).cases || 0);
      return cases > 0;
    });
    keys.sort((a, b) => {
      const ca = Number((train[a] || prod[a] || {}).cases || 0);
      const cb = Number((train[b] || prod[b] || {}).cases || 0);
      return cb - ca || a.localeCompare(b);
    });
    const rows = keys.map((key) => {
      const tr = (train[key] || {}).vs_seed || {};
      const pr = (prod[key] || {}).vs_seed || {};
      const cases = Number((train[key] || {}).cases || (prod[key] || {}).cases || 0);
      return '<tr><td>' + esc(labels[key] || key) + '</td><td class="rsi-ns-mono">' + cases + '</td>' +
        '<td>' + deltaCell(tr.util, true) + '</td>' +
        '<td>' + deltaCell(pr.util, true) + '</td>' +
        '<td>' + esc(pText(pr.util && pr.util.p)) + '</td></tr>';
    }).join('');
    return '<section class="rsi-ns-card"><div class="rsi-ns-card-head"><div><h3>' + esc(title) + '</h3>' +
      '<p>训练 / 生产口径的 Δutil 对齐；样本为该分组题量。</p></div></div>' +
      '<div class="rsi-ns-table-wrap"><table class="rsi-ns-table"><thead><tr>' +
      '<th>分组</th><th>样本</th><th>训练 Δutil</th><th>生产 Δutil</th><th>生产显著性</th>' +
      '</tr></thead><tbody>' + (rows || '<tr><td colspan="5" class="rsi-ns-empty">暂无分组数据</td></tr>') +
      '</tbody></table></div></section>';
  }

  function holdoutCard(report) {
    const holdout = report.real_holdout;
    if (!holdout || !holdout.cases) {
      return '<section class="rsi-ns-card"><div class="rsi-ns-card-head"><div><h3>真实订单 real_holdout</h3>' +
        '<p>只读真实订单子集，永不参与训练和门禁。</p></div></div>' +
        '<div class="rsi-ns-empty">最新报告未包含真实订单子集。</div></section>';
    }
    const b = holdout.overall || {};
    return '<section class="rsi-ns-card"><div class="rsi-ns-card-head"><div><h3>真实订单 real_holdout</h3>' +
      '<p>' + esc(holdout.cases) + ' 题 · 只读真实订单子集，永不参与训练和门禁。</p></div>' +
      '<span class="rsi-ns-chip">只读</span></div>' +
      '<div class="rsi-ns-holdout">' +
      '<div><span>vs seed Δutil</span><strong>' + signed((b.vs_seed || {}).util && (b.vs_seed || {}).util.delta) + 'pp</strong>' +
      '<small>' + esc(ciText((b.vs_seed || {}).util)) + '</small></div>' +
      '<div><span>vs legacy Δutil</span><strong>' + signed((b.vs_legacy || {}).util && (b.vs_legacy || {}).util.delta) + 'pp</strong>' +
      '<small>' + esc(ciText((b.vs_legacy || {}).util)) + '</small></div>' +
      '<div><span>硬违规 / 无效</span><strong>' + esc((b.champion_hard || 0)) + ' / ' + esc((b.champion_invalid || 0)) + '</strong>' +
      '<small>0 违规是晋升前提</small></div></div></section>';
  }

  function historyCard(history) {
    const items = (history || []).map((item) => (
      '<div class="rsi-ns-history-row"><span class="rsi-ns-history-date">' + esc(item.date) + '</span>' +
      '<span class="rsi-ns-history-meta">' + esc(item.cases) + ' 题 · ' + esc(fmtTime(item.generated_at)) + '</span>' +
      (item.latest ? '<span class="rsi-ns-chip is-live">最新</span>' : '') +
      '<span class="rsi-ns-history-file">' + esc(item.file) + '</span></div>'
    )).join('');
    return '<section class="rsi-ns-card"><div class="rsi-ns-card-head"><div><h3>报告历史</h3>' +
      '<p>按生成时间倒序；看板默认读取最新一份。</p></div></div>' +
      '<div class="rsi-ns-history">' + (items || '<div class="rsi-ns-empty">暂无历史报告</div>') + '</div></section>';
  }

  function redFlagCard(flags) {
    if (!flags || !flags.length) return '';
    const items = flags.map((flag) => '<li>' + esc(typeof flag === 'string' ? flag : JSON.stringify(flag)) + '</li>').join('');
    return '<div class="rsi-ns-redflags"><strong>红旗项</strong><ul>' + items + '</ul></div>';
  }

  function render(state) {
    const s = state || {};
    if (s.loading && !s.data) {
      return '<section class="rsi-ns rsi-ns--loading"><div class="rsi-ns-spinner"></div>' +
        '<b>正在加载北极星报告…</b><span>读取最新报告与历史列表</span></section>';
    }
    if (s.error) {
      return '<section class="rsi-ns rsi-ns--error"><div class="rsi-ns-error-icon">!</div>' +
        '<b>北极星报告加载失败</b><span>' + esc(s.error) + '</span>' +
        '<button type="button" class="rsi-ns-btn" data-wb-refresh="1">重试</button></section>';
    }
    const data = s.data || {};
    const report = data.report;
    if (!report) {
      return '<section class="rsi-ns rsi-ns--empty"><b>暂无北极星报告</b>' +
        '<span>' + esc(data.message || '请先运行 scripts/rsi_north_star.py 生成报告。') + '</span></section>';
    }
    const verdict = report.verdict || {};
    const summary = report.summary || {};
    const seedTrain = ((summary.train || {}).overall || {}).vs_seed || {};
    const seedProd = ((summary.prod || {}).overall || {}).vs_seed || {};
    const legacyTrain = ((summary.train || {}).overall || {}).vs_legacy || {};
    const holdoutSeed = (((report.real_holdout || {}).overall || {}).vs_seed) || {};
    const status = verdict.status || 'inconclusive';
    const budgets = report.budgets || {};
    return '<section class="rsi-ns" id="rsi-ns-panel">' +
      '<header class="rsi-ns-head"><div><span class="rsi-ns-kicker">NORTH STAR / 北极星</span>' +
      '<h2>北极星评测报告</h2><p>冠军 vs Gen-0 种子 vs 老单体 · 训练与生产双口径 · 真实订单只读子集</p></div>' +
      '<div class="rsi-ns-head-right"><span class="rsi-ns-stamp">' + esc(report.date) + ' · ' + esc(fmtTime(report.generated_at)) + '</span>' +
      '<button type="button" class="rsi-ns-btn" data-wb-refresh="1">' + (s.loading ? '刷新中…' : '刷新') + '</button></div></header>' +
      '<div class="rsi-ns-verdict is-' + esc(status) + '">' +
      '<div><span class="rsi-ns-kicker">GO / NO-GO</span><strong>' + esc(verdict.title || '待裁决') + '</strong>' +
      '<p>' + esc(verdict.detail || '') + '</p></div>' +
      '<div class="rsi-ns-verdict-meta"><span>题量 <b>' + esc(report.cases) + '</b></span>' +
      '<span>固定 <b>' + esc(report.fixed) + '</b></span><span>轮换 <b>' + esc(report.rotating) + '</b></span>' +
      '<span>训练步数 <b>' + esc(budgets.train_steps || '—') + '</b></span>' +
      '<span>生产步数 <b>' + esc(budgets.prod_steps || '—') + '</b></span>' +
      '<span>生产预算 <b>' + esc(budgets.prod_budget_s || '—') + 's</b></span></div></div>' +
      redFlagCard(report.red_flags) +
      '<div class="rsi-ns-kpi-grid">' +
      kpiCard('训练口径 vs seed', seedTrain.util, true, 'Δutil') +
      kpiCard('生产口径 vs seed', seedProd.util, true, 'Δutil') +
      kpiCard('真实订单 vs seed', holdoutSeed.util, true, 'real_holdout') +
      kpiCard('训练口径 vs legacy', legacyTrain.util, true, 'Δutil') +
      '</div>' + overallTable(report) +
      '<div class="rsi-ns-grid2">' + groupTable('画像拆解', 'profiles', report) +
      groupTable('场景拆解', 'niches', report) + '</div>' +
      holdoutCard(report) + historyCard(data.history) +
      '</section>';
  }

  return { render: render, esc: esc, _format: { signed: signed, ciText: ciText, pText: pText } };
});
