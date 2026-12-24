(function (root, factory) {
  const mod = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = mod;
  if (root) root.AdminRsiView = mod;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtPct(v) {
    return v == null || !Number.isFinite(Number(v)) ? '待评测' : Number(v).toFixed(2) + '%';
  }

  function renderCurveSvg(curve) {
    const pts = (curve || []).filter((c) => Number(c.avg_util_pct) > 0);
    if (!pts.length) {
      return '<div class="empty">暂无代际实测曲线点，点击上方「参数自进化」即可生成首条进化轨迹。</div>';
    }
    const W = 720, H = 190, PAD_L = 44, PAD_R = 20, PAD_T = 18, PAD_B = 28;
    const vals = pts.map((p) => Number(p.avg_util_pct));
    const minV = Math.max(0, Math.floor(Math.min.apply(null, vals) - 3));
    const maxV = Math.min(100, Math.ceil(Math.max.apply(null, vals) + 2));
    const spanV = Math.max(2, maxV - minV);
    const iw = W - PAD_L - PAD_R;
    const ih = H - PAD_T - PAD_B;

    const coords = pts.map((p, idx) => {
      const x = pts.length === 1 ? PAD_L + iw * 0.5 : PAD_L + (idx / (pts.length - 1)) * iw;
      const y = PAD_T + ih - ((Number(p.avg_util_pct) - minV) / spanV) * ih;
      return { x, y, item: p };
    });

    const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
    const areaPath = coords.length > 1
      ? `${linePath} L${coords[coords.length - 1].x.toFixed(1)},${(PAD_T + ih).toFixed(1)} L${coords[0].x.toFixed(1)},${(PAD_T + ih).toFixed(1)} Z`
      : '';

    const gridLines = [0, 0.5, 1].map((t) => {
      const y = PAD_T + ih * (1 - t);
      const val = (minV + spanV * t).toFixed(1);
      return `<line x1="${PAD_L}" y1="${y.toFixed(1)}" x2="${W - PAD_R}" y2="${y.toFixed(1)}" stroke="rgba(148,163,184,0.28)" stroke-dasharray="3 3" />
              <text x="${PAD_L - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="10">${val}%</text>`;
    }).join('');

    const dots = coords.map((c) => {
      const g = esc(c.item.generation_num);
      const u = Number(c.item.avg_util_pct).toFixed(2);
      return `<g>
        <circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="4.5" fill="#2563eb" stroke="#fff" stroke-width="1.5" />
        <text x="${c.x.toFixed(1)}" y="${(c.y - 9).toFixed(1)}" text-anchor="middle" fill="#0f172a" font-size="10" font-weight="600">G${g} ${u}%</text>
      </g>`;
    }).join('');

    return `<svg class="rsi-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
      ${gridLines}
      ${areaPath ? `<path d="${areaPath}" fill="rgba(37,99,235,0.10)" />` : ''}
      ${coords.length > 1 ? `<path d="${linePath}" fill="none" stroke="#2563eb" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" />` : ''}
      ${dots}
    </svg>`;
  }


  const ALERT_ZH = {
    PHASE_DEAD: '进化路径失效', PHASE_SILENT: '阶段长时间未运行', NO_PROMOTION: '长期零晋升',
    HEARTBEAT_STALE: '守护心跳停止', HEARTBEAT_MISSING: '读不到心跳', LEDGER_UNREADABLE: '账本不可读',
    HEALTH_ERROR: '巡检异常',
  };
  const NICHE_ZH = {
    multistop_lifo: '多站卸货', door_thin_seal: '薄板封门', fragile_top_cap: '易碎压底',
    dense_thin_panel: '高比例薄片', high_hetero_mixed: '杂货混装', general_standard: '常规标准',
  };
  const VOF_PROFILE_ZH = {
    ecommerce_parcels: '电商小件', consumer_goods: '快消日化', home_appliance: '家电整机',
    glass_panel: '玻璃板材', furniture_flatpack: '板式家具', industrial_equipment: '工业设备',
    building_materials: '建材型材', retail_replenishment: '零售多站补货',
  };

  /**
   * 考题目录：把训练/盲测实际使用的虚拟货单池摊开给人看——
   * 一共有多少题、每个场景/发货方画像各多少、参数覆盖到哪、抽几条明细。
   */
  function renderOrders(orders) {
    orders = orders || {};
    if (!orders.available) {
      return '<section class="panel"><div class="panel-head"><h2>考题目录（虚拟货单池）</h2></div>' +
        '<p class="rsi-empty-hint">' + esc(orders.hint || orders.error || '题库尚未生成') + '</p></section>';
    }
    const cov = orders.coverage || {};
    const nicheMap = {};
    Object.keys(orders.per_niche || {}).forEach(function (k) {
      nicheMap[k] = NICHE_ZH[k] || k;
    });
    const nichePills = Object.keys(orders.per_niche || {}).sort(function (a, b) {
      return orders.per_niche[b] - orders.per_niche[a];
    }).map(function (k) {
      return '<span class="badge ok">' + esc(NICHE_ZH[k] || k) + ' ' + esc(orders.per_niche[k]) + '</span>';
    }).join(' ');
    const profilePills = Object.keys(orders.per_profile || {}).sort(function (a, b) {
      return orders.per_profile[b] - orders.per_profile[a];
    }).map(function (k) {
      return '<span class="badge">' + esc(VOF_PROFILE_ZH[k] || k) + ' ' + esc(orders.per_profile[k]) + '</span>';
    }).join(' ');
    const bindingPills = Object.keys(orders.per_binding || {}).map(function (k) {
      return '<span class="badge gray">' + esc(BINDING_ZH[k] || k) + ' ' + esc(orders.per_binding[k]) + '</span>';
    }).join(' ');

    function spread(row) {
      if (!row) return '-';
      return Number(row.min).toFixed(2) + ' / ' + Number(row.p50).toFixed(2) + ' / ' + Number(row.max).toFixed(2);
    }
    const covRows = [
      ['货量比（货体积 / 柜容积）', spread(cov.volume_ratio)],
      ['密度 kg/m³', spread(cov.density_kg_m3)],
      ['弹性件占比', spread(cov.elastic_ratio)],
      ['SKU 数', spread(cov.sku_count)],
      ['紧上界利用率 %', spread(cov.ub_util_pct)],
    ].map(function (pair) {
      return '<tr><td>' + esc(pair[0]) + '</td><td class="mono">' + esc(pair[1]) +
        '</td><td class="empty">最小 / 中位 / 最大</td></tr>';
    }).join('');

    const sampleRows = (orders.samples || []).map(function (o) {
      return '<tr>' +
        '<td class="mono">' + esc(o.case_id) + '</td>' +
        '<td>' + esc(NICHE_ZH[o.niche] || o.niche) + '</td>' +
        '<td>' + esc(VOF_PROFILE_ZH[o.profile] || o.profile) + '</td>' +
        '<td>' + esc(o.container) + '</td>' +
        '<td>' + esc(o.sku_count) + '</td>' +
        '<td>' + Number(o.volume_ratio).toFixed(2) + '</td>' +
        '<td>' + Number(o.density_kg_m3).toFixed(0) + '</td>' +
        '<td>' + Number(o.ub_util_pct).toFixed(1) + '%</td>' +
        '<td>' + esc(BINDING_ZH[o.binding] || o.binding) + '</td>' +
        '</tr>';
    }).join('');

    const seed = orders.seed_range ? (orders.seed_range[0] + ' ~ ' + orders.seed_range[1]) : '-';
    return '<section class="panel" id="rsi-orders-panel">' +
      '<div class="panel-head"><h2>考题目录（虚拟货单池 ' + esc(orders.split || 'train') + '）</h2>' +
      '<span class="count">共 <b>' + esc(orders.cases) + '</b> 道 · 种子 ' + esc(seed) +
      ' · 生成于 ' + esc(orders.generated_at || '-') + '</span></div>' +
      '<div class="rsi-orders-pills"><b>场景</b> ' + (nichePills || '无') + '</div>' +
      '<div class="rsi-orders-pills"><b>发货方画像</b> ' + (profilePills || '无') + '</div>' +
      '<div class="rsi-orders-pills"><b>瓶颈</b> ' + (bindingPills || '无') + '</div>' +
      '<table><thead><tr><th>参数维度</th><th>取值</th><th>说明</th></tr></thead><tbody>' + covRows + '</tbody></table>' +
      '<div class="panel-head"><h3>考题抽样</h3><span class="count">按 case_id 取前 ' +
      esc((orders.samples || []).length) + ' 条</span></div>' +
      '<table><thead><tr><th>考题编号</th><th>场景</th><th>发货方</th><th>柜型</th>' +
      '<th>SKU</th><th>货量比</th><th>密度</th><th>紧上界</th><th>瓶颈</th></tr></thead>' +
      '<tbody>' + (sampleRows || '<tr><td colspan="9" class="empty">无抽样数据</td></tr>') + '</tbody></table>' +
      '</section>';
  }

  const PROFILE_ZH = { smoke: '冒烟测试', standard: '标准测试', full: '全量测试' };

  /**
   * 进化告警条：挂在训练工作台「周期 / 进度」下方，避免独立面板遮挡或丢失。
   * 只在有 alerts 时渲染；正常健康状态不占空间。
   */
  function renderHealthInline(health) {
    health = health || {};
    const alerts = health.alerts || [];
    if (!alerts.length) return '';
    const critical = health.status === 'critical';
    const items = alerts.slice(0, 4).map(function (a) {
      const itemCritical = a.level === 'critical';
      return '<span class="rsi-wb__health-item' + (itemCritical ? ' is-critical' : '') + '">' +
        '<b>' + esc(ALERT_ZH[a.code] || a.code) + '</b> ' + esc(a.message) + '</span>';
    }).join('');
    const more = alerts.length > 4 ? '<span class="rsi-wb__health-more">+' + (alerts.length - 4) + '</span>' : '';
    return '<div class="rsi-wb__health ' + (critical ? 'is-critical' : 'is-warn') + '" role="alert">' +
      '<span class="rsi-wb__health-badge">' + (critical ? '进化异常' : '进化告警') + '</span>' +
      '<span class="rsi-wb__health-items">' + items + '</span>' + more + '</div>';
  }

  const STATUS_ZH = { passed: '通过', failed: '失败', running: '运行中', stopped: '已停止', pending: '等待中' };
  const JOB_ZH = { tune: '参数自进化', mine: '挖掘对抗错题', distill: '慢搜索轨迹蒸馏', evolve_code: '代码算子进化' };
  const BINDING_ZH = { volume: '容积瓶颈', weight: '载重瓶颈', geometry: '几何尺寸', stability: '稳定性', fragile: '易碎约束' };
  const MUTATION_ZH = { cmaes: 'CMA-ES 调参', lns_op: 'LNS 算子变异', scorer_op: '评分算子变异', block_op: '组块算子变异', distill: '轨迹蒸馏', param: '参数扰动' };

  function renderTests(tests) {
    tests = tests || {};
    const active = tests.active || {};
    const runs = tests.runs || [];
    const running = !!active.running;
    const pct = Math.max(0, Math.min(100, Number(active.pct || 0)));
    const statusBadge = running
      ? '<span class="badge ok">运行中</span>'
      : (active.status === 'failed' ? '<span class="badge warn">上次失败</span>' : '<span class="badge">空闲</span>');
    const stageLine = running
      ? '阶段 <b>' + esc(active.stage || '-') + '</b>（' + esc(active.stage_index) + '/' + esc(active.total_stages) +
        '）· 已运行 ' + esc(active.elapsed_s) + '秒 · ' + esc(PROFILE_ZH[active.profile] || active.profile)
      : (active.summary
        ? '上次（' + esc(active.run_id) + '）：通过 ' + esc(active.summary.passed) + ' / 失败 ' +
          esc(active.summary.failed) + ' / 耗时 ' + esc(active.summary.seconds) + '秒'
        : '尚未运行过测试，点下面按钮开始。');
    const lines = (active.lines || []).slice(-24);
    const console = lines.length
      ? '<pre class="rsi-pre rsi-console">' + esc(lines.join('\n')) + '</pre>' : '';
    const buttons = [['smoke', '冒烟测试（约 5 分钟）'], ['standard', '标准测试（约 20 分钟）'], ['full', '全量测试（约 1 小时）']]
      .map((pair) => '<button type="button" class="btn btn-sm ' + (pair[0] === 'smoke' ? 'btn-primary' : '') +
        '" data-action="rsi-test-run" data-profile="' + pair[0] + '"' + (running ? ' disabled' : '') + '>' +
        pair[1] + '</button>').join(' ');
    const stopBtn = running
      ? '<button type="button" class="btn btn-sm btn-danger" data-action="rsi-test-stop">停止测试</button>' : '';
    const rows = runs.map((r) => '<tr>' +
      '<td class="mono">' + esc(r.run_id) + '</td>' +
      '<td>' + esc(PROFILE_ZH[r.profile] || r.profile) + '</td>' +
      '<td><span class="badge ' + (r.status === 'passed' ? 'ok' : 'warn') + '">' + esc(STATUS_ZH[r.status] || r.status) + '</span></td>' +
      '<td>' + esc(r.passed) + ' / ' + esc(r.failed) + ' / ' + esc(r.skipped) + '</td>' +
      '<td>' + esc(r.seconds) + '秒</td>' +
      '<td>' + (r.report_url ? '<a class="btn btn-sm btn-ghost" href="' + esc(r.report_url) + '" target="_blank" rel="noopener">HTML 报告</a>' : '') +
      '<button type="button" class="btn btn-sm btn-ghost" data-action="rsi-test-detail" data-id="' + esc(r.run_id) + '">详情</button></td>' +
      '</tr>').join('');
    return '<section class="panel" id="rsi-test-panel">' +
      '<div class="panel-head"><h2>练功房测试驱动器（实时）</h2>' +
      '<span class="count">后台子进程执行 · 每 2.5 秒自动刷新 · 报告可直接打开</span></div>' +
      '<div class="rsi-toolbar">' + buttons + ' ' + stopBtn + '</div>' +
      '<div class="rsi-test-status">' + statusBadge + ' <span>' + stageLine + '</span></div>' +
      '<div class="rsi-progress"><span style="width:' + pct + '%"></span></div>' +
      console +
      '<table><thead><tr><th>运行编号</th><th>测试档位</th><th>状态</th><th>通过 / 失败 / 跳过</th><th>耗时</th><th>产物</th></tr></thead>' +
      '<tbody>' + (rows || '<tr><td colspan="6" class="empty">还没有测试记录，点上面按钮跑一轮冒烟测试。</td></tr>') + '</tbody></table>' +
      '</section>';
  }


  function buildSections(data) {
    const llm = data.llm_status || {};
    const job = data.running_job;
    const elites = data.elites || [];
    const gens = data.generations || [];
    const snaps = data.snapshots || [];
    const hards = data.hard_cases || [];
    const activeSnap = data.active_snapshot_id || '';

    const nicheOptions = ['<option value="all">全部 6 大场景</option>']
      .concat(elites.map((e) => `<option value="${esc(e.niche)}">${esc(e.label_zh)} (${esc(e.niche)})</option>`))
      .join('');

    const jobBanner = job
      ? `<div class="rsi-job-bar">
          <div class="rsi-job-info">
            <strong>运行中：${esc(JOB_ZH[job.job_type] || job.job_type)}</strong>
            <span>${esc(job.message || '执行中…')} (${Number(job.progress_pct || 0).toFixed(0)}%)</span>
          </div>
          <div class="rsi-progress"><div class="rsi-progress-fill" style="width:${Math.min(100, Math.max(4, Number(job.progress_pct || 0)))}%"></div></div>
          <button type="button" class="btn btn-sm btn-danger" data-action="rsi-cancel-job" data-id="${esc(job.job_id)}">中止任务</button>
        </div>`
      : '';

    const controls = `<section class="panel rsi-controls">
      <div class="panel-head">
        <h2>进化遥控指挥台</h2>
        <span class="count">所有晋升均强制通过 0 硬违规 + 冻结盲测考卷门禁</span>
      </div>
      <div class="rsi-toolbar">
        <label>目标场景 <select id="rsi-niche">${nicheOptions}</select></label>
        <label>迭代轮次 <select id="rsi-iters"><option value="2">2 轮</option><option value="4" selected>4 轮</option><option value="8">8 轮</option></select></label>
        <button type="button" class="btn btn-primary btn-sm" data-action="rsi-start-job" data-job="tune" ${job ? 'disabled' : ''}>启动参数自进化</button>
        <button type="button" class="btn btn-sm" data-action="rsi-start-job" data-job="mine" ${job ? 'disabled' : ''}>挖掘对抗错题</button>
        <button type="button" class="btn btn-sm" data-action="rsi-start-job" data-job="distill" ${job ? 'disabled' : ''}>慢搜索轨迹蒸馏</button>
        <button type="button" class="btn btn-sm" data-action="rsi-start-job" data-job="evolve_code" ${job || !llm.configured ? 'disabled' : ''} title="${llm.configured ? '使用配置的 LLM API 自动写新算子' : '需先配置 RSI_LLM_API_KEY 环境变量'}">API 代码进化</button>
      </div>
      <div id="rsi-job-slot">${jobBanner}</div>
    </section>`;

    const nicheMap = Object.create(null);
    elites.forEach((e) => { if (e.niche) nicheMap[e.niche] = e.label_zh || e.niche; });

    const snapRows = snaps.map((s) => {
      const isCur = s.snapshot_id === activeSnap;
      return `<tr>
        <td class="mono">${esc(s.snapshot_id)}</td>
        <td>第 ${esc(s.generation_num)} 代</td>
        <td>${esc(nicheMap[s.trigger_niche] || s.trigger_niche)}</td>
        <td>${Number(s.avg_util_pct || 0).toFixed(2)}%</td>
        <td>${esc(s.summary)}</td>
        <td>${isCur ? '<span class="badge ok">激活中</span>' : `<button type="button" class="btn btn-sm" data-action="rsi-rollback" data-id="${esc(s.snapshot_id)}">一键回滚</button>`}</td>
      </tr>`;
    }).join('');

    const snapPanel = `<section class="panel">
      <div class="panel-head"><h2>快照时间机（1 秒热回滚）</h2><span class="count">显示最近 ${snaps.length} 个快照</span></div>
      <table><thead><tr><th>快照 ID</th><th>代数</th><th>触发场景</th><th>平均利用率</th><th>摘要</th><th>操作</th></tr></thead>
      <tbody>${snapRows || '<tr><td colspan="6" class="empty">暂无快照</td></tr>'}</tbody></table>
    </section>`;

    const genRows = gens.map((g, idx) => {
      const statusBadge = g.promoted
        ? '<span class="badge ok">晋升</span>'
        : `<span class="badge warn">${esc(g.reject_reason || '淘汰')}</span>`;
      const deltaStr = `${Number(g.delta_util || 0) >= 0 ? '+' : ''}${Number(g.delta_util || 0).toFixed(2)}%`;
      return `<tr>
        <td>${esc(nicheMap[g.niche] || g.niche)}</td>
        <td>${esc(MUTATION_ZH[g.mutation_type] || g.mutation_type)}</td>
        <td class="mono">${esc(g.candidate_genome_id || g.gen_uid)}</td>
        <td>${Number(g.dev_util || 0).toFixed(2)}%</td>
        <td>${deltaStr}</td>
        <td>${statusBadge}</td>
        <td><button type="button" class="btn btn-sm btn-ghost" data-action="rsi-gen-detail" data-idx="${idx}">详情</button></td>
      </tr>`;
    }).join('');

    const genPanel = `<section class="panel">
      <div class="panel-head"><h2>代际进化家谱与实验记录</h2><span class="count">最近 ${gens.length} 次尝试</span></div>
      <table><thead><tr><th>场景</th><th>变异类型</th><th>候选编号</th><th>训练集利用率</th><th>涨跌</th><th>裁决</th><th>改动</th></tr></thead>
      <tbody>${genRows || '<tr><td colspan="7" class="empty">暂无代际实验记录</td></tr>'}</tbody></table>
    </section>`;

    const hardRows = hards.map((h) => `<tr>
      <td class="mono">${esc(h.case_id)}</td>
      <td>${esc(nicheMap[h.niche] || h.niche)}</td>
      <td>${esc(h.container_code)}</td>
      <td>${esc(h.sku_count)}</td>
      <td>${Number(h.achieved_util_pct).toFixed(2)}% / ${Number(h.ub_util_pct).toFixed(2)}%</td>
      <td><span class="badge warn">${Number(h.gap_to_ub_pct).toFixed(2)}%</span></td>
      <td>${esc(BINDING_ZH[h.binding] || h.binding)}</td>
    </tr>`).join('');

    const hardPanel = `<section class="panel">
      <div class="panel-head"><h2>错题本 Top 难单（含实战脱敏单）</h2><span class="count">按紧上界差距降序排列</span></div>
      <table><thead><tr><th>错题编号</th><th>场景</th><th>柜型</th><th>SKU 数</th><th>实测 / 紧上界</th><th>差距</th><th>瓶颈</th></tr></thead>
      <tbody>${hardRows || '<tr><td colspan="7" class="empty">错题本暂无记录，可点击「挖掘对抗错题」自动充实题库。</td></tr>'}</tbody></table>
    </section>`;

    return {
      controls: controls,
      job: jobBanner,
      tests: renderTests(data.tests),
      snap: snapPanel,
      gen: genPanel,
      hard: hardPanel,
      orders: renderOrders(data.virtual_orders),
    };
  }

  // --- 分段渲染与增量更新（练功房实时刷新不再整页重绘） ---
  const SLOTS = ['tests', 'snap', 'gen', 'hard', 'orders'];
  let rendered = Object.create(null);

  function render(data) {
    const s = buildSections(data);
    rendered = Object.create(null);
    SLOTS.forEach((key) => { rendered[key] = s[key]; });
    rendered.job = s.job;   // 作业横幅位于静态控制台面板内，也要记录基线

    const perf = root.AdminRsiPerf ? root.AdminRsiPerf.renderCard() : '';
    return '<div class="rsi-workspace" data-rsi-tab="live">' +
      '<div id="rsi-live-slot"></div>' +
      '<div data-rsi-pane="live">' + s.controls + '</div>' +
      '<div data-rsi-pane="explore"><div id="rsi-orders-slot">' + s.orders + '</div>' +
        '<div id="rsi-hard-slot">' + s.hard + '</div></div>' +
      '<div data-rsi-pane="history">' +
        '<div id="rsi-snap-slot">' + s.snap + '</div>' +
        '<div id="rsi-gen-slot">' + s.gen + '</div>' +
      '</div>' +
      '<div data-rsi-pane="ops">' +
        '<div id="rsi-perf-slot">' + perf + '</div>' +
        '<div id="rsi-tests-slot">' + s.tests + '</div>' +
      '</div>' +
    '</div>';
  }

  /**
   * 增量更新：只替换内容真正变化的段落，避免整页 innerHTML 重写导致的闪烁、
   * 滚动位置丢失、性能折线历史清零与下拉框选中态重置。
   * 返回 { changed, patched, missing }，changed=false 表示本轮无可见变化。
   */
  function update(data) {
    const s = buildSections(data);
    let changed = 0;
    let missing = 0;

    SLOTS.forEach((key) => {
      if (rendered[key] === s[key]) return;
      const host = root.document && root.document.getElementById('rsi-' + key + '-slot');
      if (!host) { missing += 1; return; }
      host.innerHTML = s[key];
      rendered[key] = s[key];
      changed += 1;
    });

    // 作业横幅（位于静态控制台面板内的独立 slot）
    if (rendered.job !== s.job) {
      const jobHost = root.document && root.document.getElementById('rsi-job-slot');
      if (jobHost) { jobHost.innerHTML = s.job; rendered.job = s.job; changed += 1; }
      else missing += 1;
    }

    // 有作业在跑时禁用启动按钮（不重绘整个控制台，保留用户已选场景/轮次）
    const busy = Boolean(data.running_job);
    const doc = root.document;
    if (doc) {
      doc.querySelectorAll('[data-action="rsi-start-job"]').forEach((btn) => {
        if (btn.dataset.job === 'evolve_code') {
          const llmReady = Boolean((data.llm_status || {}).configured);
          btn.disabled = busy || !llmReady;
        } else {
          btn.disabled = busy;
        }
      });
    }
    return { changed, missing };
  }

  function detailModal(item) {
    if (!item) return '';
    return `<div class="backdrop" data-action="close-modal">
      <div class="modal" role="dialog" aria-modal="true">
        <div class="modal-head">
          <h2>进化实验详情 · ${esc(item.candidate_genome_id || item.gen_uid)}</h2>
          <span class="spacer"></span>
          <button class="btn btn-sm btn-ghost" data-action="close-modal">关闭</button>
        </div>
        <div class="modal-body">
          <div class="modal-section">
            <h3>基本信息</h3>
            <p>场景：<b>${esc(item.niche)}</b> | 类型：<b>${esc(item.mutation_type)}</b> | 父代：<code>${esc(item.parent_genome_id || '-')}</code></p>
            <p>训练集：<b>${Number(item.dev_util || 0).toFixed(2)}%</b> | 验证集：<b>${Number(item.val_util || 0).toFixed(2)}%</b> | 盲测集：<b>${Number(item.frozen_util || 0).toFixed(2)}%</b> | 刚性：<b>${Number(item.rigid_pct || 0).toFixed(2)}%</b></p>
            <p>裁决：<b>${item.promoted ? '通过盲测晋升' : esc(item.reject_reason)}</b></p>
          </div>
          <div class="modal-section">
            <h3>变异摘要</h3>
            <pre class="rsi-pre">${esc(item.diff_summary || '无摘要')}</pre>
          </div>
        </div>
      </div>
    </div>`;
  }


  function testDetailModal(run) {
    if (!run) return '';
    const rows = (run.results || []).map(function (r, i) {
      const metrics = Object.keys(r.metrics || {}).map(function (k) { return k + '=' + r.metrics[k]; }).join(' ');
      return '<tr><td>' + (i + 1) + '</td><td>' + esc(r.name) + '</td><td>' + esc(r.status) + '</td>' +
        '<td>' + esc(r.seconds) + 's</td><td class="mono">' + esc(metrics) + '</td></tr>';
    }).join('');
    const logs = (run.results || []).filter(function (r) { return r.log && r.log.length; })
      .map(function (r) { return '<h3>' + esc(r.name) + '（' + esc(r.status) + '）</h3><pre class="rsi-pre">' +
        esc(r.log.join('\n')) + '</pre>'; }).join('');
    return '<div class="backdrop" data-action="close-modal"><div class="modal" role="dialog" aria-modal="true">' +
      '<div class="modal-head"><h2>测试详情 · ' + esc(run.run_id) + '</h2><span class="spacer"></span>' +
      (run.report_url ? '<a class="btn btn-sm btn-ghost" href="' + esc(run.report_url) + '" target="_blank" rel="noopener">打开 HTML 报告</a>' : '') +
      '<button type="button" class="btn btn-sm btn-ghost" data-action="close-modal">关闭</button></div>' +
      '<div class="modal-body">' +
      '<div class="modal-section"><h3>总览</h3><p>测试档位 <b>' + esc(PROFILE_ZH[run.profile] || run.profile) + '</b> · 通过 ' +
      esc(run.passed) + ' / 失败 ' + esc(run.failed) + ' / 跳过 ' + esc(run.skipped) + ' · ' +
      esc(run.seconds) + '秒 · ' + esc(run.host) + '（' + esc(run.platform) + '）</p></div>' +
      '<div class="modal-section"><h3>阶段明细</h3><table><thead><tr><th>#</th><th>阶段</th><th>状态</th><th>耗时</th><th>指标</th></tr></thead>' +
      '<tbody>' + (rows || '<tr><td colspan="5" class="empty">无阶段数据</td></tr>') + '</tbody></table></div>' +
      '<div class="modal-section"><h3>阶段日志</h3>' + (logs || '<div class="empty">无日志</div>') +
      '<h3>控制台尾部</h3><pre class="rsi-pre">' + esc((run.console_tail || []).join('\n')) + '</pre></div>' +
      '</div></div></div>';
  }

  return { render, update, buildSections, detailModal, testDetailModal, renderHealthInline };
});
