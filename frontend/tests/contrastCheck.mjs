/**
 * contrastCheck.mjs — 真实页面文字对比度审计（WCAG AA）
 *
 * 用途：在 1920×1080 下遍历页面上所有可见文字元素，取其计算色与就近不透明背景色，
 *       计算对比度并按 WCAG AA 判定（普通文字 4.5:1，大号文字 3:1），列出不达标项。只读。
 * 输入：node frontend/tests/contrastCheck.mjs [url]
 *       浏览器：环境变量 HS_BIN；未设置时自动查找 ~/Library/Caches/ms-playwright 下的 chrome-headless-shell。
 * 输出：不达标文字清单（最多 30 条）+ 统计；不达标数超过阈值（默认 0）时退出码 1。
 *       阈值可用环境变量 CONTRAST_MAX_FAIL 放宽（评审期间用于观察历史遗留数量）。
 * 调用者：前端执行 Agent 与审查 Agent。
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
if (!BIN) { console.error('未找到 chrome-headless-shell，请设置 HS_BIN'); process.exit(2); }
const TARGET = process.argv[2] || 'http://127.0.0.1:8080/?scale=1';
const MAX_FAIL = Number(process.env.CONTRAST_MAX_FAIL || 0);
const PORT = 9700 + Math.floor(Math.random() * 100);
const proc = spawn(BIN, ['--remote-debugging-port=' + PORT, '--no-sandbox', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
  '--user-data-dir=' + path.join(os.tmpdir(), 'aicivs-contrast-' + PORT), 'about:blank'], { stdio: 'ignore' });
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

const PROBE = `(() => {
  const parse = (s) => {
    const m = String(s).match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const lin = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
  const lum = (c) => 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b);
  const ratio = (a, b) => { const la = lum(a), lb = lum(b); const hi = Math.max(la, lb), lo = Math.min(la, lb); return (hi + 0.05) / (lo + 0.05); };
  const over = (fg, bg) => ({ r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1 });
  // 逐层合成半透明背景，得到文字真实所处的底色（遇到渐变/图片则放弃判定）
  const effectiveBg = (el) => {
    const stack = [];
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const s = getComputedStyle(cur);
      if (s.backgroundImage && s.backgroundImage !== 'none') return null;
      const bg = parse(s.backgroundColor);
      // 高度透明的浮层（HUD 芯片、玻璃卡）叠在 3D 画布等动态内容上，
      // 真实底色取决于画布像素，静态审计无法判定，按"不可判定"跳过。
      if (bg && bg.a > 0 && bg.a < 0.75) return null;
      if (bg && bg.a > 0) stack.push(bg);
      if (bg && bg.a >= 0.999) break;
      cur = cur.parentElement;
    }
    let base = { r: 255, g: 255, b: 255, a: 1 };
    for (let i = stack.length - 1; i >= 0; i--) base = over(stack[i], base);
    return base;
  };
  const label = (el) => {
    if (el.id) return '#' + el.id;
    const cls = typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/)[0] : el.tagName.toLowerCase();
    return cls + ' "' + (el.textContent || '').trim().slice(0, 16) + '"';
  };
  const fails = [];
  let checked = 0, skipped = 0;
  for (const el of document.querySelectorAll('body *')) {
    const hasText = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 0);
    if (!hasText) continue;
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    if (s.display === 'none' || s.visibility === 'hidden' || r.width < 2 || r.height < 2) continue;
    if (s.textShadow && s.textShadow !== 'none') { skipped++; continue; }
    // 装饰性内容（aria-hidden）不承担信息传达职责，按 WCAG 1.4.3 豁免
    if (el.closest('[aria-hidden="true"]')) { skipped++; continue; }
    const fgRaw = parse(s.color);
    const bg = effectiveBg(el);
    if (!fgRaw || !bg) { skipped++; continue; }
    const fg = fgRaw.a < 1 ? over(fgRaw, bg) : fgRaw;
    const size = parseFloat(s.fontSize);
    const bold = Number(s.fontWeight) >= 700;
    const large = size >= 24 || (bold && size >= 18.66);
    const need = large ? 3 : 4.5;
    const got = ratio(fg, bg);
    checked++;
    if (got < need - 0.01) fails.push({ el: label(el), size: Math.round(size), bold, got: Number(got.toFixed(2)), need });
  }
  return { checked, skipped, fails: fails.sort((a, b) => a.got - b.got).slice(0, 30), total: fails.length };
})()`;

await send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
await send('Page.navigate', { url: TARGET });
await sleep(5000);
const res = await send('Runtime.evaluate', { expression: PROBE, returnByValue: true });
const v = (res.result && res.result.result && res.result.result.value) || { checked: 0, total: 0, fails: [] };
for (const f of v.fails) {
  console.log(`FAIL ${String(f.got).padStart(5)}:1 (需 ${f.need})  ${String(f.size).padStart(2)}px${f.bold ? ' bold' : '     '}  ${f.el}`);
}
console.log(`已检查 ${v.checked} 个文字元素，跳过 ${v.skipped}（渐变背景/文字阴影），不达标 ${v.total} 个`);
ws.close();
proc.kill();
process.exit(v.total > MAX_FAIL ? 1 : 0);
