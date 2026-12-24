# 执行任务 P2：缩放引擎定档 + 布局档位（替换 max-width 断点）

你是 3D-AICIVS 项目的前端执行 Agent（AGENTS.md 角色 D）。开始改代码前，先阅读仓库根目录的 `AGENTS.md`，并在回复中输出其中要求的"📋 AGENTS.MD 合规确认"声明（角色 D，测试级别 L1）。本任务只涉及前端，不运行任何 benchmark。

## 背景

前端以 1920×1080、1rem=16px 为 1x 基准设计。规格见 `frontend/src/design/SPEC.md`（必读，第 1、2 节）。
产品已确定：**视口小于 1920 时固定 1x，不再缩小**；保留 1.5x；大屏按 1.5x/2x/3x/4x 放大。
小屏放不下时，靠"布局档位"让界面收紧，而不是缩小字号。

## 任务

### 1. 修改 `frontend/src/core/viewportScale.js`

- `computeScale` 的 auto 分档改为：比例 `ratio = min(w/1920, h/1080)`
  - `< 1.25` → scale 1，tier `'1x'`（删除 compact 分支）
  - `1.25–1.75` → 1.5 / `'1.5x'`；`1.75–2.5` → 2 / `'2x'`；`2.5–3.5` → 3 / `'3x'`；`≥ 3.5` → 4 / `'4x'`
- `TIER_TABLE` 删除 compact 行，1x 行改为 `minRatio: 0`，label 改为 `'1080P 基准及以下 (≤1920×1080)'`。
- `VALID_MODES` 删除 `'0.85'`。旧的 localStorage 值 `'0.85'` 读到后会被 `normalizeMode` 视为无效并回落到 auto，这是期望行为。
- 新增**布局档位**。它按"缩放后的设计像素宽高"计算：`lw = vw / scale`，`lh = vh / scale`。
  - 宽度档 `layout`：`lw ≥ 1760` → `'wide'`；`1440 ≤ lw < 1760` → `'regular'`；`1024 ≤ lw < 1440` → `'narrow'`；`< 1024` → `'mini'`
  - 高度档 `layoutH`：`lh < 860` → `'short'`；否则 `'normal'`
  - 把 `layout`、`layoutH`、`layoutW`（取整的 lw）、`layoutHeight`（取整的 lh）加入 `computeScale` 的返回对象。
  - 新增导出常量 `LAYOUT_TABLE`（冻结数组，写明上面的阈值），并导出纯函数 `computeLayout(lw, lh)`。
- `apply()` 中除了现有的 `data-scale-tier` / `data-scale-mode`，还要在 `<html>` 上设置 `data-layout` 与 `data-layout-h`。
  - 当 layout 或 layoutH 变化时，也要派发 `aicivs:scalechange` 事件（并入现有的变化判断）。
- 更新文件头 docstring，写明新档位和布局档位。文件保持在 300 行以内。

### 2. 用布局档位替换 max-width 断点

把下列 `@media (max-width: …)` 改写为 `<html>` 属性选择器，选择器内的规则内容保持不变：

| 文件 | 原断点 | 替换为 |
|:---|:---|:---|
| `frontend/src/styles/designTokens.css` | `max-width: 1440px` | `:root[data-layout="narrow"], :root[data-layout="mini"]` 前缀 |
| `frontend/src/styles/designTokens.css` | `max-width: 1400px` | 同上 |
| `frontend/src/styles/appBase.css`（2 处） | `max-width: 720px` | `:root[data-layout="mini"]` 前缀 |
| `frontend/src/admin/admin.css`（2 处） | `max-width: 980px` / `900px` | `:root[data-layout="mini"]` 前缀 |
| `frontend/src/orderPlannerStyles.js` | `max-width:720px` | `:root[data-layout="mini"]` 前缀 |

写法示例：把 `@media (max-width: 1400px) { #left-drawer { width: 22.5rem; } }` 改为 `:root[data-layout="narrow"] #left-drawer, :root[data-layout="mini"] #left-drawer { width: 22.5rem; }`。
如果 media 块里有多条规则，**每条规则的每个选择器**都要加前缀，不能遗漏逗号分隔的选择器。

完成后，上述文件中不得再出现 `@media (max-width`（`prefers-reduced-motion` 等非宽度 media 保留不动）。

### 3. 同步依赖方

- `frontend/src/design/uiKit.js`：`DEFAULT_SCALE_OPTIONS` 删除 `0.85` 项。`includeCompactPreset` 选项不再有意义，删除相关过滤逻辑和参数说明。
- `frontend/src/design/playground.js`：删除对 `compact` tier 的特殊显示分支。档位表改为展示 1x/1.5x/2x/3x/4x，另外加一行展示当前的 `layout` / `layoutH`。
- `frontend/src/admin/app.js` 第 295 行附近调用了 `createScaleSwitcher({ compact: true })`。这里的 `compact` 是控件尺寸参数，和缩放档位无关，**保留不动**。

### 4. 更新测试 `frontend/tests/viewportScale.test.cjs`

- 把 compact 用例（第 38 行附近）改为：1280×720、1366×768、1440×900、1536×864 都断言 `scale === 1`、`tier === '1x'`、`rootFontPx === 16`。
- 新增布局档位用例：
  - 1366×768 → `layout 'narrow'`、`layoutH 'short'`
  - 1536×864 → `'regular'`、`'normal'`
  - 1920×1080 → `'wide'`、`'normal'`
  - 2560×1440（1.5x，lw≈1707）→ `'regular'`
  - 3840×2160（2x）→ `'wide'`
  - 1000×700 → `'mini'`
  - 手动 `setMode('2')` 且视口 1920×1080 → lw=960 → `'mini'`
- 新增用例：`apply()` 后 `documentElement` 的 `data-layout` / `data-layout-h` 属性已设置。可以参照文件中已有的 fake document 写法。
- 原有其他用例保持通过。如果原用例断言了 `'0.85'` 模式，改为断言 `normalizeMode('0.85') === null`。

## 禁止事项

- 只能修改上面列出的文件。不要改 `index.html`、`tests/` 下的 Python 测试、`backend/`、`solver_v2/`。
- 不要修改 `frontend/src/design/tokens.css`、`SPEC.md`、`styleAudit.cjs`、`audit-baseline.json`、`frontend/tests/layoutCheck.mjs`。
- 不要缩放 WebGL 画布，不要新增 `@media (max-width`，不要新增 px 字号或十六进制颜色。
- 不要 git commit、stash、reset 或 checkout。工作区里有其他人的未提交修改，不得改动或回退它们。
- 不要重启或替换 127.0.0.1:8080 上正在运行的服务。

## 验收（全部通过后再交付）

按顺序运行以下命令，在回复中**每条只报告一行结果**：

```bash
node --check frontend/src/core/viewportScale.js && node --check frontend/src/design/uiKit.js && node --check frontend/src/design/playground.js && node --check frontend/src/orderPlannerStyles.js
node --test frontend/tests/viewportScale.test.cjs
python3 -m pytest -q tests/test_design_system_contract.py tests/test_sprint1_ui_gates.py tests/test_frontend_render_contract.py tests/test_frontend_admin_contract.py tests/test_saas_frontend_login_contract.py tests/test_order_frontend_contract.py tests/test_frontend_progressive_contract.py
node frontend/src/design/styleAudit.cjs --check
node frontend/tests/layoutCheck.mjs
node frontend/tests/layoutCheck.mjs http://127.0.0.1:8080/admin.html 1366x768,1920x1080
```

`layoutCheck.mjs` 的期望结果：
- 1366×768 和 1536×864 下 `root` 为 `16px`、`scaleTier` 为 `1x`、`layout` 依次为 `narrow` 和 `regular`；
- 所有尺寸 `issueCount` 都为 0。

如果 1366×768 出现溢出，**不要自己调整布局来修复**，把溢出的元素列表原样报告出来。溢出的处理属于 P3，届时由规划方决定。

已知问题：`frontend/tests/manifestWorkflow.test.cjs` 在本任务开始前就是失败的，与本任务无关，不要修它。

## 交付格式

```
## 交接清单
- 修改文件及行号范围：
- 验收结果（每条命令一行）：
- layoutCheck 各尺寸 root/scaleTier/layout/issueCount：
- 偏离本任务说明之处及理由（没有则写"无"）：
- 遗留问题：
```
