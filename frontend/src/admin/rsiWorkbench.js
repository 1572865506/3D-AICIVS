(function (root, factory) {
  const mod = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = mod;
  if (root) root.AdminRsiWorkbench = mod;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const viz = root.AdminRsiMicroViz || { gauge: function () { return ''; } };
  const esc = viz.esc || function (v) { return String(v == null ? '' : v); };
  const ICONS = {
    arrow: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 17 17 7"/><path d="M8 7h9v9"/></svg>',
    search: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.2-3.2"/></svg>',
    bell: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/></svg>',
    refresh: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v6h-6"/></svg>',
    box: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="M12 12l8-4.5M12 12v9M12 12 4 7.5"/></svg>',
    chart: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 20V10M10 20V4M16 20v-6M22 20H2"/></svg>',
    gauge: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 18a8 8 0 1 1 16 0"/><path d="m12 14 4-4"/></svg>',
    shield: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 3 5 6v6c0 4 3 7 7 9 4-2 7-5 7-9V6l-7-3Z"/><path d="m9 12 2 2 4-4"/></svg>',
    bolt: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M13 2 4 14h6l-1 8 9-12h-6l1-8Z"/></svg>',
    layers: '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 13 9 5 9-5"/></svg>',
  };

  let state = { tab: 'live', pill: 'all', range: 25, hoverPt: null, drawer: null, drawerHtml: '', data: null, mounted: false, northstar: null, nsLoading: false, nsError: null };
  let host = null;
  let onRefresh = null;
  let chartRO = null;
  let chartWidth = 0;

  function num(v, digits) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(digits == null ? 1 : digits) : '—';
  }

  function derive() {
    const d = state.data || {};
    const elites = (d.elites || []);
    const scored = elites.filter(function (e) { return e.avg_utilization_pct != null; });
    let pool = scored;
    if (state.pill === 'high') pool = scored.filter(function (e) { return Number(e.avg_utilization_pct) >= 90; });
    if (state.pill === 'low') pool = scored.filter(function (e) { return Number(e.avg_utilization_pct) < 85; });
    const emptyFilter = state.pill !== 'all' && pool.length === 0;
    const avg = function (arr) { return arr.length ? arr.reduce(function (a, b) { return a + b; }, 0) / arr.length : 0; };
    const live = d.live || {};
    const job = d.running_job || null;
    const train = d.train || null;
    // 后端 list_generations 为 id DESC 倒序，趋势图需要按时间正序排列
    const rawGens = (d.generations || []).filter(function (g) { return Number(g.dev_util) > 0; }).slice().reverse();
    const curve = (d.curve || []).filter(function (c) { return Number(c.avg_util_pct) > 0; });
    const snaps = (d.snapshots || []).filter(function (s) { return Number(s.avg_util_pct) > 0; }).slice().reverse();
    const promos = d.recent_promotions || [];
    return {
      avgUtil: pool.length ? avg(pool.map(function (e) { return Number(e.avg_utilization_pct); })) : Number(d.avg_utilization_pct) || 0,
      avgGap: pool.length ? avg(pool.map(function (e) { return Number(e.avg_gap_to_ub_pct) || 0; })) : Number(d.avg_gap_to_ub_pct) || 0,
      rigid: pool.length ? avg(pool.map(function (e) { return Number(e.avg_rigid_pct) || 0; })) : 0,
      legDelta: avg(pool.filter(function (e) { return e.delta_vs_legacy != null; }).map(function (e) { return Number(e.delta_vs_legacy); })),
      gen: Number(d.generation_num) || 0,
      active: scored.length,
      emptyFilter: emptyFilter,
      elites: elites,
      pool: pool,
      scored: scored,
      gens: rawGens,
      curve: curve,
      snaps: snaps,
      job: job,
      train: train,
      live: live,
      promos: promos,
      model: (d.policy_models || [])[0] || null,
      health: d.health || null,
    };
  }

  function statusLine(m) {
    if (m.emptyFilter) return '<b>0 个场景</b><span>当前筛选分组暂无匹配场景</span>';
    const up = m.legDelta >= 0;
    return '<b class="' + (up ? 'up' : 'down') + '">' + (up ? '+' : '') + num(m.legDelta) + '%</b>' +
      '<span>战队平均装载率 · ' + (up ? '优于' : '落后') + '历史守门员</span>';
  }

  function liveInfo(m) {
    const live = m.live || {};
    const job = m.job || null;
    if (live.status === 'running') {
      return {
        running: true,
        title: '周期 ' + (live.cycle || 0) + ' · ' + (live.phase_label || live.phase || '运行中'),
        sub: (live.detail && live.detail.msg) || live.niche || '',
        pct: Math.max(0, Math.min(100, Number(live.pct) || 0)),
      };
    }
    if (job) {
      return {
        running: true,
        title: '任务运行中 · ' + (job.job_type || ''),
        sub: job.message || '',
        pct: Math.max(0, Math.min(100, Number(job.progress_pct) || 0)),
      };
    }
    return { running: false, title: '守护空闲', sub: live.niche || '等待下一次进化周期', pct: 0 };
  }

  function healthStrip(m) {
    const view = root.AdminRsiView;
    return view && typeof view.renderHealthInline === 'function'
      ? view.renderHealthInline(m.health) : '';
  }

  function liveStrip(m) {
    const info = liveInfo(m);
    return '<div class="rsi-wb__live-stack">' +
      '<div class="rsi-wb__live">' +
      '<span class="rsi-wb__livedot' + (info.running ? ' is-on' : '') + '" id="wb-ldot"></span>' +
      '<b id="wb-ltitle">' + esc(info.title) + '</b>' +
      '<span class="rsi-wb__livesub" id="wb-lsub">' + esc(info.sub) + '</span>' +
      '<span class="rsi-wb__livebar' + (info.running ? ' is-running' : '') + '" id="wb-lbar"><i style="width:' + info.pct + '%"></i></span>' +
      '<span class="rsi-wb__livepct" id="wb-lpct">' + info.pct.toFixed(0) + '%</span>' +
      '</div>' +
      '<div id="wb-health-slot">' + healthStrip(m) + '</div>' +
      '</div>';
  }

  function cardData(m) {
    const train = m.train;
    const trainText = train && train.epochs ? (esc(train.epoch || 0) + ' / ' + esc(train.epochs)) : '—';
    const trainPct = train && train.epochs ? (Number(train.epoch || 0) / Number(train.epochs)) * 100 : 0;
    const promoDeltas = m.promos.map(function (p) { return Number(p.delta_util || 0); });
    return [
      { icon: ICONS.box, label: '战队平均装载率', value: num(m.avgUtil), unit: '%',
        foot: '第 ' + m.gen + ' 代 · 6场景', viz: viz.nodeProgress(m.avgUtil, { width: 80 }), accent: true },
      { icon: ICONS.chart, label: '距紧上界差距', value: num(m.avgGap), unit: '百分点',
        foot: '趋近物理极限',
        viz: viz.eqBars(m.scored.map(function (e) { return Math.max(0, 20 - Number(e.avg_gap_to_ub_pct || 0)); }), { width: 76 }) },
      { icon: ICONS.layers, label: '已评测特种兵', value: String(m.active), unit: '/ 6',
        foot: '活跃场景', viz: viz.dots(m.active, 6, { width: 72 }) },
      { icon: ICONS.shield, label: '刚性履行', value: num(m.rigid), unit: '%',
        foot: m.rigid >= 99 ? '硬约束 0 违规' : '需关注刚性',
        viz: viz.statusPill(m.rigid >= 99 ? '最优' : '关注', m.rigid >= 99 ? 'ok' : 'warn') },
      { icon: ICONS.bolt, label: '本周期训练', value: trainText, unit: '轮',
        foot: (train && train.device ? train.device : '待训练') + (train && train.samples ? ' · ' + train.samples + '样本' : ''),
        viz: viz.progressRing(trainPct) },
      { icon: ICONS.gauge, label: '累计晋升', value: String(m.promos.length), unit: '条',
        foot: '最近 ' + m.promos.length + ' 次晋升',
        viz: viz.promoBars(promoDeltas, { width: 72 }) },
    ];
  }

  function cards(m) {
    return cardData(m).map(function (c, i) {
      return '<div class="wb-card' + (c.accent ? ' wb-card--accent' : '') + '">' +
        '<div class="wb-card__body">' +
        '<div class="wb-card__top"><span class="wb-card__name">' +
        '<span class="wb-card__icon">' + c.icon + '</span>' +
        '<span class="wb-card__label">' + esc(c.label) + '</span></span>' +
        '<button type="button" class="rsi-wb__chipbtn" data-wb-open="card:' + i + '" title="查看明细" aria-label="查看明细">' + ICONS.arrow + '</button></div>' +
        '<div class="wb-card__bottom"><div><div class="wb-card__value" id="wb-c' + i + '">' + esc(c.value) +
        '<span class="wb-card__unit">' + esc(c.unit) + '</span></div>' +
        '<div class="wb-card__foot" id="wb-f' + i + '">' + esc(c.foot) + '</div></div>' +
        '<div class="wb-card__viz" id="wb-v' + i + '">' + c.viz + '</div></div>' +
        '</div></div>';
    }).join('');
  }

  function trendPoints(m) {
    if (m.gens.length >= 2) {
      const pts = m.gens.slice(-state.range);
      return pts.map(function (g, i) {
        const prev = pts[i - 1];
        const value = Number(g.dev_util);
        const gn = g.generation_num != null ? ('G' + g.generation_num) : ('#' + (i + 1));
        return { value: value, delta: prev ? value - Number(prev.dev_util) : null, xLabel: gn, label: (g.niche || '') + (g.mutation_type ? ' / ' + g.mutation_type : '') };
      });
    }
    const src = m.curve.length ? m.curve : m.snaps;
    const pts = src.slice(-state.range);
    return pts.map(function (c, i) {
      const prev = pts[i - 1];
      const value = Number(c.avg_util_pct);
      return { value: value, delta: prev ? value - Number(prev.avg_util_pct) : null, xLabel: 'G' + (c.generation_num || (i + 1)), label: c.trigger_niche || '快照节点' };
    });
  }

  function chart(m, measuredW) {
    const points = trendPoints(m);
    const hi = state.hoverPt == null ? points.length - 1 : Math.min(state.hoverPt, points.length - 1);
    const w = measuredW || chartWidth || (state.tab === 'history' ? 960 : 520);
    return viz.dashRange(points, { width: w, height: state.tab === 'history' ? 220 : 200, highlight: hi });
  }

  function observeChart() {
    if (chartRO) { chartRO.disconnect(); chartRO = null; }
    const el = host && host.querySelector('#wb-chart');
    if (!el || typeof root.ResizeObserver !== 'function') return;
    const measure = function () {
      const w = Math.round(el.getBoundingClientRect().width || 0);
      if (w >= 260 && Math.abs(w - chartWidth) > 12) {
        chartWidth = w;
        el.innerHTML = chart(derive(), w);
      }
    };
    measure();
    chartRO = new root.ResizeObserver(measure);
    chartRO.observe(el);
  }

  function solViz(e, m) {
    const hist = (m.gens || []).filter(function (g) { return g.niche === e.niche && Number(g.dev_util) > 0; })
      .slice(-6).map(function (g) { return Number(g.dev_util); });
    if (hist.length >= 3) return viz.area(hist);
    return viz.nicheBars ? viz.nicheBars(e) : viz.area([80, 86, 90, Number(e.avg_utilization_pct || 92)]);
  }

  function solCard(e, i, m, wide) {
    const cls = 'wb-sol' + (wide ? ' wb-sol--wide wb-sol--' + (i % 6) : ' wb-sol--' + (i % 4));
    return '<div class="' + cls + '" data-wb-open="sol:' + i + '">' +
      '<div class="wb-sol__head"><span class="wb-sol__title">' + esc(e.label_zh || e.niche) + '</span>' +
      '<span class="wb-sol__value">' + num(e.avg_utilization_pct) + '%</span></div>' +
      '<div class="wb-sol__mid">' + solViz(e, m) + '</div>' +
      '<div class="wb-sol__foot"><span>第 ' + esc(e.generation) + ' 代 · 差 ' + num(e.avg_gap_to_ub_pct) + ' 百分点</span>' +
      '<button type="button" class="wb-sol__more" data-wb-open="sol:' + i + '">详情</button></div></div>';
  }

  function solutions(m, wide) {
    const src = m.emptyFilter ? [] : (m.pool || m.scored);
    const sorted = src.slice().sort(function (a, b) {
      return Number(b.avg_utilization_pct || 0) - Number(a.avg_utilization_pct || 0);
    });
    const pool = wide ? sorted : sorted.slice(0, 4);
    if (!pool.length) return '<div class="wb-empty">' + (m.emptyFilter ? '当前筛选分组暂无匹配场景' : '暂无已评测场景') + '</div>';
    return pool.map(function (e, i) { return solCard(e, i, m, wide); }).join('');
  }

  function northStarHtml() {
    const ns = root.AdminRsiNorthStar;
    if (!ns || typeof ns.render !== 'function') {
      return '<section class="rsi-ns rsi-ns--error"><b>北极星看板未加载</b>' +
        '<span>请检查 frontend/src/admin/rsiNorthStar.js</span></section>';
    }
    return ns.render({ loading: state.nsLoading, error: state.nsError, data: state.northstar });
  }

  async function loadNorthStar() {
    if (state.nsLoading) return;
    state.nsLoading = true;
    state.nsError = null;
    if (host && state.tab === 'northstar') renderShell(derive());
    try {
      const api = root.AdminApi;
      if (!api || typeof api.rsiNorthStar !== 'function') {
        throw new Error('北极星数据接口不可用');
      }
      state.northstar = await api.rsiNorthStar();
    } catch (err) {
      state.nsError = (err && err.message) || '北极星报告加载失败';
    } finally {
      state.nsLoading = false;
      if (host && state.tab === 'northstar') renderShell(derive());
    }
  }

  function tabBody(m) {
    if (state.tab === 'ops') return '';
    if (state.tab === 'northstar') return northStarHtml();
    if (state.tab === 'explore') {
      return '<div class="wb-card rsi-wb__explore">' +
        '<div class="wb-panel__head"><div><div class="wb-panel__title">6 大场景特种兵矩阵</div>' +
        '<div class="wb-panel__sub">点击任意场景卡片查看算子绑定与性能明细</div></div>' +
        '<button class="rsi-wb__chipbtn" data-wb-open="solutions">' + ICONS.arrow + '</button></div>' +
        '<div class="rsi-wb__explore-grid">' + solutions(m, true) + '</div>' +
        '</div>';
    }
    if (state.tab === 'history') {
      const promosHtml = m.promos.slice(0, 8).map(function (p) {
        const delta = Number(p.delta_util || 0);
        return '<div class="wb-promo-item"><span>' + esc(p.niche) + ' · ' + esc(p.mutation_type) + '</span>' +
          '<b class="' + (delta >= 0 ? 'up' : 'down') + '">' + (delta >= 0 ? '+' : '') + delta.toFixed(2) + '%</b></div>';
      }).join('');
      return '<div class="rsi-wb__bottom">' +
        '<div class="wb-card rsi-wb__chart--wide">' +
          '<div class="wb-panel__head"><div><div class="wb-panel__title">装载率历史趋势（全览）</div>' +
          '<div class="wb-panel__sub">按代际 dev 利用率 · 悬停或点击节点查看环比</div></div>' +
          '<div class="wb-range">' + [10, 25, 50].map(function (r) {
            return '<button type="button" data-wb-range="' + r + '" class="' + (state.range === r ? 'is-active' : '') + '">' +
              r + ' 代</button>';
          }).join('') + '</div></div>' +
          '<div id="wb-chart">' + chart(m) + '</div>' +
        '</div>' +
        '<div class="wb-card rsi-wb__chart--wide">' +
          '<div class="wb-panel__head"><div><div class="wb-panel__title">最近晋升记录</div>' +
          '<div class="wb-panel__sub">共 ' + m.promos.length + ' 条盲测晋升</div></div>' +
          '<button class="rsi-wb__chipbtn" data-wb-open="promos">' + ICONS.arrow + '</button></div>' +
          '<div class="rsi-wb__promo-grid">' + (promosHtml || '<div class="wb-empty">暂无晋升记录</div>') + '</div>' +
        '</div>' +
      '</div>';
    }
    return '<div class="rsi-wb__bottom">' +
      '<div class="wb-card rsi-wb__chart">' +
        '<div class="wb-panel__head"><div><div class="wb-panel__title">装载率历史趋势</div>' +
        '<div class="wb-panel__sub">按代际 dev 利用率 · 悬停节点切换气泡</div></div>' +
        '<div class="wb-range">' + [10, 25, 50].map(function (r) {
          return '<button data-wb-range="' + r + '" class="' + (state.range === r ? 'is-active' : '') + '">' +
            r + ' 代</button>';
        }).join('') + '</div></div>' +
        '<div id="wb-chart">' + chart(m) + '</div>' +
      '</div>' +
      '<div class="wb-card rsi-wb__solutions">' +
        '<div class="wb-panel__head"><div><div class="wb-panel__title">实时方案库</div>' +
        '<div class="wb-panel__sub"><span class="wb-panel__count" id="wb-solcount">' + m.scored.length +
        '</span><small>运行中</small></div></div>' +
        '<button class="rsi-wb__chipbtn" data-wb-open="solutions">' + ICONS.arrow + '</button></div>' +
        '<div class="wb-sol-grid" id="wb-sol">' + solutions(m) + '</div>' +
      '</div>' +
    '</div>';
  }

  function shell(m) {
    const showUpper = state.tab === 'live';
    return '<div class="rsi-wb__bg"><div class="rsi-wb__aurora"><i></i><i></i><i></i></div></div>' +
      '<div class="rsi-wb__head">' +
        '<div><div class="rsi-wb__title">OptiBox <em>训练工作台</em></div>' +
        '<div class="rsi-wb__sub">算法进化舱 · 四分舱训练工作台 · 实时遥测</div></div>' +
        '<div class="rsi-wb__tabs">' +
          ['live:实时概览', 'explore:战队与考题', 'history:进化与回滚', 'northstar:北极星', 'ops:算力与测试'].map(function (pair) {
            const parts = pair.split(':');
            return '<button type="button" class="rsi-wb__tab' + (state.tab === parts[0] ? ' is-active' : '') +
              '" data-wb-tab="' + parts[0] + '">' + parts[1] + '</button>';
          }).join('') +
        '</div>' +
        '<div class="rsi-wb__actions">' +
          '<button type="button" class="rsi-wb__iconbtn" data-wb-open="detail" title="查看工作台详情" aria-label="查看工作台详情">' + ICONS.search + '</button>' +
          '<button type="button" class="rsi-wb__iconbtn" data-wb-open="promos" title="查看晋升记录" aria-label="查看晋升记录">' + ICONS.bell + '</button>' +
          '<button type="button" class="rsi-wb__iconbtn" data-wb-refresh="1" title="刷新遥测数据" aria-label="刷新遥测数据">' + ICONS.refresh + '</button>' +
          '<span class="rsi-wb__avatar" aria-hidden="true">A</span>' +
        '</div>' +
      '</div>' +
      liveStrip(m) +
      (showUpper ? (
        '<div class="rsi-wb__grid">' +
          '<div class="rsi-wb__hero">' +
            '<div class="wb-hero__pills">' +
              ['all:全部场景', 'high:高性能 ≥90%', 'low:待提升 <85%'].map(function (pair) {
                const parts = pair.split(':');
                return '<button class="wb-pill' + (state.pill === parts[0] ? ' is-active' : '') +
                  '" data-wb-pill="' + parts[0] + '">' + parts[1] + '</button>';
              }).join('') +
            '</div>' +
            '<div class="wb-hero__status" id="wb-status">' + statusLine(m) + '</div>' +
            '<div class="wb-hero__foot">' +
              '<div class="wb-hero__kpi"><span id="wb-score">' + num(m.avgUtil) + '</span><small>/100</small></div>' +
              '<div class="wb-hero__gauge" id="wb-gauge">' + viz.gauge(m.avgUtil) +
                '<span>综合装载指数</span></div>' +
            '</div>' +
          '</div>' +
          '<div class="rsi-wb__bento" id="wb-bento">' + cards(m) + '</div>' +
        '</div>'
      ) : '') +
      tabBody(m) +
      '<div class="rsi-wb__drawer-mask" data-wb-close="1"></div>' +
      '<aside class="rsi-wb__drawer" id="wb-drawer"></aside>';
  }

  function drawerContent(key, m) {
    const rows = function (pairs) {
      return pairs.map(function (p) {
        return '<div class="wb-drawer__row"><span>' + esc(p[0]) + '</span><b>' + p[1] + '</b></div>';
      }).join('');
    };
    const closeBtn = '<button type="button" class="rsi-wb__iconbtn" data-wb-close="1" title="关闭抽屉" aria-label="关闭抽屉">×</button>';
    if (key.indexOf('sol:') === 0) {
      const idx = Number(key.split(':')[1]);
      const list = (m.pool || m.scored).slice().sort(function (a, b) {
        return Number(b.avg_utilization_pct || 0) - Number(a.avg_utilization_pct || 0);
      });
      const e = list[idx];
      if (!e) return '';
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">' + esc(e.label_zh || e.niche) + '</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section"><h4>核心指标</h4>' + rows([
          ['利用率', num(e.avg_utilization_pct) + '%'],
          ['离紧上界', num(e.avg_gap_to_ub_pct) + ' 百分点'],
          ['刚性履行', num(e.avg_rigid_pct) + '%'],
          ['当前代数', '第 ' + esc(e.generation) + ' 代'],
          ['对比历史守门员', e.delta_vs_legacy == null ? '—' : ((e.delta_vs_legacy >= 0 ? '+' : '') + num(e.delta_vs_legacy) + '%')],
          ['算子绑定', esc(e.lns_op_id || e.scorer_op_id || '默认算子')],
        ]) + '</div>' +
        '<div class="wb-drawer__section"><h4>可用操作</h4>' +
        '<button type="button" class="btn btn-sm btn-primary" data-wb-refresh="1">立即刷新遥测</button></div>';
    }
    if (key === 'promos') {
      const rowsHtml = m.promos.map(function (p) {
        const delta = Number(p.delta_util || 0);
        return '<div class="wb-drawer__row"><span>' + esc(p.niche) + ' · ' + esc(p.mutation_type) + '</span><b class="' +
          (delta >= 0 ? 'wb-delta-up' : 'wb-delta-down') + '">' + (delta >= 0 ? '+' : '') + delta.toFixed(2) + '%</b></div>';
      }).join('');
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">晋升记录（' + m.promos.length + '）</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section">' + (rowsHtml || '<div class="empty">暂无</div>') + '</div>';
    }
    if (key === 'solutions') {
      const c = m.scored.length;
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">方案库总览</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section">' + rows([
          ['已评测场景', c + ' / 6'],
          ['平均装载率', num(m.avgUtil) + '%'],
          ['平均差距', num(m.avgGap) + ' 百分点'],
          ['累计晋升', m.promos.length + ' 条'],
        ]) + '</div>';
    }
    if (key === 'card:0') {
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">战队平均装载率</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section"><h4>总览</h4>' + rows([
          ['当前均值', num(m.avgUtil) + '%'],
          ['对比守门员', (m.legDelta >= 0 ? '+' : '') + num(m.legDelta) + '%'],
          ['已评测场景', m.active + ' / 6'],
          ['当前代数', '第 ' + m.gen + ' 代'],
        ]) + '</div>';
    }
    if (key === 'card:1') {
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">距物理紧上界差距</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section"><h4>各场景差距明细</h4>' + rows(
          m.scored.map(function (e) { return [esc(e.label_zh || e.niche), num(e.avg_gap_to_ub_pct) + ' 百分点']; })
        ) + '</div>';
    }
    if (key === 'card:2') {
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">已评测特种兵（' + m.active + '/6）</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section"><h4>场景状态</h4>' + rows(
          m.elites.map(function (e) {
            return [esc(e.label_zh || e.niche), e.avg_utilization_pct == null ? '待评测' : (num(e.avg_utilization_pct) + '% · 第 ' + esc(e.generation) + ' 代')];
          })
        ) + '</div>';
    }
    if (key === 'card:3') {
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">刚性履行率与硬约束</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section"><h4>各场景刚性履行</h4>' + rows(
          m.scored.map(function (e) { return [esc(e.label_zh || e.niche), num(e.avg_rigid_pct) + '%']; })
        ) + '</div>';
    }
    if (key === 'card:4') {
      return '<div class="wb-drawer__head"><span class="wb-drawer__title">本周期蒸馏与训练</span>' + closeBtn + '</div>' +
        '<div class="wb-drawer__section"><h4>训练参数</h4>' + rows([
          ['训练轮次', m.train ? (esc(m.train.epoch) + ' / ' + esc(m.train.epochs)) : '—'],
          ['计算设备', m.train ? esc(m.train.device) : '—'],
          ['样本量', m.train && m.train.samples ? String(m.train.samples) : '—'],
          ['验证损失', m.train && m.train.val_loss != null ? num(m.train.val_loss, 4) : '—'],
          ['策略准确率', m.train && m.train.policy_acc != null ? num(m.train.policy_acc * 100) + '%' : '—'],
          ['当前策略模型', m.model ? esc(m.model.model_id) : '—'],
        ]) + '</div>';
    }
    if (key === 'card:5') {
      return drawerContent('promos', m);
    }
    return '<div class="wb-drawer__head"><span class="wb-drawer__title">训练工作台详情</span>' + closeBtn + '</div>' +
      '<div class="wb-drawer__section"><h4>实时遥测</h4>' + rows([
        ['周期', esc(m.live.cycle || 0)],
        ['阶段', esc(m.live.phase_label || m.live.phase || '空闲')],
        ['整周期进度', num(m.live.pct) + '%'],
        ['心跳时间', esc(m.live.updated_at || '—')],
      ]) + '</div>' +
      '<div class="wb-drawer__section"><h4>模型训练</h4>' + rows([
        ['训练轮次', m.train ? (esc(m.train.epoch) + ' / ' + esc(m.train.epochs)) : '—'],
        ['计算设备', m.train ? esc(m.train.device) : '—'],
        ['验证损失', m.train && m.train.val_loss != null ? num(m.train.val_loss, 4) : '—'],
        ['策略准确率', m.train && m.train.policy_acc != null ? num(m.train.policy_acc * 100) + '%' : '—'],
        ['策略模型', m.model ? esc(m.model.model_id) : '—'],
      ]) + '</div>';
  }

  function openDrawer(key, m) {
    state.drawer = key;
    if (!host || !root.document) return;
    const drawer = host.querySelector('#wb-drawer');
    const mask = host.querySelector('.rsi-wb__drawer-mask');
    if (!drawer || !mask) return;
    const html = drawerContent(key, m);
    if (html !== state.drawerHtml) {
      const prevScroll = drawer.scrollTop;
      drawer.innerHTML = html;
      drawer.scrollTop = prevScroll;
      state.drawerHtml = html;
    }
    drawer.classList.add('is-open');
    mask.classList.add('is-open');
  }

  function closeDrawer() {
    state.drawer = null;
    state.drawerHtml = '';
    if (!host || !root.document) return;
    const drawer = host.querySelector('#wb-drawer');
    const mask = host.querySelector('.rsi-wb__drawer-mask');
    if (drawer) drawer.classList.remove('is-open');
    if (mask) mask.classList.remove('is-open');
  }

  function bind() {
    if (!host) return;
    host.addEventListener('click', function (ev) {
      const pt = ev.target.closest('[data-wb-pt]');
      if (pt && host.contains(pt)) {
        state.hoverPt = Number(pt.dataset.wbPt);
        const ch = host.querySelector('#wb-chart');
        if (ch) ch.innerHTML = chart(derive());
        return;
      }
      const t = ev.target.closest('[data-wb-tab],[data-wb-pill],[data-wb-range],[data-wb-open],[data-wb-close],[data-wb-refresh]');
      if (!t || !host.contains(t)) return;
      const m = derive();
      if (t.dataset.wbTab) {
        state.tab = t.dataset.wbTab;
        state.hoverPt = null;
        if (state.tab === 'northstar' && !state.northstar) {
          if (!state.nsLoading) loadNorthStar();
          else renderShell(m);
          return;
        }
        renderShell(m);
        return;
      }
      if (t.dataset.wbPill) { state.pill = t.dataset.wbPill; renderShell(m); return; }
      if (t.dataset.wbRange) {
        state.range = Number(t.dataset.wbRange);
        state.hoverPt = null;
        host.querySelectorAll('[data-wb-range]').forEach(function (b) {
          b.classList.toggle('is-active', Number(b.dataset.wbRange) === state.range);
        });
        const ch = host.querySelector('#wb-chart');
        if (ch) ch.innerHTML = chart(m);
        return;
      }
      if (t.dataset.wbOpen) { openDrawer(t.dataset.wbOpen, m); return; }
      if (t.dataset.wbClose) { closeDrawer(); return; }
      if (t.dataset.wbRefresh) {
        if (state.tab === 'northstar') loadNorthStar();
        else if (typeof onRefresh === 'function') onRefresh();
      }
    });
    host.addEventListener('mouseover', function (ev) {
      const pt = ev.target.closest('[data-wb-pt]');
      if (!pt || !host.contains(pt)) return;
      const idx = Number(pt.dataset.wbPt);
      if (idx === state.hoverPt) return;
      state.hoverPt = idx;
      const ch = host.querySelector('#wb-chart');
      if (ch) ch.innerHTML = chart(derive());
    });
  }

  function syncWorkspaceTab() {
    const ws = host && host.closest && host.closest('.rsi-workspace');
    if (ws) ws.setAttribute('data-rsi-tab', state.tab);
  }

  function renderShell(m) {
    if (!host) return;
    syncWorkspaceTab();
    host.classList.add('is-entering');
    host.innerHTML = shell(m);
    chartWidth = 0;
    observeChart();
    if (state.drawer) openDrawer(state.drawer, m);
    setTimeout(function () { if (host) host.classList.remove('is-entering'); }, 450);
  }

  function pulse(node) {
    if (!node) return;
    node.classList.remove('is-changed');
    void node.offsetWidth;
    node.classList.add('is-changed');
  }

  function patchLive(m) {
    const info = liveInfo(m);
    const dot = host.querySelector('#wb-ldot');
    if (dot) dot.classList.toggle('is-on', info.running);
    const title = host.querySelector('#wb-ltitle');
    if (title) title.textContent = info.title;
    const sub = host.querySelector('#wb-lsub');
    if (sub) sub.textContent = info.sub;
    const bar = host.querySelector('#wb-lbar');
    if (bar) {
      bar.classList.toggle('is-running', info.running);
      const fill = bar.querySelector('i');
      if (fill) fill.style.width = info.pct + '%';
    }
    const pEl = host.querySelector('#wb-lpct');
    if (pEl) pEl.textContent = info.pct.toFixed(0) + '%';
  }

  function patchHealth(m) {
    const slot = host && host.querySelector('#wb-health-slot');
    if (slot) slot.innerHTML = healthStrip(m);
  }

  function update(data) {
    const prevScore = state.lastScore;
    state.data = data;
    const m = derive();
    state.lastScore = Number(m.avgUtil.toFixed(1));
    if (!host) return;
    if (!state.mounted) { renderShell(m); state.mounted = true; bind(); return; }
    const score = host.querySelector('#wb-score');
    if (score) {
      score.textContent = num(m.avgUtil);
      if (prevScore != null && prevScore !== state.lastScore) pulse(score);
    }
    const gauge = host.querySelector('#wb-gauge');
    if (gauge) gauge.innerHTML = viz.gauge(m.avgUtil) + '<span>综合装载指数</span>';
    const status = host.querySelector('#wb-status');
    if (status) status.innerHTML = statusLine(m);
    patchLive(m);
    patchHealth(m);
    const list = cardData(m);
    list.forEach(function (c, i) {
      const valEl = host.querySelector('#wb-c' + i);
      const prev = state.lastCards && state.lastCards[i];
      if (valEl) {
        valEl.innerHTML = esc(c.value) + '<span class="wb-card__unit">' + esc(c.unit) + '</span>';
        if (prev != null && prev !== c.value) pulse(valEl);
      }
      const footEl = host.querySelector('#wb-f' + i);
      if (footEl) footEl.textContent = c.foot;
      const vizEl = host.querySelector('#wb-v' + i);
      if (vizEl) vizEl.innerHTML = c.viz;
    });
    state.lastCards = list.map(function (c) { return c.value; });
    const chartHost = host.querySelector('#wb-chart');
    if (chartHost) chartHost.innerHTML = chart(m);
    const solHost = host.querySelector('#wb-sol');
    if (solHost) solHost.innerHTML = solutions(m);
    const expHost = host.querySelector('.rsi-wb__explore-grid');
    if (expHost) expHost.innerHTML = solutions(m, true);
    const solCount = host.querySelector('#wb-solcount');
    if (solCount) solCount.textContent = String(m.scored.length);
    if (state.drawer) openDrawer(state.drawer, m);
  }

  function mount(container, data, opts) {
    host = container;
    if (host && host.classList) host.classList.add('rsi-wb');
    onRefresh = (opts && opts.onRefresh) || null;
    state = { tab: state.tab || 'live', pill: state.pill || 'all', range: state.range || 25,
      hoverPt: null, drawer: null, data: data, mounted: false, sig: '',
      northstar: state.northstar || null, nsLoading: false, nsError: null };
    update(data);
    if (state.tab === 'northstar') loadNorthStar();
    return { update: update, destroy: function () { if (chartRO) { chartRO.disconnect(); chartRO = null; } if (host && host.classList) host.classList.remove('rsi-wb'); host = null; state.mounted = false; } };
  }

  function renderToString(data) {
    state = { tab: 'live', pill: 'all', range: 25, hoverPt: null, drawer: null, data: data, mounted: false, sig: '', northstar: null, nsLoading: false, nsError: null };
    const m = derive();
    m.pool = m.scored;
    return '<div class="rsi-wb">' + shell(m) + '</div>';
  }

  return { mount: mount, update: update, derive: derive, shell: shell, closeDrawer: closeDrawer, renderToString: renderToString };
});
