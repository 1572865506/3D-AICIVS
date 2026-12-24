#!/usr/bin/env node
/**
 * styleAudit.cjs — 前端样式统一度只读审计脚本（设计系统迁移进度指标）
 *
 * 用途：统计主应用 / 用户中心 / 管理后台中偏离设计规格（SPEC.md）的样式写法，
 *       作为组件库迁移的量化进度指标。脚本只读，不修改任何文件。
 * 输入：仓库内 index.html、admin.html、frontend/src 下的 .css/.js（排除 vendor、_attic、本脚本）。
 * 输出：控制台汇总表；--json 输出 JSON；--write-baseline 写入 audit-baseline.json；
 *       --check 与基线对比，任何指标上升则退出码 1。
 * 调用：node frontend/src/design/styleAudit.cjs [--json] [--write-baseline] [--check] [--top N]
 * 范围外：algorithm_space.html、test_dashboard.html（按产品决定不纳入统一）。
 */
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..', '..');
const SRC = path.join(ROOT, 'frontend', 'src');
const BASELINE = path.join(__dirname, 'audit-baseline.json');
const TOKENS_FILE = path.join(SRC, 'design', 'tokens.css');
const SELF = __filename;
/** 旧类名过渡桥：唯一允许出现旧类名的样式文件，不计入 legacyClass 指标 */
const LEGACY_BRIDGE = path.join(SRC, 'design', 'legacy-bridge.css');

const ROOT_PAGES = ['index.html', 'admin.html'];
const EXCLUDE_DIRS = new Set(['vendor', '_attic', 'node_modules']);

/** 规格内允许的取值（1920×1080 / 1rem=16px 基准） */
const ALLOWED_FONT_REM = new Set(['0.75', '0.8125', '0.875', '1', '1.25', '1.5']);
/** 规格字号档位对应的 px 值（12/13/14/16/20/24），px 写法同样合规 */
const ALLOWED_FONT_PX = new Set(['12', '13', '14', '16', '20', '24']);
const ALLOWED_RADIUS = new Set(['0', '0.25rem', '0.375rem', '0.5rem', '0.75rem', '999px', '50%', 'inherit']);
const ALLOWED_PX = new Set(['0', '1', '2']);

/** 待收敛的旧组件类名（迁移完成后应为 0） */
const LEGACY_CLASSES = [
  'btn-chip', 'btn-island-action', 'btn-action-pill', 'tool-action-btn', 'close-btn',
  'aicivs-btn-primary', 'aicivs-modal', 'aicivs-close', 'aicivs-tab', 'seg-btn', 'color-swatch-btn',
];

const METRICS = {
  hexColor: '硬编码十六进制颜色（tokens.css 以外）',
  rgbaColor: '硬编码 rgb/rgba/hsl 颜色（tokens.css 以外）',
  pxLength: 'px 长度（0/1/2px 除外）',
  fontSizeOffScale: '规格外字号（非令牌且不在 12/13/14/16/20/24）',
  radiusOffScale: '规格外圆角（非令牌且不在 4/6/8/12/pill）',
  shadowLiteral: '字面量阴影（未用 --ui-shadow-* 令牌）',
  zIndexBare: '裸数字 z-index',
  inlineStyleAttr: 'HTML/模板内联 style="..."',
  legacyClass: '旧组件类名引用',
  emojiIcon: 'emoji 图标字符',
};

function listFiles() {
  const out = ROOT_PAGES.map((p) => path.join(ROOT, p)).filter((p) => fs.existsSync(p));
  (function walk(dir) {
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      if (EXCLUDE_DIRS.has(ent.name)) continue;
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) walk(full);
      else if (/\.(css|js)$/.test(ent.name) && full !== SELF) out.push(full);
    }
  })(SRC);
  return out;
}

/** 去掉 CSS/JS 注释，避免说明文字被计入 */
function stripComments(text, ext) {
  let t = text.replace(/\/\*[\s\S]*?\*\//g, '');
  if (ext !== '.css') t = t.replace(/(^|[^:'"`\\])\/\/[^\n]*/g, '$1');
  if (ext === '.html') t = t.replace(/<!--[\s\S]*?-->/g, '');
  return t;
}

function count(re, text) {
  const m = text.match(re);
  return m ? m.length : 0;
}

function auditFile(file) {
  const ext = path.extname(file);
  const raw = fs.readFileSync(file, 'utf8');
  const text = stripComments(raw, ext);
  const isTokens = file === TOKENS_FILE;
  const r = {};

  r.hexColor = isTokens ? 0 : count(/#[0-9a-fA-F]{3,8}\b(?![-\w])/g, text.replace(/&#\d+;|#[a-z][\w-]*-[\w-]*/g, ''));
  r.rgbaColor = isTokens ? 0 : count(/\b(?:rgba?|hsla?)\(\s*\d/g, text);

  r.pxLength = 0;
  for (const m of text.matchAll(/(-?\d*\.?\d+)px\b/g)) {
    if (!ALLOWED_PX.has(String(Math.abs(Number(m[1]))))) r.pxLength += 1;
  }
  if (isTokens) r.pxLength = 0;

  r.fontSizeOffScale = 0;
  for (const m of text.matchAll(/font-size\s*:\s*([^;"'}`]+)/g)) {
    const v = m[1].trim();
    // 根字号（html/:root）是缩放基准，不是排版字号
    const head = text.slice(Math.max(0, m.index - 120), m.index);
    if (/(^|\})\s*(html|:root)\s*(,|\{)[^{}]*$/.test(head)) continue;
    if (/^var\(--ui-text-/.test(v) || /^(inherit|1em|100%)$/.test(v)) continue;
    const rem = v.match(/^(\d*\.?\d+)rem$/);
    if (rem && ALLOWED_FONT_REM.has(String(Number(rem[1])))) continue;
    const px = v.match(/^(\d*\.?\d+)px$/);
    if (px && ALLOWED_FONT_PX.has(String(Number(px[1])))) continue;
    r.fontSizeOffScale += 1;
  }

  r.radiusOffScale = 0;
  for (const m of text.matchAll(/border-radius\s*:\s*([^;"'}`]+)/g)) {
    const parts = m[1].trim().replace(/!important/, '').trim().split(/\s+/);
    if (parts.every((p) => /^var\(--ui-radius-/.test(p) || ALLOWED_RADIUS.has(p))) continue;
    r.radiusOffScale += 1;
  }

  r.shadowLiteral = 0;
  for (const m of text.matchAll(/box-shadow\s*:\s*([^;"'}`]+)/g)) {
    const v = m[1].trim();
    if (/^(none|inherit|var\(--ui-shadow-[\w-]+\))(\s*!important)?$/.test(v)) continue;
    r.shadowLiteral += 1;
  }
  if (isTokens) r.shadowLiteral = 0;

  r.zIndexBare = isTokens ? 0 : count(/z-index\s*:\s*-?\d+/g, text);
  r.inlineStyleAttr = count(/\sstyle\s*=\s*["'`]/g, text);

  r.legacyClass = 0;
  if (file !== LEGACY_BRIDGE) for (const cls of LEGACY_CLASSES) {
    r.legacyClass += count(new RegExp('(?<![\\w-])' + cls + '(?![\\w-])', 'g'), text);
  }

  r.emojiIcon = count(/\p{Extended_Pictographic}/gu, text);
  return r;
}

function run() {
  const files = listFiles();
  const totals = Object.fromEntries(Object.keys(METRICS).map((k) => [k, 0]));
  const perFile = {};
  for (const f of files) {
    const r = auditFile(f);
    const rel = path.relative(ROOT, f);
    perFile[rel] = r;
    for (const k of Object.keys(totals)) totals[k] += r[k];
  }
  return { generatedAt: new Date().toISOString(), fileCount: files.length, totals, perFile };
}

function topFiles(report, metric, n) {
  return Object.entries(report.perFile)
    .filter(([, r]) => r[metric] > 0)
    .sort((a, b) => b[1][metric] - a[1][metric])
    .slice(0, n)
    .map(([f, r]) => `${f}(${r[metric]})`);
}

function main(argv) {
  const args = new Set(argv);
  const topIdx = argv.indexOf('--top');
  const topN = topIdx >= 0 ? Number(argv[topIdx + 1]) || 3 : 3;
  const report = run();

  if (args.has('--json')) {
    process.stdout.write(JSON.stringify(report, null, 2) + '\n');
  } else {
    console.log(`样式审计：${report.fileCount} 个文件`);
    for (const [k, label] of Object.entries(METRICS)) {
      console.log(`${String(report.totals[k]).padStart(6)}  ${label}  ${topFiles(report, k, topN).join(' ')}`);
    }
  }

  if (args.has('--write-baseline')) {
    fs.writeFileSync(BASELINE, JSON.stringify({ generatedAt: report.generatedAt, totals: report.totals }, null, 2) + '\n');
    console.log(`基线已写入 ${path.relative(ROOT, BASELINE)}`);
  }

  if (args.has('--check')) {
    if (!fs.existsSync(BASELINE)) {
      console.error('缺少 audit-baseline.json，请先运行 --write-baseline');
      return 2;
    }
    const base = JSON.parse(fs.readFileSync(BASELINE, 'utf8')).totals;
    const regressed = Object.keys(METRICS).filter((k) => report.totals[k] > (base[k] || 0));
    for (const k of regressed) console.error(`回退：${METRICS[k]} ${base[k]} → ${report.totals[k]}`);
    if (regressed.length) return 1;
    console.log('审计检查通过：无指标上升');
  }
  return 0;
}

if (require.main === module) process.exitCode = main(process.argv.slice(2));

module.exports = { run, auditFile, METRICS, LEGACY_CLASSES };
