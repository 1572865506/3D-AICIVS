(function (root, factory) {
  const mod = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = mod;
  if (root) root.AdminRsiMicroViz = mod;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, Number(v) || 0)); }
  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  /* ---- 半圆刻度盘：响应式 viewBox + 放射刻度 + 进度弧 + 指针 ---- */
  function gauge(score, opts) {
    const o = opts || {};
    const size = o.size || 168;
    const h = Math.round(size * 0.64);
    const value = clamp(score, 0, 100);
    const cx = size / 2;
    const cy = size * 0.54;
    const r = size * 0.4;
    const start = Math.PI, end = 0;
    const angle = start + (end - start) * (value / 100);
    const pt = function (a, rad) { return [cx + Math.cos(a) * rad, cy - Math.sin(a) * rad]; };
    const arc = function (a0, a1, rad) {
      const [x0, y0] = pt(a0, rad);
      const [x1, y1] = pt(a1, rad);
      const large = Math.abs(a1 - a0) > Math.PI ? 1 : 0;
      return 'M' + x0.toFixed(2) + ',' + y0.toFixed(2) + ' A' + rad + ',' + rad +
        ' 0 ' + large + ' 1 ' + x1.toFixed(2) + ',' + y1.toFixed(2);
    };
    let ticks = '';
    for (let i = 0; i <= 40; i += 1) {
      const a = start + (end - start) * (i / 40);
      const major = i % 5 === 0;
      const [x0, y0] = pt(a, r + (major ? 7 : 4));
      const [x1, y1] = pt(a, r + (major ? 13 : 9));
      ticks += '<line x1="' + x0.toFixed(1) + '" y1="' + y0.toFixed(1) + '" x2="' + x1.toFixed(1) +
        '" y2="' + y1.toFixed(1) + '" stroke="' + (major ? '#94a3b8' : '#cbd5e1') +
        '" stroke-width="' + (major ? 1.2 : 0.7) + '" stroke-linecap="round"/>';
    }
    const [nx, ny] = pt(angle, r - 16);
    return '<svg class="wb-viz-svg" viewBox="0 0 ' + size + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
      '<path d="' + arc(start, end, r) + '" fill="none" stroke="#e2e8f0" stroke-width="7" stroke-linecap="round"/>' +
      (value > 0 ? '<path d="' + arc(start, angle, r) + '" fill="none" stroke="url(#wbGaugeGrad)" stroke-width="7" stroke-linecap="round"/>' : '') +
      '<defs><linearGradient id="wbGaugeGrad" x1="0" y1="0" x2="1" y2="0">' +
      '<stop offset="0%" stop-color="#38bdf8"/><stop offset="100%" stop-color="#2563eb"/></linearGradient></defs>' +
      ticks +
      '<line class="wb-gauge-needle" x1="' + cx + '" y1="' + cy + '" x2="' + nx.toFixed(2) + '" y2="' + ny.toFixed(2) +
      '" stroke="#0f172a" stroke-width="2" stroke-linecap="round"/>' +
      '<circle cx="' + cx + '" cy="' + cy + '" r="4.5" fill="#0f172a"/>' +
      '<circle cx="' + cx + '" cy="' + cy + '" r="1.8" fill="#fff"/>' +
      '<text x="' + (cx - r).toFixed(1) + '" y="' + (cy + 15) + '" text-anchor="middle" fill="#94a3b8" font-size="10">0</text>' +
      '<text x="' + (cx + r).toFixed(1) + '" y="' + (cy + 15) + '" text-anchor="middle" fill="#94a3b8" font-size="10">100</text></svg>';
  }

  /* ---- 横向节点进度线（真实百分比实线 + 5 档节点） ---- */
  function nodeProgress(pct, opts) {
    const o = opts || {};
    const w = o.width || 96;
    const n = o.nodes || 5;
    const v = clamp(pct, 0, 100);
    const fillX = 4 + (v / 100) * (w - 8);
    let s = '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' 20" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
      '<line x1="4" y1="10" x2="' + (w - 4) + '" y2="10" stroke="currentColor" stroke-opacity="0.3" stroke-width="2.2" stroke-linecap="round"/>' +
      '<line x1="4" y1="10" x2="' + fillX.toFixed(1) + '" y2="10" stroke="currentColor" stroke-opacity="0.95" stroke-width="2.2" stroke-linecap="round"/>';
    for (let i = 0; i < n; i += 1) {
      const x = 4 + (i / (n - 1)) * (w - 8);
      const threshold = ((i + 1) / n) * 100;
      const on = v >= threshold - 12;
      s += '<circle cx="' + x.toFixed(1) + '" cy="10" r="' + (on ? 3.5 : 2.3) + '" fill="currentColor" fill-opacity="' +
        (on ? '1' : '0.42') + '"/>';
    }
    return s + '</svg>';
  }

  /* ---- 垂直均衡器柱状图（仅绘制真实数据，无数据显基线） ---- */
  function eqBars(values, opts) {
    const o = opts || {};
    const w = o.width || 88;
    const h = o.height || 38;
    const vals = (values || []).slice(0, 8).map(function (v) { return Math.max(0, Number(v) || 0); });
    if (!vals.length) {
      return '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
        '<line x1="2" y1="' + (h - 4) + '" x2="' + (w - 2) + '" y2="' + (h - 4) + '" stroke="currentColor" stroke-opacity="0.2" stroke-width="2" stroke-linecap="round"/></svg>';
    }
    const max = Math.max.apply(null, vals.concat([1]));
    const gap = 3;
    const bw = Math.max(4, (w - gap * (vals.length - 1)) / vals.length);
    let s = '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">';
    vals.forEach(function (v, i) {
      const bh = Math.max(4, (v / max) * (h - 4));
      const x = i * (bw + gap);
      s += '<rect x="' + x.toFixed(1) + '" y="' + (h - bh).toFixed(1) + '" width="' + bw.toFixed(1) +
        '" height="' + bh.toFixed(1) + '" rx="2.5" fill="var(--ui-accent)" fill-opacity="' +
        (i === vals.length - 1 ? '0.95' : '0.35') + '"/>';
    });
    return s + '</svg>';
  }

  /* ---- 圆点阵（活跃特种兵数） ---- */
  function dots(filled, total, opts) {
    const o = opts || {};
    const n = total || 6;
    const w = o.width || 84;
    const size = w / n;
    let s = '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' 18" preserveAspectRatio="xMidYMid meet" aria-hidden="true">';
    for (let i = 0; i < n; i += 1) {
      const on = i < clamp(filled, 0, n);
      s += '<circle cx="' + (size * (i + 0.5)).toFixed(1) + '" cy="9" r="' + (on ? 4.4 : 3.4) +
        '" fill="' + (on ? '#0f172a' : 'none') + '" stroke="' + (on ? '#0f172a' : '#cbd5e1') + '" stroke-width="1.3"/>';
    }
    return s + '</svg>';
  }

  /* ---- 状态胶囊 ---- */
  function statusPill(text, tone) {
    const ok = tone !== 'warn';
    return '<span class="wb-status-pill ' + (ok ? 'is-ok' : 'is-warn') + '"><i></i>' + esc(text) + '</span>';
  }

  /* ---- 训练进度环（数据驱动 epoch 占比） ---- */
  function progressRing(pct) {
    const r = 16;
    const c = 2 * Math.PI * r;
    const v = clamp(pct, 0, 100);
    const offset = c * (1 - v / 100);
    return '<svg class="wb-viz-svg" viewBox="0 0 42 42" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
      '<circle cx="21" cy="21" r="' + r + '" fill="none" stroke="currentColor" stroke-opacity="0.14" stroke-width="4"/>' +
      '<circle cx="21" cy="21" r="' + r + '" fill="none" stroke="var(--ui-accent)" stroke-width="4" stroke-linecap="round"' +
      ' stroke-dasharray="' + c.toFixed(1) + '" stroke-dashoffset="' + offset.toFixed(1) + '" transform="rotate(-90 21 21)"/>' +
      '<text x="21" y="24" text-anchor="middle" fill="var(--ui-text-primary)" font-size="10" font-weight="600">' +
      Math.round(v) + '%</text></svg>';
  }

  /* ---- 晋升增益微柱（数据驱动最近晋升 delta） ---- */
  function promoBars(deltas, opts) {
    const o = opts || {};
    const w = o.width || 88;
    const h = o.height || 38;
    const list = (deltas || []).slice(0, 8).map(function (d) { return Math.max(0.05, Math.abs(Number(d) || 0)); });
    if (!list.length) {
      return '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
        '<line x1="2" y1="' + (h - 4) + '" x2="' + (w - 2) + '" y2="' + (h - 4) + '" stroke="currentColor" stroke-opacity="0.2" stroke-width="2" stroke-linecap="round"/></svg>';
    }
    const max = Math.max.apply(null, list.concat([0.5]));
    const gap = 4;
    const bw = Math.min(10, Math.max(4, (w - gap * (list.length - 1)) / list.length));
    const startX = w - (list.length * bw + (list.length - 1) * gap);
    let s = '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">';
    list.forEach(function (v, i) {
      const bh = Math.max(5, (v / max) * (h - 6));
      const x = startX + i * (bw + gap);
      s += '<rect x="' + x.toFixed(1) + '" y="' + (h - bh).toFixed(1) + '" width="' + bw.toFixed(1) +
        '" height="' + bh.toFixed(1) + '" rx="3" fill="var(--ui-success)" fill-opacity="' +
        (i === 0 ? '0.95' : (0.35 + (1 - i / list.length) * 0.45).toFixed(2)) + '"/>';
    });
    return s + '</svg>';
  }

  /* ---- 悬浮短横线区间图（随真实容器宽度自适应 + 悬停/点击切换节点） ---- */
  function dashRange(points, opts) {
    const o = opts || {};
    const w = Math.max(300, Math.round(Number(o.width) || 520));
    const h = Math.max(160, Math.round(Number(o.height) || 200));
    const data = (points || []).map(function (p) {
      return { value: Number(p.value) || 0, label: p.label || '', xLabel: p.xLabel || '', delta: p.delta };
    });
    if (!data.length) {
      return '<div class="wb-empty">暂无代际实测数据，启动参数进化或蒸馏后自动绘制趋势</div>';
    }
    const padL = 38, padR = 16, padT = 56, padB = 26;
    const iw = w - padL - padR;
    const ih = h - padT - padB;
    const rawMin = Math.min.apply(null, data.map(function (d) { return d.value; }));
    const rawMax = Math.max.apply(null, data.map(function (d) { return d.value; }));
    const padVal = Math.max(0.5, (rawMax - rawMin) * 0.15);
    const min = Math.max(0, rawMin - padVal);
    const max = Math.min(100, rawMax + padVal);
    const span = Math.max(1e-6, max - min);
    const stepX = data.length > 1 ? iw / (data.length - 1) : 0;
    const highlight = o.highlight == null ? data.length - 1 : Math.max(0, Math.min(data.length - 1, o.highlight));
    const hitW = Math.max(8, Math.min(40, stepX || 36));
    const dashHalf = data.length > 30 ? Math.max(2.5, Math.min(5, stepX * 0.36)) : Math.max(5, Math.min(10, (stepX || 24) * 0.32));
    const dense = data.length > 28;

    let s = '<svg class="wb-dash-svg" width="100%" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">' +
      '<defs><linearGradient id="wbDashArea" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="#2563eb" stop-opacity="0.12"/>' +
      '<stop offset="100%" stop-color="#2563eb" stop-opacity="0"/></linearGradient></defs>';
    // Y 轴参考刻度（高/中/低）
    [0, 0.5, 1].forEach(function (t) {
      const y = padT + ih * (1 - t);
      const val = (min + span * t).toFixed(1);
      s += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (w - padR) + '" y2="' + y.toFixed(1) +
        '" stroke="currentColor" stroke-opacity="' + (t === 0 ? '0.22' : '0.09') + '" stroke-width="0.8"' +
        (t > 0 ? ' stroke-dasharray="3 4"' : '') + '/>' +
        '<text x="' + (padL - 6) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" fill="#94a3b8" font-size="10">' + val + '%</text>';
    });
    // 50 代密集或常规节点均绘制柔和趋势连线，便于一眼读出走势
    if (data.length >= 2) {
      const ptsXY = data.map(function (d, i) {
        return [padL + i * stepX, padT + ih - ((d.value - min) / span) * ih];
      });
      let pathD = 'M' + ptsXY[0][0].toFixed(1) + ',' + ptsXY[0][1].toFixed(1);
      for (let i = 1; i < ptsXY.length; i += 1) {
        const p0 = ptsXY[i - 1], p1 = ptsXY[i];
        const mx = ((p0[0] + p1[0]) / 2).toFixed(1);
        pathD += ' C' + mx + ',' + p0[1].toFixed(1) + ' ' + mx + ',' + p1[1].toFixed(1) + ' ' + p1[0].toFixed(1) + ',' + p1[1].toFixed(1);
      }
      const areaD = pathD + ' L' + ptsXY[ptsXY.length - 1][0].toFixed(1) + ',' + (h - padB) + ' L' + ptsXY[0][0].toFixed(1) + ',' + (h - padB) + ' Z';
      s += '<path d="' + areaD + '" fill="url(#wbDashArea)"/>' +
        '<path d="' + pathD + '" fill="none" stroke="#2563eb" stroke-opacity="' + (dense ? '0.55' : '0.32') + '" stroke-width="' + (dense ? '1.6' : '1.3') + '"/>';
    }
    // X 轴纵虚线与代际标签
    const labelStep = Math.max(1, Math.ceil(data.length / Math.max(3, Math.floor(iw / 68))));
    data.forEach(function (d, i) {
      const x = data.length === 1 ? padL + iw / 2 : padL + i * stepX;
      const y = padT + ih - ((d.value - min) / span) * ih;
      const active = i === highlight;
      const showTick = !dense || i % labelStep === 0 || i === data.length - 1;
      if (showTick) {
        s += '<line x1="' + x.toFixed(1) + '" y1="' + (padT - 6) + '" x2="' + x.toFixed(1) +
          '" y2="' + (h - padB) + '" stroke="currentColor" stroke-opacity="0.09" stroke-width="0.8" stroke-dasharray="2 4"/>';
      }
      if (i % labelStep === 0 || i === data.length - 1) {
        s += '<text x="' + x.toFixed(1) + '" y="' + (h - 8) + '" text-anchor="middle" fill="#94a3b8" font-size="10">' +
          esc(d.xLabel || ('#' + (i + 1))) + '</text>';
      }
      s += '<g class="wb-dash-pt" data-wb-pt="' + i + '">' +
        '<rect class="wb-dash-hit" x="' + (x - hitW / 2).toFixed(1) + '" y="' + (padT - 8) + '" width="' + hitW.toFixed(1) +
        '" height="' + (ih + 14) + '" fill="transparent"/>' +
        '<line x1="' + (x - dashHalf).toFixed(1) + '" y1="' + y.toFixed(1) + '" x2="' + (x + dashHalf).toFixed(1) +
        '" y2="' + y.toFixed(1) + '" stroke="' + (active ? '#0f172a' : 'currentColor') + '" stroke-opacity="' +
        (active ? '1' : (dense ? '0.52' : '0.42')) + '" stroke-width="' + (active ? 3 : (dense ? 1.8 : 2.2)) + '" stroke-linecap="round"/>';
      if (active) {
        s += '<circle cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="3.8" fill="#2563eb" stroke="#fff" stroke-width="2"/>';
      }
      s += '</g>';
    });
    const hi = data[highlight];
    const hx = data.length === 1 ? padL + iw / 2 : padL + highlight * stepX;
    const hy = padT + ih - ((hi.value - min) / span) * ih;
    const boxW = 164, boxH = 44;
    const bx = Math.min(Math.max(padL, hx - boxW / 2), w - boxW - 4);
    const by = 4;
    const deltaText = hi.delta == null
      ? (hi.label || '基准节点')
      : ((Number(hi.delta) >= 0 ? '+' : '') + Number(hi.delta).toFixed(2) + '% · ' + (hi.label || '较上代'));
    s += '<line x1="' + hx.toFixed(1) + '" y1="' + (by + boxH).toFixed(1) + '" x2="' + hx.toFixed(1) +
      '" y2="' + (hy - 5).toFixed(1) + '" stroke="currentColor" stroke-opacity="0.35" stroke-width="0.9" stroke-dasharray="2 3"/>' +
      '<rect x="' + bx.toFixed(1) + '" y="' + by.toFixed(1) + '" width="' + boxW + '" height="' + boxH +
      '" rx="10" fill="#fff" stroke="#e2e8f0" />' +
      '<text x="' + (bx + 10).toFixed(1) + '" y="' + (by + 18).toFixed(1) + '" fill="#0f172a" font-size="13" font-weight="600">' +
      esc(hi.value.toFixed(2)) + '%</text>' +
      '<text x="' + (bx + 10).toFixed(1) + '" y="' + (by + 34).toFixed(1) + '" fill="#64748b" font-size="10">' +
      esc(deltaText.slice(0, 22)) + '</text>';
    return s + '</svg>';
  }

  /* ---- 面积折线（方案卡自适应铺满中腰） ---- */
  function area(points, colour) {
    const w = 220, h = 48;
    const vals = (points || []).map(Number).filter(Number.isFinite);
    if (vals.length < 2) return '';
    const min = Math.min.apply(null, vals);
    const max = Math.max.apply(null, vals);
    const span = Math.max(0.5, max - min);
    const step = w / (vals.length - 1);
    let line = '';
    vals.forEach(function (v, i) {
      const x = (i * step).toFixed(1);
      const y = (h - 6 - ((v - min) / span) * (h - 14)).toFixed(1);
      line += (i === 0 ? 'M' : ' L') + x + ',' + y;
    });
    const fill = line + ' L' + w + ',' + h + ' L0,' + h + ' Z';
    return '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true">' +
      '<path d="' + fill + '" fill="' + (colour || 'currentColor') + '" fill-opacity="0.24"/>' +
      '<path d="' + line + '" fill="none" stroke="currentColor" stroke-opacity="0.92" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  }

  /* ---- 方案卡真实三维能力条（自适应撑满宽度：利用率 / 紧上界接近度 / 刚性） ---- */
  function nicheBars(e) {
    const w = 220, h = 48;
    const util = clamp(e.avg_utilization_pct || 0, 0, 100);
    const tight = clamp(100 - (Number(e.avg_gap_to_ub_pct) || 0) * 5, 10, 100);
    const rigid = clamp(e.avg_rigid_pct || 0, 0, 100);
    const rows = [
      { label: '利用', val: util, op: 0.94 },
      { label: '逼近', val: tight, op: 0.78 },
      { label: '刚性', val: rigid, op: 0.64 },
    ];
    let s = '<svg class="wb-viz-svg" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="xMidYMid meet" aria-hidden="true">';
    rows.forEach(function (row, i) {
      const y = 6 + i * 15;
      const trackX = 32;
      const trackW = w - trackX - 4;
      const bw = Math.max(8, (row.val / 100) * trackW);
      s += '<text x="0" y="' + (y + 6) + '" fill="currentColor" fill-opacity="0.82" font-size="9.5">' + row.label + '</text>' +
        '<rect x="' + trackX + '" y="' + y + '" width="' + trackW + '" height="6" rx="3" fill="currentColor" fill-opacity="0.18"/>' +
        '<rect x="' + trackX + '" y="' + y + '" width="' + bw.toFixed(1) + '" height="6" rx="3" fill="currentColor" fill-opacity="' + row.op + '"/>';
    });
    return s + '</svg>';
  }

  return { gauge, nodeProgress, eqBars, dots, statusPill, progressRing, promoBars, nicheBars, dashRange, area, esc };
});
