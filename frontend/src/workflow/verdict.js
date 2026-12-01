/**
 * verdict.js
 * 装柜结果交付体检纯函数：将算柜输出、货单与柜型规格汇总为红/黄/绿发运结论、核心 KPI 与可定位问题列表。
 * 挂载 window.DeliveryVerdict，同时支持 Node CommonJS require。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.DeliveryVerdict = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const num = (v, d) => (Number.isFinite(Number(v)) ? Number(v) : (d !== undefined ? d : 0));
  const r1 = (v) => Math.round(num(v, 0) * 10) / 10;
  const r2 = (v) => Math.round(num(v, 0) * 100) / 100;
  const pick = (...vals) => {
    for (let i = 0; i < vals.length; i++) if (vals[i] !== undefined && vals[i] !== null) return vals[i];
    return undefined;
  };

  function itemPoint(item) {
    if (!item || typeof item !== 'object') return null;
    if (Array.isArray(item.position) && item.position.length >= 3) {
      return { x: num(item.position[0]), y: num(item.position[1]), z: num(item.position[2]) };
    }
    if (item.x !== undefined && item.y !== undefined && item.z !== undefined) {
      return {
        x: num(item.x) + num(item.l || item.length) * 0.5,
        y: num(item.y) + num(item.w || item.width) * 0.5,
        z: num(item.z) + num(item.h || item.height) * 0.5,
      };
    }
    return null;
  }

  function isElastic(item) {
    if (!item || typeof item !== 'object') return false;
    if (item.isElastic === true || item.is_elastic === true) return true;
    const p = String(item.priority || item.type || '').toLowerCase();
    return p === 'elastic' || p === 'filler';
  }

  function computeVerdict(result, manifest, spec) {
    const res = (result && typeof result === 'object') ? result : {};
    const m = (res.metrics && typeof res.metrics === 'object') ? res.metrics : {};
    const gate = (m.delivery_gate && typeof m.delivery_gate === 'object') ? m.delivery_gate : {};
    const placements = Array.isArray(res.placements) ? res.placements : (Array.isArray(res.cargo) ? res.cargo : []);
    const list = Array.isArray(manifest) ? manifest : [];
    const s = (spec && typeof spec === 'object') ? spec : {};

    const utilPct = r2(pick(m.utilization_pct, m.utilization, res.utilization, 0));
    const placedCount = placements.length || Math.round(num(m.placed_count, 0));
    const reqFromManifest = list.reduce((acc, it) => acc + Math.max(0, Math.round(num(pick(it && it.quantity, it && it.qty, 0)))), 0);
    const totalRequested = reqFromManifest > 0 ? reqFromManifest : Math.max(placedCount, Math.round(num(m.total_requested, placedCount)));
    const sumW = placements.reduce((acc, p) => acc + num(pick(p && p.weight_kg, p && p.weight, 0)), 0);
    const totalWeightKg = r1(pick(m.total_weight_kg, res.totalWeightKg, sumW));
    const maxWeightKg = r1(
      s.maxWeightKg || s.max_payload_kg || s.maxWeight ||
      (s.maxPayloadTons ? num(s.maxPayloadTons) * 1000 : 0) || m.max_payload_kg || 0
    );

    const cog = gate.cog || m.cog || res.cog || {};
    const cogOffsetXPct = r1(pick(m.cog_offset_x_pct, cog.long_offset_pct, cog.longOffsetPercent, 0));
    const cogOffsetYPct = r1(pick(m.cog_offset_y_pct, cog.lat_offset_pct, cog.latOffsetPercent, 0));
    const doorSF = r2(pick(
      m.door_safety_factor, m.door_sf,
      m.door_stability && m.door_stability.min_safety_factor,
      m.braking_stability && m.braking_stability.min_braking_safety_factor,
      gate.door_safety_factor, 0
    ));
    const collisions = Math.max(0, Math.round(num(pick(m.collisions, m.collision_count, gate.collisions, 0))));
    const violations = Math.max(0, Math.round(num(pick(
      m.violations, m.violation_count,
      Array.isArray(m.constraint_violations) ? m.constraint_violations.length : undefined,
      gate.violations, 0
    ))));

    const issues = [];
    if (collisions > 0 || violations > 0) {
      const parts = [];
      if (collisions > 0) parts.push('货箱重叠 ' + collisions + ' 处');
      if (violations > 0) parts.push('堆叠/承重违规 ' + violations + ' 项');
      issues.push({
        id: 'issue-collision-violation', type: 'COLLISION_OR_VIOLATION', severity: 'red',
        title: '存在碰撞或装载违规',
        detail: '检测到 ' + parts.join('、') + '，请重新计算或调整货单规则',
        skuId: null, focusPoint: null,
      });
    }

    if (maxWeightKg > 0 && totalWeightKg > maxWeightKg) {
      issues.push({
        id: 'issue-overweight', type: 'OVERWEIGHT', severity: 'red',
        title: '整柜总重超出限重',
        detail: '当前总重 ' + totalWeightKg + ' kg，超出限重 ' + maxWeightKg + ' kg（超重 ' + r1(totalWeightKg - maxWeightKg) + ' kg）',
        skuId: null, focusPoint: { kind: 'cog' },
      });
    }

    if (list.length > 0) {
      const placedBySku = Object.create(null);
      const firstPt = Object.create(null);
      placements.forEach(p => {
        const sid = String((p && (p.sku || p.skuId || p.sku_id)) || '');
        if (!sid) return;
        placedBySku[sid] = (placedBySku[sid] || 0) + 1;
        if (!firstPt[sid]) { const pt = itemPoint(p); if (pt) firstPt[sid] = pt; }
      });
      list.forEach(it => {
        if (!it) return;
        const sid = String(it.sku || it.skuId || it.sku_id || '');
        const req = Math.max(0, Math.round(num(pick(it.quantity, it.qty, 0))));
        if (!sid || req <= 0) return;
        const placed = placedBySku[sid] || 0;
        const gap = req - placed;
        if (gap > 0) {
          const elastic = isElastic(it);
          const label = it.name ? (it.name + ' (' + sid + ')') : sid;
          issues.push({
            id: 'issue-unplaced-' + sid, type: 'UNPLACED_SKU', severity: elastic ? 'yellow' : 'red',
            title: label + ' 缺装 ' + gap + ' 件',
            detail: (elastic ? '弹性补货' : '必装货品') + '计划 ' + req + ' 件，已装 ' + placed + ' 件，缺口 ' + gap + ' 件',
            skuId: sid, focusPoint: firstPt[sid] || null,
          });
        }
      });
    }

    const absX = Math.abs(cogOffsetXPct), absY = Math.abs(cogOffsetYPct);
    if (absX > 20 || absY > 10) {
      issues.push({
        id: 'issue-cog-bias', type: 'COG_BIAS', severity: 'red',
        title: '整柜重心严重偏移',
        detail: '纵向偏移 ' + cogOffsetXPct + '%，横向偏移 ' + cogOffsetYPct + '%，存在偏载运输风险',
        skuId: null, focusPoint: { kind: 'cog' },
      });
    } else if (absX > 12 || absY > 6) {
      issues.push({
        id: 'issue-cog-bias', type: 'COG_BIAS', severity: 'yellow',
        title: '整柜重心轻微偏移',
        detail: '纵向偏移 ' + cogOffsetXPct + '%，横向偏移 ' + cogOffsetYPct + '%，建议关注重货配平',
        skuId: null, focusPoint: { kind: 'cog' },
      });
    }

    if (doorSF > 0 && doorSF < 1.0) {
      issues.push({
        id: 'issue-door-safety', type: 'DOOR_SAFETY', severity: 'red',
        title: '柜门区货物有倾倒风险',
        detail: '开门稳固系数 ' + doorSF + '（低于安全线 1.0），请加固门区或调整封门货品',
        skuId: null, focusPoint: { kind: 'door' },
      });
    } else if (doorSF > 0 && doorSF < 1.3) {
      issues.push({
        id: 'issue-door-safety', type: 'DOOR_SAFETY', severity: 'yellow',
        title: '柜门区稳固度偏低',
        detail: '开门稳固系数 ' + doorSF + '（建议 ≥ 1.3），建议在门区增设充气袋或绑带',
        skuId: null, focusPoint: { kind: 'door' },
      });
    }

    const redCount = issues.filter(x => x.severity === 'red').length;
    const yellowCount = issues.filter(x => x.severity === 'yellow').length;
    const level = redCount > 0 ? 'red' : (yellowCount > 0 ? 'yellow' : 'green');
    const headline = level === 'green'
      ? '可安全发运'
      : (level === 'yellow' ? ('可发运，需注意 ' + issues.length + ' 项') : ('不建议发运，' + redCount + ' 项风险'));

    return {
      level, headline,
      kpis: { utilPct, placedCount, totalRequested, totalWeightKg, maxWeightKg, cogOffsetXPct, cogOffsetYPct, doorSF, collisions, violations },
      issues,
    };
  }

  return { computeVerdict };
});
