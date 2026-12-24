const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '../..');

function makeFakeElement(tag) {
  return {
    tagName: String(tag || 'DIV').toUpperCase(),
    id: '',
    className: '',
    innerHTML: '',
    textContent: '',
    children: [],
    parentNode: null,
    style: {},
    classList: {
      _set: new Set(),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
      toggle(c, force) {
        if (typeof force === 'boolean') force ? this._set.add(c) : this._set.delete(c);
        else this._set.has(c) ? this._set.delete(c) : this._set.add(c);
      },
      contains(c) { return this._set.has(c); }
    },
    setAttribute() {},
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    querySelector() { return null; }
  };
}

test('index.html #hud-algo-select defaults to rsi and groups prototypes', () => {
  const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
  const selectMatch = html.match(/<select id="hud-algo-select"[\s\S]*?<\/select>/);
  assert.ok(selectMatch, '#hud-algo-select must exist');
  const block = selectMatch[0];

  assert.match(block, /<option value="rsi" selected>RSI 自进化引擎（生产默认）<\/option>/);
  const firstOption = block.match(/<option [^>]+>/);
  assert.ok(firstOption && firstOption[0].includes('value="rsi"'), 'first option must be rsi');
  assert.match(block, /<option value="v2">/);
  assert.match(block, /<option value="unified">[^<]*冻结兜底[^<]*<\/option>/);
  assert.match(block, /<option value="auto">/);
  assert.match(block, /<optgroup label="实验原型（仅开发）">[\s\S]*proto_ems[\s\S]*proto_ems_flex6[\s\S]*<\/optgroup>/);
});

test('index.html defaults algorithmMode to rsi and guards non-dev-mode', () => {
  const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
  assert.match(html, /function getEffectiveAlgorithmMode\(\)/);
  assert.match(html, /if \(!isDevModeActive\(\)\) return 'rsi';/);
  assert.match(html, /algorithmMode:\s*getEffectiveAlgorithmMode\(\)/);
  assert.doesNotMatch(html, /algoEl\.value\)\s*\|\|\s*'unified'/);
  assert.match(html, /ph-provenance/);
  assert.match(html, /引擎与快照徽章/);
  assert.match(html, /策略降级提示/);
});

test('DeliveryCard renders engine/snapshot badge and policyError warning', () => {
  const { createDeliveryCard } = require('../src/ui/deliveryCard.js');
  const cardEl = makeFakeElement('aside');
  const fakeDoc = {
    head: makeFakeElement('head'),
    body: makeFakeElement('body'),
    getElementById(id) {
      if (id === 'ux-delivery-card') return cardEl;
      return null;
    },
    createElement(tag) { return makeFakeElement(tag); }
  };
  const card = createDeliveryCard({ document: fakeDoc });

  card.render({
    level: 'green',
    headline: '可发运',
    kpis: { utilPct: 82.5, placedCount: 100, totalRequested: 100, totalWeightKg: 12000, maxWeightKg: 26500 },
    issues: []
  }, {
    provenance: {
      engine: 'rsi',
      algorithmMode: 'rsi',
      snapshotId: 'snap_test_001',
      genomeId: 'gen_test_01',
      policyError: 'fallback to baseline'
    }
  });

  assert.match(cardEl.innerHTML, /dc-provenance/);
  assert.match(cardEl.innerHTML, /engine: rsi/);
  assert.match(cardEl.innerHTML, /mode: rsi/);
  assert.match(cardEl.innerHTML, /snapshot: snap_test_001/);
  assert.match(cardEl.innerHTML, /genome: gen_test_01/);
  assert.match(cardEl.innerHTML, /dc-policy-warn/);
  assert.match(cardEl.innerHTML, /fallback to baseline/);

  card.render({
    level: 'green',
    headline: '可发运',
    kpis: { utilPct: 82.5, placedCount: 100, totalRequested: 100 },
    issues: []
  }, {
    provenance: { engine: 'rsi', algorithmMode: 'rsi', snapshotId: 'snap_ok', genomeId: 'g1', policyError: '' }
  });
  assert.doesNotMatch(cardEl.innerHTML, /dc-policy-warn/);
});

test('orderPlannerRender renders provenance badge and policyError warning', () => {
  require('../src/orderPlannerRender.js');
  const R = globalThis.OrderPlannerRender;
  assert.ok(R && typeof R.renderResult === 'function');

  const resultEl = makeFakeElement('div');
  resultEl.querySelectorAll = () => [];
  const els = { result: resultEl };
  R.renderResult(els, {
    orderId: 'ord-1',
    status: 'complete',
    result: {
      summary: { containerCount: 1, totalCost: 3200, avgUtilizationPct: 84.2, rigidCompletionPct: 100 },
      algorithm_provenance: {
        engine: 'rsi',
        algorithmMode: 'rsi',
        snapshotId: 'snap_multi_01',
        genomeId: 'gen_multi_02',
        policyError: 'policy load degraded'
      },
      containers: [{ index: 1, type: '40HQ', placedCount: 50, utilizationPct: 84.2, gateVerdict: 'PASS', stopOrder: [1] }]
    }
  });

  assert.match(resultEl.innerHTML, /op-provenance/);
  assert.match(resultEl.innerHTML, /engine: rsi/);
  assert.match(resultEl.innerHTML, /snapshot: snap_multi_01/);
  assert.match(resultEl.innerHTML, /genome: gen_multi_02/);
  assert.match(resultEl.innerHTML, /op-policy-warn/);
  assert.match(resultEl.innerHTML, /policy load degraded/);
});

test('orderPlannerUI exposes formal algorithmMode in dev-mode and defaults to rsi', () => {
  const uiCode = fs.readFileSync(path.join(ROOT, 'frontend/src/orderPlannerUI.js'), 'utf8');
  assert.match(uiCode, /id="op-algo-mode"/);
  assert.match(uiCode, /<option value="rsi" selected>/);
  assert.match(uiCode, /allowedModes = \['rsi', 'v2', 'unified', 'auto'\]/);
  assert.doesNotMatch(uiCode, /proto_ems/);
  assert.match(uiCode, /algorithmMode,/);
});
