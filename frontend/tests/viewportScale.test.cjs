const test = require('node:test');
const assert = require('node:assert/strict');
const vs = require('../src/core/viewportScale.js');

test('1920x1080 基准分辨率自动映射为 1x (1rem = 16px)', () => {
  const s = vs.computeScale(1920, 1080, 'auto');
  assert.equal(s.scale, 1);
  assert.equal(s.tier, '1x');
  assert.equal(s.rootFontPx, 16);
});

test('2K/4K/5K/6K/8K 自动映射到 1.5x/2x/3x/4x', () => {
  const qhd = vs.computeScale(2560, 1440, 'auto');
  assert.equal(qhd.scale, 1.5);
  assert.equal(qhd.tier, '1.5x');
  assert.equal(qhd.rootFontPx, 24);

  const uhd4k = vs.computeScale(3840, 2160, 'auto');
  assert.equal(uhd4k.scale, 2);
  assert.equal(uhd4k.tier, '2x');
  assert.equal(uhd4k.rootFontPx, 32);

  const k5 = vs.computeScale(5120, 2880, 'auto');
  assert.equal(k5.scale, 3);
  assert.equal(k5.tier, '3x');

  const k6 = vs.computeScale(5760, 3240, 'auto');
  assert.equal(k6.scale, 3);
  assert.equal(k6.tier, '3x');
  assert.equal(k6.rootFontPx, 48);

  const k8 = vs.computeScale(7680, 4320, 'auto');
  assert.equal(k8.scale, 4);
  assert.equal(k8.tier, '4x');
  assert.equal(k8.rootFontPx, 64);
});

test('小屏视口 (1280x720 / 1366x768 / 1440x900 / 1536x864) 固定 1x，不再缩小', () => {
  [[1280, 720], [1366, 768], [1440, 900], [1536, 864]].forEach(([w, h]) => {
    const s = vs.computeScale(w, h, 'auto');
    assert.equal(s.scale, 1, `${w}x${h} 应固定 1x`);
    assert.equal(s.tier, '1x', `${w}x${h} 档位应为 1x`);
    assert.equal(s.rootFontPx, 16, `${w}x${h} 根字号应为 16px`);
  });
  assert.equal(vs.normalizeMode('0.85'), null, '旧紧凑倍率 0.85 应被视为非法模式');
});

test('布局档位按缩放后的设计像素宽度/高度判定', () => {
  const hd = vs.computeScale(1366, 768, 'auto');
  assert.equal(hd.layout, 'narrow');
  assert.equal(hd.layoutH, 'short');

  const wxga = vs.computeScale(1536, 864, 'auto');
  assert.equal(wxga.layout, 'regular');
  assert.equal(wxga.layoutH, 'normal');

  const fhd = vs.computeScale(1920, 1080, 'auto');
  assert.equal(fhd.layout, 'wide');
  assert.equal(fhd.layoutH, 'normal');

  const qhd = vs.computeScale(2560, 1440, 'auto');
  assert.equal(qhd.scale, 1.5);
  assert.equal(qhd.layoutW, 1707);
  assert.equal(qhd.layout, 'regular');

  const uhd = vs.computeScale(3840, 2160, 'auto');
  assert.equal(uhd.scale, 2);
  assert.equal(uhd.layout, 'wide');

  const tiny = vs.computeScale(1000, 700, 'auto');
  assert.equal(tiny.layout, 'mini');

  const forced = vs.computeScale(1920, 1080, '2');
  assert.equal(forced.layoutW, 960);
  assert.equal(forced.layout, 'mini');

  assert.deepEqual(vs.computeLayout(1760, 860), { layout: 'wide', layoutH: 'normal', layoutW: 1760, layoutHeight: 860 });
  assert.equal(vs.computeLayout(1759, 859).layout, 'regular');
  assert.equal(vs.computeLayout(1759, 859).layoutH, 'short');
  assert.equal(vs.computeLayout(1440, 1080).layout, 'regular');
  assert.equal(vs.computeLayout(1439, 1080).layout, 'narrow');
  assert.equal(vs.computeLayout(1024, 1080).layout, 'narrow');
  assert.equal(vs.computeLayout(1023, 1080).layout, 'mini');
  assert.equal(vs.LAYOUT_TABLE.length, 4);
});

test('apply() 在 <html> 上写入 data-layout / data-layout-h 属性', () => {
  const attrs = {};
  const props = {};
  const fakeWin = {
    innerWidth: 1366,
    innerHeight: 768,
    location: { search: '' },
    localStorage: { getItem: () => null, setItem: () => {} },
    addEventListener: () => {},
    dispatchEvent: () => {},
  };
  const fakeDoc = {
    documentElement: {
      style: { fontSize: '', setProperty: (k, v) => { props[k] = v; } },
      setAttribute: (k, v) => { attrs[k] = v; },
    },
  };

  const inst = vs.createViewportScale(fakeWin, fakeDoc);
  inst.init();
  assert.equal(attrs['data-scale-tier'], '1x');
  assert.equal(attrs['data-layout'], 'narrow');
  assert.equal(attrs['data-layout-h'], 'short');

  inst.apply({ vw: 1920, vh: 1080 });
  assert.equal(attrs['data-layout'], 'wide');
  assert.equal(attrs['data-layout-h'], 'normal');
});

test('手动覆盖 setMode / URL ?scale= / px() 与 aicivs:scalechange 事件正常', () => {
  const store = new Map();
  const attrs = {};
  const props = {};
  const style = {
    fontSize: '',
    setProperty(k, v) { props[k] = v; },
  };
  const events = [];
  const fakeWin = {
    innerWidth: 1920,
    innerHeight: 1080,
    location: { search: '?scale=3' },
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
    },
    addEventListener: () => {},
    dispatchEvent: (ev) => events.push(ev),
  };
  const fakeDoc = {
    documentElement: {
      style,
      setAttribute: (k, v) => { attrs[k] = v; },
    },
  };

  const inst = vs.createViewportScale(fakeWin, fakeDoc);
  const initState = inst.init();
  assert.equal(initState.mode, '3');
  assert.equal(initState.scale, 3);
  assert.equal(style.fontSize, '48px');
  assert.equal(attrs['data-scale-tier'], '3x');
  assert.equal(inst.px(16), 48);

  inst.setMode('2');
  assert.equal(inst.getScale(), 2);
  assert.equal(props['--ui-scale'], '2');
  assert.equal(store.get(vs.STORAGE_KEY), '2');
  assert.ok(events.some((e) => e.type === 'aicivs:scalechange' && e.detail.scale === 2));

  inst.setMode('4');
  assert.equal(inst.getScale(), 4);
  assert.equal(inst.px(58), 232);

  inst.setMode('invalid-mode');
  assert.equal(inst.getMode(), 'auto');
  assert.equal(inst.getScale(), 1);
});
