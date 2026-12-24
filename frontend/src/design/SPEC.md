# 3D-AICIVS 前端设计规格（Design Spec v1）

> 适用范围：主应用 `index.html`、用户中心（`saasClient.js` 登录/注册/账号弹窗）、管理后台 `admin.html`。
> 不适用：`algorithm_space.html`、`test_dashboard.html`。
> 令牌唯一真相源：`frontend/src/design/tokens.css`。业务样式只能引用令牌，不得写字面量。

## 1. 分辨率与缩放

- 设计基准：**1920×1080，1rem = 16px**。所有尺寸按 1x 画稿标注，代码中写 rem。
- 缩放由 `core/viewportScale.js` 设置根字号，档位：

| 视口比例 min(w/1920, h/1080) | 倍率 | 典型设备 |
|:---|:---:|:---|
| < 1.25 | 1x | 1080P 及更小的屏幕（小屏不缩小） |
| 1.25 – 1.75 | 1.5x | 2560×1440 |
| 1.75 – 2.5 | 2x | 3840×2160（系统缩放 100%） |
| 2.5 – 3.5 | 3x | 5K/6K |
| ≥ 3.5 | 4x | 8K |

- 比例取的是 CSS 像素。开启系统缩放的高分屏（例如 4K 设 200%）在浏览器中就是 1920×1080，走 1x。
- 小于 1920 的屏幕靠**布局自适应**，不靠缩小：抽屉可收起或覆盖、工具栏溢出进"更多"、弹窗最大高 90vh 且内部滚动。
- WebGL 画布不参与 rem 缩放。

## 2. 单位规则

- 一律使用 rem。仅以下情况允许 px：`1px`/`2px` 描边与分隔线、`999px` 胶囊圆角。
- 禁止新增 `@media (max-width: …px)` 断点；需要按宽度变化时使用容器查询或 JS 布局状态类。

## 3. 字号（7 级整像素标尺，禁止半像素）

| 令牌 | 1x | 用途 |
|:---|:---:|:---|
| `--ui-text-2xs` | 11px | 徽标、状态标签、sm 按钮与分段按钮 |
| `--ui-text-xs` | 12px | 辅助说明、md 按钮、页签、表格次要信息 |
| `--ui-text-sm` | 13px | lg 按钮、表格正文、卡片说明 |
| `--ui-text-md` | 14px | 正文、输入框 |
| `--ui-text-lg` | 16px | 卡片标题、区块标题 |
| `--ui-text-xl` | 20px | 弹窗标题、KPI 数值 |
| `--ui-text-2xl` | 24px | 页面主标题、大 KPI |

> 兼容：`--ui-text-base` 保留为 14px 别名，新代码使用 `--ui-text-md`。

**最小字号硬约束：任何界面上可见文字不得小于 12px（0.75rem）。** 9px/10px/11px 一律不允许出现，
包括表格徽标、图表标注与 HUD 角标。字号只能取上面 6 档之一（px 写法 12/13/14/16/20/24 等价合规）。

字重：400 正文 / **600 控件与标题** / 700 仅用于 KPI 数值。控件文字禁止 700/800。行高：`--ui-leading-tight` 1.25（控件、标题）、`--ui-leading-normal` 1.5（正文）。

## 4. 控件高度

按钮、输入框、下拉框、分段控件、Chip 共用同一组高度，同一行内的控件必须同一档。

| 令牌 | 1x | 用途 |
|:---|:---:|:---|
| `--ui-h-sm` | 28px | 底栏 Island、表格行内操作、Chip |
| `--ui-h-md` | 32px | 默认（顶栏、表单、抽屉） |
| `--ui-h-lg` | 40px | 弹窗主操作、登录表单 |

### 4.1 控件家族映射（P3a 起生效）

所有按钮类控件都属于同一家族，只能在下表中取一种"尺寸 × 外观"组合：

| 旧类名 / 组件 | 尺寸 | 默认外观 | 说明 |
|:---|:---:|:---|:---|
| `ui-btn`、`btn-action-pill`（顶栏） | md 32 | secondary | `.primary` → primary |
| `btn-island-action`（底栏）、`tool-action-btn`、`btn-chip` | sm 28 | secondary（底栏为 subtle） | `.primary` → primary；`.danger-solid` → danger；`.danger-subtle` → danger-subtle |
| `close-btn` | sm 28 方形 | ghost | 只放图标 |
| `color-swatch-btn` | sm 28 方形 | 无底色，选中加 2px 主色环 | |
| `seg-btn`、`ui-seg-btn`、`ui-tab`、`left-drawer-tab-btn` | 24（轨道内，轨道 28） | 轨道内按钮 | 见 4.2 |

### 4.2 状态规则（消除割裂感的关键）

| 状态 | 外观 | 适用 |
|:---|:---|:---|
| 主操作 primary | 主色实底 + 白字 | 每个区域最多 1 个 |
| 选中 selected（开关型 chip） | `--ui-accent-subtle` 底 + `--ui-accent-border` 边 + `--ui-accent-hover` 字 | `btn-chip.active`、`btn-action-pill.active`、`btn-island-action.active` |
| 选中（轨道内） | 白底 + `--ui-accent-hover` 字 + `--ui-shadow-card` | `seg-btn.active`、`ui-seg-btn.is-active`、`ui-tab.is-active`、`left-drawer-tab-btn.is-active` |
| hover | 底色加深一级（surface → subtle → muted），不位移、不缩放 | 全部 |
| 按下 | `transform: scale(0.98)` | 全部 |
| 禁用 | `opacity: 0.5`，`cursor: not-allowed` | 全部 |
| 焦点 | `:focus-visible` 使用 `--ui-focus-ring` | 全部 |

**选中态不得使用主色实底。** 主色实底只表示"主操作"，否则用户分不清"已选中"和"去执行"。

## 5. 圆角

| 令牌 | 1x | 用途 |
|:---|:---:|:---|
| `--ui-radius-xs` | 4px | 徽标、复选框、进度条、轨道内按钮 |
| `--ui-radius-control` | 6px | 所有按钮、输入框、下拉框、Chip、分段轨道 |
| `--ui-radius-md` | 8px | 菜单、Tooltip、小面板、Toast |
| `--ui-radius-card` | 12px | 卡片、抽屉、弹窗、浮岛 |
| `--ui-radius-pill` | 999px | 胶囊 Chip、开关、圆形头像 |

## 6. 阴影（4 级）

| 令牌 | 用途 |
|:---|:---|
| `--ui-shadow-card` | 卡片、抽屉、浮岛（静止层） |
| `--ui-shadow-popover` | 下拉菜单、Tooltip、Toast |
| `--ui-shadow-modal` | 弹窗 |
| `--ui-shadow-hud` | 3D 视口上的深色 HUD |

焦点环统一使用 `--ui-focus-ring`，不得用阴影自定义焦点样式。

## 7. 间距

4px 网格：`--ui-space-1`(4) `-2`(8) `-3`(12) `-4`(16) `-5`(20) `-6`(24) `-8`(32) `-10`(40)。
控件内边距：sm 8px / md 12px / lg 16px（水平）。卡片内边距 16px，弹窗内边距 24px。

## 8. 颜色与毛玻璃磨砂材质

蓝灰环境光基底（`#dce5ef` + `--ui-bg-canvas-mesh`）+ 半透明磨砂玻璃面板（`--ui-bg-surface-alpha` / `--ui-bg-glass-strong` + `--ui-blur-glass` + `--ui-border-glass` 玻璃描边）+ 品牌蓝 `#2563eb` 主操作。只能使用 `tokens.css` 中的语义令牌：
`--ui-accent*`、`--ui-bg-*`、`--ui-text-*`、`--ui-border-*`、`--ui-success|warning|danger|info*`、`--ui-hud-*`。
3D 场景内的材质颜色（箱子、集装箱）不受此约束。

## 9. 图标

统一使用 SVG 图标（P3 新增 Icon 组件），尺寸 16px（控件内）/ 20px（工具栏）。emoji 不得作为 UI 图标。

## 9.1 可访问性

- 焦点：所有可聚焦元素必须有可见焦点环。组件库用 `--ui-focus-ring`（base.css），旧类名在
  legacy-bridge.css；未覆盖的元素由 base.css 的通用 `:focus-visible` 兜底。
- 动效：必须尊重 `prefers-reduced-motion: reduce`（base.css 已全局兜底，新动效无需处理）。
- 装饰性内容（水印、纯装饰图形）标记 `aria-hidden="true"`，可豁免对比度要求。

## 10. 层级

只能使用 `--z-*` 令牌：canvas 0 / dock 100 / inspector 200 / popover 300 / toast 400 / modal 500 / tooltip 600。

## 11. 动效

`--ui-duration-fast` 140ms（hover、按下）/ `--ui-duration-base` 200ms（展开、弹窗）；曲线 `--ui-ease`。

## 12. 检查

- 进度审计：`node frontend/src/design/styleAudit.cjs`；防回退：`--check`（任一指标高于 `audit-baseline.json` 即失败）。
- 迁移完成一批后，用 `--write-baseline` 更新基线，并在同一次提交中提交基线文件。
