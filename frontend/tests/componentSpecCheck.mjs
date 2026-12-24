/**
 * componentSpecCheck.mjs — 控件规格一致性检查（设计系统 P3 验收工具）
 *
 * 用途：在 1920×1080 下打开页面，按"控件契约表"读取各类按钮/分段/Chip/页签的计算样式
 *       （高度、圆角、字号、字重），与 SPEC.md 规格比对，输出每类控件的偏差。只读。
 * 输入：node frontend/tests/componentSpecCheck.mjs [url]
 *       浏览器：环境变量 HS_BIN，未设置时自动查找 ~/Library/Caches/ms-playwright 下的 chrome-headless-shell。
 * 输出：每类控件一行（样本数 / 不合规样本数 / 首个偏差）；有任一偏差时退出码 1。
 *       元素自带内联 style 且其中写了尺寸/字号/圆角时，偏差单列为"内联"，不计入失败（属 P4 迁移范围）。
 * 调用者：前端执行 Agent 与审查 Agent。
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

/** 控件契约表（1x 像素）。height 只对可见元素按实际渲染高度校验；隐藏元素只校验圆角/字号/字重。 */
const CONTRACT = [
  { name: 'ui-btn (md)', sel: '.ui-btn:not(.ui-btn--sm):not(.ui-btn--lg)', height: 32, radius: 6, font: 12, weight: 600 },
  { name: 'ui-btn--sm', sel: '.ui-btn.ui-btn--sm', height: 28, radius: 6, font: 11, weight: 600 },
  { name: 'ui-btn--lg', sel: '.ui-btn.ui-btn--lg', height: 40, radius: 6, font: 13, weight: 600 },
  { name: 'btn-action-pill (顶栏)', sel: '.btn-action-pill', height: 32, radius: 6, font: 12, weight: 600 },
  { name: 'btn-island-action (底栏)', sel: '.btn-island-action', height: 28, radius: 6, font: 11, weight: 600 },
  { name: 'tool-action-btn', sel: '.tool-action-btn', height: 28, radius: 6, font: 11, weight: 600 },
  { name: 'btn-chip', sel: '.btn-chip', height: 28, radius: 6, font: 11, weight: 600 },
  { name: 'close-btn', sel: '.close-btn', height: 28, radius: 6, font: 14 },
  { name: 'color-swatch-btn', sel: '.color-swatch-btn', height: 28, radius: 6 },
  { name: 'seg-btn', sel: '.seg-btn', height: 24, radius: 4, font: 11, weight: 600 },
  { name: 'ui-seg-btn', sel: '.ui-seg-btn', height: 24, radius: 4, font: 11, weight: 600 },
  { name: 'left-drawer-tab-btn', sel: '.left-drawer-tab-btn', height: 24, radius: 4, font: 12, weight: 600 },
  { name: 'ui-tab', sel: '.ui-tab', height: 24, radius: 4, font: 12, weight: 600 },
];

function findBrowser() {
  if (process.env.HS_BIN) return process.env.HS_BIN;
  const base = path.join(os.homedir(), 'Library', 'Caches', 'ms-playwright');
  if (!fs.existsSync(base)) return null;
  for (const d of fs.readdirSync(base).filter((n) => n.startsWith('chromium_headless_shell')).sort().reverse()) {
    for (const sub of fs.readdirSync(path.join(base, d))) {
      const bin = path.join(base, d, sub, 'chrome-headless-shell');
      if (fs.existsSync(bin)) return bin;
    }
  }
  return null;
}

const BIN = findBrowser();
if (!BIN) { console.error('未找到 chrome-headless-shell，请设置 HS_BIN'); process.exit(2); }
const TARGET = process.argv[2] || 'http://127.0.0.1:8080/?scale=1';
const PORT = 9850 + Math.floor(Math.random() * 100);
const proc = spawn(BIN, ['--remote-debugging-port=' + PORT, '--no-sandbox', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
  '--user-data-dir=' + path.join(os.tmpdir(), 'aicivs-speccheck-' + PORT), 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws;
for (let i = 0; i < 40 && !ws; i++) {
  try {
    const list = await (await fetch(`http://127.0.0.1:${PORT}/json`)).json();
    const page = list.find((t) => t.type === 'page');
    if (page) ws = new WebSocket(page.webSocketDebuggerUrl);
  } catch { await sleep(250); }
}
await new Promise((r) => ws.addEventListener('open', r));
let seq = 0;
const pending = new Map();
ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
const send = (method, params = {}) => new Promise((r) => { const i = ++seq; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });

const probe = (contract) => `(() => {
  const C = ${JSON.stringify(contract)};
  const near = (a, b) => Math.abs(a - b) <= 1;
  return C.map((c) => {
    const els = [...document.querySelectorAll(c.sel)];
    const bad = [];
    const inline = [];
    for (const el of els) {
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      const visible = r.width > 0 && r.height > 0;
      const id = el.id ? '#' + el.id : (el.textContent || '').trim().slice(0, 12);
      const errs = [];
      if (c.height && visible && !near(r.height, c.height)) errs.push('height ' + Math.round(r.height) + '≠' + c.height);
      if (c.radius === 'pill') {
        const rad = parseFloat(s.borderTopLeftRadius) || 0;
        const minR = visible ? Math.min(r.height / 2 - 1, 12) : 12;
        if (rad < minR) errs.push('radius ' + rad + '<' + minR + '(pill)');
      } else if (c.radius !== undefined) {
        const rad = parseFloat(s.borderTopLeftRadius) || 0;
        if (!near(rad, c.radius)) errs.push('radius ' + rad + '≠' + c.radius);
      }
      if (c.font && !near(parseFloat(s.fontSize), c.font)) errs.push('font ' + s.fontSize + '≠' + c.font);
      if (c.weight && Number(s.fontWeight) !== c.weight) errs.push('weight ' + s.fontWeight + '≠' + c.weight);
      if (!errs.length) continue;
      if (el.hasAttribute('style') && /height|padding|font|radius/.test(el.getAttribute('style'))) inline.push(id);
      else bad.push(id + ': ' + errs.join(', '));
    }
    return { name: c.name, total: els.length, bad: bad.length, inline: inline.length, inlineIds: inline.slice(0, 5), first: bad.slice(0, 2) };
  });
})()`;

await send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: TARGET });
await sleep(5000);
const res = await send('Runtime.evaluate', { expression: probe(CONTRACT), returnByValue: true });
const rows = (res.result && res.result.result && res.result.result.value) || [];
let failed = !rows.length;
let totalBad = 0;
for (const r of rows) {
  if (r.bad > 0) failed = true;
  totalBad += r.bad;
  const status = r.total === 0 ? '—' : (r.bad === 0 ? 'OK' : 'FAIL');
  const inl = r.inline ? `  [内联style不合规 ${r.inline}: ${r.inlineIds.join(' ')}]` : '';
  console.log(`${status.padEnd(4)} ${r.name.padEnd(26)} 样本 ${String(r.total).padStart(3)}  不合规 ${String(r.bad).padStart(3)}  ${r.first.join(' | ')}${inl}`);
}
console.log(`合计不合规样本：${totalBad}（内联 style 造成的偏差单列，不计入失败，留待 P4 迁移）`);
ws.close();
proc.kill();
process.exit(failed ? 1 : 0);
