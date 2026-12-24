# 执行任务 P3a：统一控件家族（按钮 / Chip / 分段 / 页签）

你是 3D-AICIVS 项目的前端执行 Agent（AGENTS.md 角色 D）。开始改代码前，先阅读仓库根目录的 `AGENTS.md`，并在回复中输出"📋 AGENTS.MD 合规确认"声明（角色 D，测试级别 L1）。本任务只涉及前端，不运行任何 benchmark。

## 背景

用户反馈"不同组件看起来有割裂感"。实测 1920×1080 下主界面有 7 套按钮写法，148 个控件样本里 110 个不合规格：
圆角 8px 和 6px 混用、字重 700/800 混用、`tool-action-btn` 只有 23px 高且字号 10px、分段按钮比外面的按钮还高、选中态有的用主色实底有的用浅底。

本任务只做"控件家族"这一类：让所有按钮类控件共用同一套尺寸、圆角、字重和状态。弹窗、Toast、抽屉、图标、工具栏溢出菜单不在本任务范围内（后续 P3b/P3c）。

**必读规格**：`frontend/src/design/SPEC.md` 第 3、4（含 4.1、4.2）、5 节。4.1 是旧类名到控件家族的映射表，4.2 是状态规则，本任务按这两张表实现。

## 任务

### 1. 校准组件库 `frontend/src/design/components.css`

把 `.ui-btn` 家族改到规格：
- 圆角统一 `var(--ui-radius-control)`（6px），包括 `--sm`、`--lg`（现在 lg 用的是 12px）。
- 字重统一 `var(--ui-weight-semibold)`（600）。
- 高度：`--sm` 28 / 默认 md 32 / `--lg` 40，水平内边距用 `--ui-pad-x-sm/md/lg`，字号 sm 用 `--ui-text-xs`、md 用 `--ui-text-sm`、lg 用 `--ui-text-md`。
- 实测 `ui-btn--sm` 在 design-system.html 渲染为 30px 高而不是 28px。查清原因（大概率是 box-sizing 或 line-height），在组件库层面修正，不要用魔法数字凑。
- `:active` 改为 `transform: scale(0.98)`；禁用改为 `opacity: 0.5`。
- 新增外观变体：`ui-btn--subtle`（`--ui-bg-muted` 底、透明边框）、`ui-btn--danger-subtle`（`--ui-danger-bg` 底、`--ui-danger-border` 边、`--ui-danger-text` 字）。
- 新增选中态 `.ui-btn.is-selected`，按 SPEC 4.2 "选中（开关型 chip）"一行实现。**保留**现有 `.ui-btn.is-active` 的主色实底行为，不改它的语义（JS 里有调用方），只在文件里加一行注释说明 `is-active` 已废弃、新代码用 `is-selected`。

把轨道类控件改到规格（SPEC 4.2 "选中（轨道内）"）：
- `.ui-segmented`、`.ui-tabs` 轨道：高 28px（`--ui-h-sm`），内边距 2px，底色 `--ui-bg-muted`，圆角 `--ui-radius-control`。
- `.ui-seg-btn`、`.ui-tab`：高 24px，圆角 `--ui-radius-xs`，字重 600；选中态是白底 + `--ui-accent-hover` 字 + `--ui-shadow-card`。**`ui-seg-btn.is-active` 现在是主色实底，要改成白底**。

### 2. 新建旧类名过渡桥 `frontend/src/design/legacy-bridge.css`

文件头写 docstring：用途、映射表来源（SPEC 4.1）、"P4 迁移完成后删除"。

在这个文件里，按 SPEC 4.1 把旧类名映射到与 `ui-btn` 家族**完全相同的令牌**：

| 旧类名 | 对应 |
|:---|:---|
| `.btn-action-pill` | md + secondary；`.primary` → primary；`.active` → selected |
| `.btn-island-action` | sm + subtle；`.primary` → primary；`.active` → selected |
| `.tool-action-btn` | sm + secondary；`.primary` → primary；`.danger-solid` → danger 实底；`.danger-subtle` → danger-subtle |
| `.btn-chip` | sm + secondary；`.active` → selected |
| `.close-btn` | sm 方形（宽高 28）+ ghost，字号 `--ui-text-md` |
| `.color-swatch-btn` | sm 方形，保留它自己的背景色（色块），选中 `.active` 时加 2px 主色外环（用 `box-shadow: 0 0 0 2px var(--ui-accent)`） |
| `.segmented-control` / `.seg-btn` | 等同 `.ui-segmented` / `.ui-seg-btn`；`.seg-btn.active` → 轨道内选中 |
| `.left-drawer-tabs` / `.left-drawer-tab-btn` | 等同 `.ui-tabs` / `.ui-tab`；`.left-drawer-tab-btn.is-active` → 轨道内选中 |

要求：
- 只能用 `var(--ui-*)` 令牌，不写十六进制颜色、不写 px 字号、不写字面量阴影（`1px`/`2px` 边框和外环除外）。
- 所有家族共享同一组 hover / active / disabled / `:focus-visible` 规则（焦点用 `--ui-focus-ring`）。hover 不位移、不缩放。
- 推荐写法：先用一个逗号分隔的大选择器写"家族公共样式"，再按尺寸、外观、状态分组。不要把同一组属性抄 8 遍。
- `.btn-chip.active-rate-gold`、`.ux-export-trigger`、`.dev-only`、`.interactive` 这些特殊修饰类**不要**在桥里处理，保留它们现有的规则。
- 文件不超过 300 行。

### 3. 删除旧文件里的冲突规则

`frontend/src/styles/appBase.css` 和 `frontend/src/styles/designTokens.css` 里共有约 36 条规则引用了上述旧类名（含 `header.top-header .btn-action-pill`、`.bottom-island .btn-island-action` 这类上下文规则，以及 designTokens.css 第 1 节"激活态对比度统一修复"）。

先用 grep 列出所有这些规则，然后逐条处理：
- 规则里属于"控件外观"的属性**删掉**，交给桥文件管：`height`、`min-height`、`padding`、`border`、`border-color`、`border-radius`、`background`、`color`、`font-size`、`font-weight`、`line-height`、`box-shadow`、`transition`、`transform`、`opacity`、`cursor`，以及 `:hover`/`:active`/`.active`/`.primary`/`:disabled` 状态规则。
- 属于"布局"的属性**保留**：`margin`、`width`、`min-width`、`max-width`、`flex*`、`gap`、`position`、`top/left/right/bottom`、`justify-content`、`white-space`、`overflow`、`text-overflow`。例如 `.ux-prefs-menu .btn-action-pill { width:100%; justify-content:flex-start; }` 要保留这两个属性。
- 删空的规则整条删除。
- `.ux-export-trigger.primary.is-disabled` / `.is-ready` 两条保留不动。

### 4. 接线 `index.html`

只允许改两处，其他行一律不动：
1. 在第 111 行 `<link rel="stylesheet" href="/frontend/src/styles/designTokens.css">` **之后**新增一行引入 `/frontend/src/design/legacy-bridge.css`（必须是最后加载的样式表）。
2. 删除内联 `<style>` 块里 `.left-drawer-tabs`、`.left-drawer-tab-btn`、`.left-drawer-tab-btn:hover`、`.left-drawer-tab-btn.is-active` 这 4 条规则（约第 76–79 行），它们已由桥文件接管。

**不要**改 index.html 里任何元素的 `style="..."` 属性或 class，这是 P4 的工作。

## 禁止事项

- 只能修改：`frontend/src/design/components.css`、`frontend/src/design/base.css`（仅当 box-sizing/焦点修正需要时）、新建 `frontend/src/design/legacy-bridge.css`、`frontend/src/styles/appBase.css`、`frontend/src/styles/designTokens.css`、`index.html`（仅上述两处）。
- 不要修改任何 JS 文件、`tokens.css`、`SPEC.md`、`styleAudit.cjs`、`audit-baseline.json`、`frontend/tests/` 下的检查脚本、`admin.html`、`admin.css`。
- 不要新增 `@media (max-width`、十六进制颜色、px 字号、字面量阴影、裸数字 z-index、`!important`（删除现有 `!important` 可以）。
- 不要 git commit、stash、reset、checkout。工作区有别人的未提交修改，不得改动或回退。
- 不要重启或替换 127.0.0.1:8080 上的服务。

## 验收

按顺序运行，回复里每条只报一行结果：

```bash
python3 -m pytest -q tests/test_design_system_contract.py tests/test_sprint1_ui_gates.py tests/test_frontend_render_contract.py tests/test_frontend_admin_contract.py tests/test_saas_frontend_login_contract.py tests/test_order_frontend_contract.py tests/test_frontend_progressive_contract.py
node --test frontend/tests/viewportScale.test.cjs
node frontend/src/design/styleAudit.cjs --check
node frontend/tests/componentSpecCheck.mjs
node frontend/tests/componentSpecCheck.mjs http://127.0.0.1:8080/frontend/design-system.html
node frontend/tests/componentSpecCheck.mjs http://127.0.0.1:8080/admin.html
node frontend/tests/layoutCheck.mjs
node frontend/tests/layoutCheck.mjs http://127.0.0.1:8080/admin.html 1366x768,1920x1080
```

期望：
- `componentSpecCheck` 三个页面都 exit 0（"合计不合规样本：0"）。标为"内联 style 不合规"的元素不计入失败，原样列出即可，不要去改它们。
  - 改动前基线：主页 110、design-system.html 45、admin.html 6。
- `layoutCheck` 所有尺寸 `issueCount` 为 0。控件尺寸变化后如有溢出，**不要自己改布局**，列出溢出元素交回。
- `styleAudit --check` 通过，并在回复中给出改动前后各指标对比。预期 `规格外圆角`、`字面量阴影`、`旧组件类名引用` 会下降（桥文件不计入旧类名指标）。

已知无关失败：`frontend/tests/manifestWorkflow.test.cjs`，不要修。

## 交付格式

```
## 交接清单
- 修改文件及行号范围：
- 删除的旧规则清单（文件:行号 → 删了哪些属性 / 整条删除）：
- 验收结果（每条命令一行）：
- componentSpecCheck 前后对比（每类控件 改前不合规 → 改后不合规）：
- styleAudit 前后对比：
- 列为"内联 style 不合规"的元素：
- 偏离本任务说明之处及理由（没有则写"无"）：
- 遗留问题：
```
