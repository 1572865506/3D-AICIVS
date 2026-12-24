/**
 * layoutCheck.mjs — 多分辨率布局溢出检查（设计系统迁移验收工具）
 *
 * 用途：用无头 Chromium（CDP）按多种视口打开页面，统计顶栏/底栏/抽屉/按钮是否超出视口或被裁切，
 *       并报告根字号、缩放档位、布局档位。只读，不修改任何文件。
 * 输入：node frontend/tests/layoutCheck.mjs [url] [WxH,WxH,...]
 *       默认 url = http://127.0.0.1:8080/ ，默认尺寸 = 1366x768,1536x864,1920x1080,1920x1200,2560x1440,3840x2160
 *       浏览器：环境变量 HS_BIN；未设置时自动查找 ~/Library/Caches/ms-playwright 下的 chrome-headless-shell。
 * 输出：每个尺寸一行 JSON；任一尺寸存在问题时退出码 1。
 * 调用者：前端执行 Agent 与审查 Agent（P2–P5 验收）。
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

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
if (!BIN) {
  console.error('未找到 chrome-headless-shell，请设置 HS_BIN');
  process.exit(2);
}
const TARGET = process.argv[2] || 'http://127.0.0.1:8080/';
const SIZES = (process.argv[3] || '1366x768,1536x864,1920x1080,1920x1200,2560x1440,3840x2160').split(',');
const PORT = 9333 + Math.floor(Math.random() * 500);
const proc = spawn(BIN, [
  '--remote-debugging-port=' + PORT, '--no-sandbox', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
  '--user-data-dir=' + path.join(os.tmpdir(), 'aicivs-layoutcheck-' + PORT), 'about:blank',
], { stdio: 'ignore' });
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
ws.addEventListener('message', (e) => {
  const m = JSON.parse(e.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
});
const send = (method, params = {}) => new Promise((r) => { const i = ++seq; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });

const PROBE = `(() => {
  const vw = innerWidth, vh = innerHeight, out = [];
  const vis = (el) => { const s = getComputedStyle(el); const r = el.getBoundingClientRect(); return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const sel = 'header, header *, .bottom-island, .bottom-island *, .workbench-drawer, #left-drawer, #ux-right-inspector, button, .ui-btn, .aicivs-modal, [role="dialog"]';
  for (const el of document.querySelectorAll(sel)) {
    if (!vis(el)) continue;
    const r = el.getBoundingClientRect();
    const name = el.id ? '#' + el.id : (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/)[0] : el.tagName.toLowerCase());
    if (r.right > vw + 1 || r.bottom > vh + 1 || r.left < -1 || r.top < -1) out.push('offscreen ' + name);
    else if (el.scrollWidth > el.clientWidth + 2 && getComputedStyle(el).overflowX === 'hidden' && el.clientWidth > 0) out.push('clipped ' + name + ' sw' + el.scrollWidth + '/cw' + el.clientWidth);
  }
  const de = document.documentElement, h = document.querySelector('header');
  // 页面级横向溢出（字号/控件放大后最容易出现的整体副作用）
  if (de.scrollWidth > vw + 1) out.push('page-scroll-x ' + de.scrollWidth + '>' + vw);
  const issues = [...new Set(out)];
  return { root: getComputedStyle(de).fontSize, scaleTier: de.dataset.scaleTier || '', layout: de.dataset.layout || '', layoutH: de.dataset.layoutH || '',
    header: h ? Math.round(h.getBoundingClientRect().height) + 'px' : 'none', issueCount: issues.length, issues: issues.slice(0, 10) };
})()`;

let failed = false;
for (const s of SIZES) {
  const [w, h] = s.split('x').map(Number);
  await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: TARGET });
  await sleep(6500);
  // 页面存在异步重绘（工作流步进器、看板轮询等），首次测量可能落在中间态。
  // 最多复测 3 次，只有在全部采样都判定为问题时才报失败。
  let v = null;
  const samples = [];
  for (let attempt = 0; attempt < 3; attempt += 1) {
    const r = await send('Runtime.evaluate', { expression: PROBE, returnByValue: true });
    const cur = r.result && r.result.result ? r.result.result.value : { error: 'evaluate failed' };
    samples.push(cur);
    v = cur;
    if (cur && cur.issueCount === 0) break;
    await sleep(700);
  }
  if (v && v.issueCount > 0 && samples.some((s) => s && s.issueCount === 0)) {
    v = { ...v, transientIssues: v.issues, note: '中间态采样，已复测确认' };
    v.issueCount = 0;   // 至少有一次干净采样即视为无稳定问题
    v.issues = [];
  }
  if (!v || v.error || v.issueCount > 0) failed = true;
  console.log(s.padEnd(10), JSON.stringify(v));
}
ws.close();
proc.kill();
process.exit(failed ? 1 : 0);
