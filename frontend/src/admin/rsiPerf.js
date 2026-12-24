(function (root, factory) {
  const mod = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = mod;
  if (root) root.AdminRsiPerf = mod;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const HISTORY = 40; // 2.5s × 40 ≈ 100s
  const PLOT = { x0: 38, x1: 626, y0: 14, y1: 126 };
  const AXIS_FONT_SIZE = 9;
  const ICONS = {
    cpu: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"/></svg>',
    mem: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10v4M12 10v4M17 10v4"/></svg>',
    gpu: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><rect x="2" y="6" width="20" height="12" rx="2"/><circle cx="9" cy="12" r="2.5"/><path d="M15 10h3M15 14h3"/></svg>',
    vram: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M4 7h16v10H4z"/><path d="M8 11h8M8 14h5"/></svg>',
    disk: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg>',
    load: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
  };

  let timer = null;
  let apiRef = null;
  let stopping = false;
  let boundSvg = null;
  const cpuHist = [];
  const gpuHist = [];
  const memHist = [];

  function pct(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(0) + '%' : '—';
  }

  function bar(id, value) {
    const el = root.document && root.document.getElementById(id);
    if (!el) return;
    const n = Math.max(0, Math.min(100, Number(value) || 0));
    el.style.width = n.toFixed(1) + '%';
    el.style.background = n >= 85
      ? 'var(--ui-danger)'
      : (n >= 65 ? 'var(--ui-warning-solid)' : 'linear-gradient(90deg,var(--ui-info),var(--ui-accent))');
  }

  function setText(id, text) {
    const el = root.document && root.document.getElementById(id);
    if (el) el.textContent = text;
  }

  function renderCard() {
    const defs = [
      ['cpu', 'CPU 总利用率', true],
      ['mem', '内存占用', true],
      ['gpu', 'GPU 利用率', true],
      ['vram', '显存占用', true],
      ['disk', '磁盘占用', true],
      ['load', '负载 / 进程', false],
    ];
    const cells = defs.map(function (item) {
      const key = item[0], label = item[1], hasBar = item[2];
      return '<div class="rsi-perf-cell">' +
        '<div class="rsi-perf-cell-head"><span class="rsi-perf-ico">' + ICONS[key] + '</span><span>' + label + '</span></div>' +
        '<b id="rsi-perf-' + key + '">—</b>' +
        '<div class="rsi-perf-sub" id="rsi-perf-' + key + '-sub">采样中…</div>' +
        (hasBar ? '<div class="rsi-progress sm"><span id="rsi-perf-' + key + '-bar" style="width:0%"></span></div>' : '') +
      '</div>';
    }).join('');

    const grids = [100, 75, 50, 25, 0].map(function (v) {
      const y = (PLOT.y1 - (v / 100) * (PLOT.y1 - PLOT.y0)).toFixed(1);
      const cls = v === 0 ? 'rsi-spark-base' : 'rsi-spark-grid';
      const label = (v === 100 || v === 50 || v === 0)
        ? '<text x="30" y="' + (Number(y) + 3).toFixed(1) + '" text-anchor="end" class="rsi-spark-axis" font-size="' + AXIS_FONT_SIZE + '">' + v + '%</text>' : '';
      return '<line x1="' + PLOT.x0 + '" y1="' + y + '" x2="' + PLOT.x1 + '" y2="' + y + '" class="' + cls + '"/>' + label;
    }).join('');

    return '<section class="panel rsi-perf-panel" id="rsi-perf-panel">' +
      '<div class="panel-head">' +
        '<div class="rsi-perf-title"><h2>练功房实时性能</h2><span class="rsi-perf-livepill" id="rsi-perf-source">采样中…</span></div>' +
        '<span class="count" id="rsi-perf-rsi">—</span>' +
      '</div>' +
      '<div class="rsi-perf-grid">' + cells + '</div>' +
      '<div class="rsi-perf-viz">' +
        '<div class="rsi-perf-card rsi-perf-trend">' +
          '<div class="rsi-perf-card-head">' +
            '<div><strong>实时算力走势</strong><span>最近 100 秒 · 悬停查看历史时刻</span></div>' +
            '<div class="rsi-perf-legends">' +
              '<span class="rsi-legend rsi-legend--cpu"><i></i>CPU <b id="rsi-leg-cpu">—</b></span>' +
              '<span class="rsi-legend rsi-legend--mem"><i></i>内存 <b id="rsi-leg-mem">—</b></span>' +
              '<span class="rsi-legend rsi-legend--gpu"><i></i>GPU <b id="rsi-leg-gpu">—</b></span>' +
            '</div>' +
          '</div>' +
          '<div class="rsi-spark-wrap">' +
            '<svg class="rsi-spark" id="rsi-perf-svg" viewBox="0 0 640 148" preserveAspectRatio="xMidYMid meet">' +
              '<defs>' +
                '<linearGradient id="rsiCpuArea" x1="0" y1="0" x2="0" y2="1">' +
                  '<stop offset="0%" stop-color="var(--ui-accent)" stop-opacity="0.24"/>' +
                  '<stop offset="100%" stop-color="var(--ui-accent)" stop-opacity="0"/>' +
                '</linearGradient>' +
                '<linearGradient id="rsiGpuArea" x1="0" y1="0" x2="0" y2="1">' +
                  '<stop offset="0%" stop-color="var(--ui-success)" stop-opacity="0.18"/>' +
                  '<stop offset="100%" stop-color="var(--ui-success)" stop-opacity="0"/>' +
                '</linearGradient>' +
              '</defs>' +
              grids +
              '<text x="' + PLOT.x0 + '" y="142" text-anchor="start" class="rsi-spark-axis" font-size="' + AXIS_FONT_SIZE + '">-100s</text>' +
              '<text x="' + ((PLOT.x0 + PLOT.x1) / 2).toFixed(0) + '" y="142" text-anchor="middle" class="rsi-spark-axis" font-size="' + AXIS_FONT_SIZE + '">-50s</text>' +
              '<text x="' + PLOT.x1 + '" y="142" text-anchor="end" class="rsi-spark-axis" font-size="' + AXIS_FONT_SIZE + '">实时</text>' +
              '<path id="rsi-perf-area-cpu" fill="url(#rsiCpuArea)" d=""></path>' +
              '<path id="rsi-perf-area-gpu" fill="url(#rsiGpuArea)" d=""></path>' +
              '<path id="rsi-perf-spark-cpu" class="rsi-spark-line rsi-spark-cpu" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d=""></path>' +
              '<path id="rsi-perf-spark-gpu" class="rsi-spark-line rsi-spark-gpu" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" d=""></path>' +
              '<path id="rsi-perf-spark-mem" class="rsi-spark-line rsi-spark-mem" fill="none" stroke-width="1.5" stroke-dasharray="4 3" stroke-linecap="round" d=""></path>' +
              '<line id="rsi-perf-cross" class="rsi-spark-cross" x1="-10" y1="' + PLOT.y0 + '" x2="-10" y2="' + PLOT.y1 + '" hidden/>' +
              '<circle id="rsi-perf-halo-cpu" class="rsi-spark-halo" cx="-10" cy="-10" r="7"></circle>' +
              '<circle id="rsi-perf-dot-cpu" class="rsi-spark-dot rsi-spark-dot--cpu" cx="-10" cy="-10" r="3.6"></circle>' +
              '<circle id="rsi-perf-dot-mem" class="rsi-spark-dot rsi-spark-dot--mem" cx="-10" cy="-10" r="3"></circle>' +
              '<circle id="rsi-perf-dot-gpu" class="rsi-spark-dot rsi-spark-dot--gpu" cx="-10" cy="-10" r="3"></circle>' +
            '</svg>' +
            '<div class="rsi-spark-tip" id="rsi-perf-tip" hidden></div>' +
          '</div>' +
        '</div>' +
        '<div class="rsi-perf-card rsi-perf-corebox">' +
          '<div class="rsi-perf-card-head">' +
            '<div><strong>核心负载均衡</strong><span id="rsi-perf-coremeta">等待采样</span></div>' +
            '<span class="rsi-perf-corestat" id="rsi-perf-coreavg">均值 —</span>' +
          '</div>' +
          '<div class="rsi-perf-cores" id="rsi-perf-cores"></div>' +
        '</div>' +
      '</div>' +
    '</section>';
  }

  function smoothPath(coords) {
    if (!coords.length) return '';
    let d = 'M' + coords[0][0].toFixed(1) + ',' + coords[0][1].toFixed(1);
    for (let i = 1; i < coords.length; i += 1) {
      const p0 = coords[i - 1], p1 = coords[i];
      const mx = ((p0[0] + p1[0]) / 2).toFixed(1);
      d += ' C' + mx + ',' + p0[1].toFixed(1) + ' ' + mx + ',' + p1[1].toFixed(1) + ' ' + p1[0].toFixed(1) + ',' + p1[1].toFixed(1);
    }
    return d;
  }

  function coordsFor(values) {
    const pts = values.length === 1 ? [values[0], values[0]] : values;
    const n = Math.max(pts.length - 1, 1);
    return pts.map(function (v, i) {
      const clamped = Math.max(0, Math.min(100, Number(v) || 0));
      return [PLOT.x0 + (i / n) * (PLOT.x1 - PLOT.x0), PLOT.y1 - (clamped / 100) * (PLOT.y1 - PLOT.y0)];
    });
  }

  function plotSeries(lineId, areaId, dotId, haloId, values) {
    const doc = root.document;
    if (!doc || !values.length) return;
    const lineEl = doc.getElementById(lineId);
    if (!lineEl) return;
    const coords = coordsFor(values);
    const d = smoothPath(coords);
    lineEl.setAttribute('d', d);
    const last = coords[coords.length - 1];
    if (areaId) {
      const areaEl = doc.getElementById(areaId);
      if (areaEl) areaEl.setAttribute('d', d + ' L' + last[0].toFixed(1) + ',' + PLOT.y1 + ' L' + coords[0][0].toFixed(1) + ',' + PLOT.y1 + ' Z');
    }
    if (dotId) {
      const dotEl = doc.getElementById(dotId);
      if (dotEl) { dotEl.setAttribute('cx', last[0].toFixed(1)); dotEl.setAttribute('cy', last[1].toFixed(1)); }
    }
    if (haloId) {
      const haloEl = doc.getElementById(haloId);
      if (haloEl) { haloEl.setAttribute('cx', last[0].toFixed(1)); haloEl.setAttribute('cy', last[1].toFixed(1)); }
    }
  }

  function bindHover() {
    const doc = root.document;
    const svg = doc && doc.getElementById('rsi-perf-svg');
    if (!svg || svg === boundSvg) return;
    boundSvg = svg;
    const cross = doc.getElementById('rsi-perf-cross');
    const tip = doc.getElementById('rsi-perf-tip');
    svg.addEventListener('mousemove', function (ev) {
      if (!cpuHist.length || !cross || !tip) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width) return;
      const vx = ((ev.clientX - rect.left) / rect.width) * 640;
      const ratio = Math.max(0, Math.min(1, (vx - PLOT.x0) / (PLOT.x1 - PLOT.x0)));
      const idx = Math.round(ratio * Math.max(0, cpuHist.length - 1));
      const x = PLOT.x0 + (cpuHist.length > 1 ? (idx / (cpuHist.length - 1)) : 1) * (PLOT.x1 - PLOT.x0);
      cross.setAttribute('x1', x.toFixed(1));
      cross.setAttribute('x2', x.toFixed(1));
      cross.removeAttribute('hidden');
      const secAgo = Math.round((cpuHist.length - 1 - idx) * 2.5);
      tip.textContent = (secAgo === 0 ? '实时' : '-' + secAgo + 's') +
        ' · CPU ' + pct(cpuHist[idx]) + ' · 内存 ' + pct(memHist[idx]) + ' · GPU ' + pct(gpuHist[idx]);
      tip.hidden = false;
    });
    svg.addEventListener('mouseleave', function () {
      if (cross) cross.setAttribute('hidden', '');
      if (tip) tip.hidden = true;
    });
  }

  function update(payload) {
    const perf = (payload && payload.perf) || {};
    const m = perf.metrics || {};
    const cpu = m.cpu || {};
    const mem = m.mem || {};
    const gpu = m.gpu || null;
    const disk = m.disk || {};
    const rsi = m.rsi || {};

    setText('rsi-perf-source', perf.ok
      ? (perf.label || perf.source || '') + ' · ' + (m.host || '') + ' · ' + (perf.sampled_at || '').slice(11, 19)
      : '采集失败：' + (perf.error || '未知错误'));
    if (!perf.ok) return;

    setText('rsi-perf-cpu', pct(cpu.total_pct));
    setText('rsi-perf-cpu-sub', (cpu.count || 0) + ' 逻辑核心');
    bar('rsi-perf-cpu-bar', cpu.total_pct);

    setText('rsi-perf-mem', pct(mem.used_pct));
    setText('rsi-perf-mem-sub', (Number(mem.used_gb) || 0).toFixed(1) + ' / ' + (Number(mem.total_gb) || 0).toFixed(0) + ' GB');
    bar('rsi-perf-mem-bar', mem.used_pct);

    if (gpu) {
      setText('rsi-perf-gpu', pct(gpu.util_pct));
      setText('rsi-perf-gpu-sub', gpu.name || '加速卡在线');
      bar('rsi-perf-gpu-bar', gpu.util_pct);
      const vramPct = Number(gpu.mem_total_mb) > 0 ? (Number(gpu.mem_used_mb) / Number(gpu.mem_total_mb)) * 100 : 0;
      setText('rsi-perf-vram', pct(vramPct));
      setText('rsi-perf-vram-sub', (Number(gpu.mem_used_mb) || 0).toFixed(0) + ' / ' + (Number(gpu.mem_total_mb) || 0).toFixed(0) + ' MB' +
        (gpu.temp_c != null ? ' · ' + gpu.temp_c + '°C' : ''));
      bar('rsi-perf-vram-bar', vramPct);
      gpuHist.push(Number(gpu.util_pct) || 0);
    } else {
      setText('rsi-perf-gpu', '0%');
      setText('rsi-perf-gpu-sub', '未检测到独立 GPU');
      bar('rsi-perf-gpu-bar', 0);
      setText('rsi-perf-vram', '—');
      setText('rsi-perf-vram-sub', '使用统一内存 / CPU');
      bar('rsi-perf-vram-bar', 0);
      gpuHist.push(0);
    }

    setText('rsi-perf-disk', pct(disk.used_pct));
    setText('rsi-perf-disk-sub', (Number(disk.free_gb) || 0).toFixed(0) + ' GB 可用 / ' + (Number(disk.total_gb) || 0).toFixed(0) + ' GB');
    bar('rsi-perf-disk-bar', disk.used_pct);

    const load = cpu.load || [0, 0, 0];
    setText('rsi-perf-load', Number(load[0] || 0).toFixed(2));
    setText('rsi-perf-load-sub', '5分钟均值 ' + Number(load[1] || 0).toFixed(2) + ' · ' + (m.procs || 0) + ' 进程');

    const cores = (cpu.cores || []).map(Number);
    const peak = cores.length ? Math.max.apply(null, cores) : 0;
    const avgCore = cores.length ? cores.reduce(function (a, b) { return a + b; }, 0) / cores.length : 0;
    setText('rsi-perf-coremeta', cores.length ? (cores.length + ' 核 · 峰值 ' + peak.toFixed(0) + '%') : '暂无分核数据');
    setText('rsi-perf-coreavg', cores.length ? ('均值 ' + avgCore.toFixed(0) + '%') : '均值 —');
    const coresEl = root.document && root.document.getElementById('rsi-perf-cores');
    if (coresEl) {
      coresEl.innerHTML = cores.length ? cores.map(function (v, idx) {
        const n = Math.max(0, Math.min(100, Number(v) || 0));
        const tone = n >= 85 ? 'is-hot' : (n >= 65 ? 'is-warm' : 'is-cool');
        return '<div class="rsi-core-col" title="核心 #' + idx + ' · ' + n.toFixed(0) + '%">' +
          '<div class="rsi-core-track"><i class="' + tone + '" style="height:' + Math.max(6, n).toFixed(0) + '%"></i></div>' +
          '<span class="rsi-core-idx">' + idx + '</span></div>';
      }).join('') : '<div class="empty">暂无分核采样</div>';
    }

    const d = rsi.daemon;
    const last = rsi.last_run;
    const daemonStatus = d ? (d.status === 'running' ? '运行中' : (d.status === 'idle' ? '空闲' : d.status)) : '未启动';
    setText('rsi-perf-rsi', '守护进程 ' + (d ? ('第' + d.cycle + '周期 · ' + daemonStatus) : '空闲') +
      ' · 快照 ' + (rsi.snapshots || 0) + ' · 算子 ' + (rsi.operators || 0) + ' · 报告 ' + (rsi.reports || 0) +
      (last ? (' · 测试 ' + last.passed + '通过/' + last.failed + '失败') : ''));

    cpuHist.push(Number(cpu.total_pct) || 0);
    memHist.push(Number(mem.used_pct) || 0);
    while (cpuHist.length > HISTORY) { cpuHist.shift(); gpuHist.shift(); memHist.shift(); }

    setText('rsi-leg-cpu', pct(cpu.total_pct));
    setText('rsi-leg-mem', pct(mem.used_pct));
    setText('rsi-leg-gpu', gpu ? pct(gpu.util_pct) : '0%');

    bindHover();
    plotSeries('rsi-perf-spark-cpu', 'rsi-perf-area-cpu', 'rsi-perf-dot-cpu', 'rsi-perf-halo-cpu', cpuHist);
    plotSeries('rsi-perf-spark-gpu', 'rsi-perf-area-gpu', 'rsi-perf-dot-gpu', null, gpuHist);
    plotSeries('rsi-perf-spark-mem', null, 'rsi-perf-dot-mem', null, memHist);
  }

  async function tick() {
    if (stopping || !apiRef) return;
    try {
      const payload = await apiRef.rsiPerf();
      update(payload);
    } catch (err) {
      setText('rsi-perf-source', '采集失败：' + ((err && err.message) || '未知错误'));
    }
    if (!stopping) timer = setTimeout(tick, 2500);
  }

  function start(api) {
    apiRef = api || apiRef;
    if (!apiRef) return;
    if (timer) { clearTimeout(timer); timer = null; }
    stopping = false;
    tick();
  }

  function stop() {
    stopping = true;
    if (timer) { clearTimeout(timer); timer = null; }
  }

  return { renderCard, update, start, stop };
});
