# 设计系统统一：执行计划与分工

- **规划 / 设计决策 / 审查**：Opus（本规划方）。负责写任务提示词、定验收标准、审查 diff 和验收结果。
- **执行**：用户手动切换的执行模型。每次领取 `prompts/` 下的一个任务文件，完成后交回交接清单。
- **流程**：规划方写提示词 → 执行方完成并交接 → 规划方审查（看 diff、重跑验收） → 用户提交 → 下一阶段。
  每阶段的提示词在上一阶段审查通过后才编写，因为后面的决策依赖前面的结果。

## 已确定的设计决策

| 决策 | 内容 | 来源 |
|:---|:---|:---|
| 基准 | 1920×1080，1rem=16px | 用户 |
| 缩放档位 | <1.25 → 1x（小屏不缩小）；1.5x / 2x / 3x / 4x | 用户 |
| 风格 | 沿用浅色 Slate + `#2563eb`，重点是消除组件之间的割裂感 | 用户 |
| 范围 | 主应用、用户中心、管理后台；不改 algorithm_space.html、test_dashboard.html | 用户 |
| 规格 | 字号 12/13/14/16/20/24；控件高 28/32/40；圆角 4/6/8/12/pill；4 级阴影；SVG 图标替换 emoji | 用户同意，见 SPEC.md |
| 小屏策略 | 用布局档位 `data-layout`（wide/regular/narrow/mini）和 `data-layout-h`（normal/short）驱动收紧，替代 max-width 断点 | 规划方，P2 |
| 控件规格 | 控件字重统一 600；选中态用浅底，主色实底只表示主操作；轨道内按钮 24px / 圆角 4px | 规划方，P3a |
| 布局阈值 | 按设计像素（vw/scale）计算：wide≥1760，regular≥1440，narrow≥1024，mini<1024；short = 高度<860 | 规划方，P2 |

## 阶段

| 阶段 | 内容 | 状态 | 提示词 |
|:---|:---|:---|:---|
| P0 | 规格文档、审计脚本、基线 | ✅ 完成 | — |
| P1 | 令牌合并与规格标尺 | ✅ 完成 | — |
| P2 | 缩放引擎定档、布局档位、替换断点 | ✅ 完成（已审查） | `prompts/P2-viewport-scale.md` |
| P3a | 控件家族统一（按钮 / Chip / 分段 / 页签）+ 旧类名过渡桥 | ✅ 完成 | `prompts/P3a-control-family.md` |
| P3b | 浮层统一（Modal 4 套 → 1、Toast、Tooltip、菜单） | ✅ 完成 | overlay-bridge.css |
| P3c | Icon 组件（SVG 替换 emoji）+ 工具栏 narrow 档"更多"收纳 + 对照页 | 🔶 部分完成（icons.js / toolbarOverflow.js 已建，业务页未全面替换） | icons.js |
| P3d | 全量审查与修整：字号下限、文字色阶 AA、语义色分工、焦点环、减少动效、硬编码色收敛 | ✅ 完成 | — |
| P3e | 细节精调 + 货单库（保存/载入/删除）+ 中下部改上下两栏 | ✅ 完成 | — |
| P4-5a | 运营后台按功能重建（分组导航 / 面包屑 / 页头 / 令牌化样式） | ✅ 完成（本轮） | — |
| P4-5b | 练功房实时刷新改为增量更新（不再整页重绘） | ✅ 完成（本轮） | — |
| P4-1 | 主界面顶栏 / 工具栏 / 抽屉（index.html + appBase.css） | 待编写 | — |
| P4-2 | 用户中心（saasClient.js 登录/注册/账号弹窗） | 待编写 | — |
| P4-3 | 订单规划弹窗（orderPlannerStyles.js → CSS 类） | 待编写 | — |
| P4-4 | deliveryCard / rightInspector / toast / exportOptions / 标注模块 | 待编写 | — |
| P4-5 | 管理后台（admin.css / views.js / admin.html） | 待编写 | — |
| P5 | 防回退守卫测试（新增 pytest，接入 styleAudit --check） | 待编写 | — |

## 每阶段的通用验收

1. 改动的 JS 通过 `node --check`。
2. 前端契约测试（7 个 pytest 文件）全部通过。
3. `node frontend/src/design/styleAudit.cjs --check` 通过：任一指标不得上升。P4 各批完成后由规划方审查，确认指标下降后再更新基线。
4. `node frontend/tests/layoutCheck.mjs` 在 6 个分辨率下 issueCount 都为 0。
5. `node frontend/tests/componentSpecCheck.mjs` 控件规格无偏差（P3a 起）。
6. `node frontend/tests/contrastCheck.mjs` 文字对比度无不达标项（P3d 起）。
7. 页面无 JS 控制台异常（除无 GPU 环境下的 WebGL 提示）。
8. 用户在浏览器中目视确认（规划方当前无法读取截图）。

## 基线记录

- styleAudit（P1 后）：hex 1110 / rgba 286 / px 720 / 规格外字号 281 / 规格外圆角 122 / 字面量阴影 94 / 内联 style 418 / 旧类名 208 / emoji 215。
- layoutCheck（P2 前）：1366 与 1536 处于 compact 档（root 12.48px / 12.8px），6 个尺寸 issueCount 均为 0。
- componentSpecCheck（P3a 前）：主页 110 / design-system.html 45 / admin.html 6 个不合规样本；P3a 后三页均为 0。
- 审查修整（P3d）前后对比：
  - 硬编码 hex：487 → 325；规格外字号：141 → 0；<12px 字号：84 → 0
  - 页面级对比度不达标文字：7 → 0（新增 `frontend/tests/contrastCheck.mjs` 作为门禁）
  - 组件规格不合规：148 → 0；布局溢出（6 分辨率 + 后台）：0 → 0
- 细节精调（P3e）：
  - 修掉隐藏的 11px 令牌 `--ui-text-2xs`（现 12px），管理后台 RSI 三处 11px 字号收口
  - 新增货单库（前端 `manifestLibrary.js` + `design/manifest-library.css` + 后端 `backend/saas/manifests.py` 与 `/api/v1/manifests`）
  - 中下部改为上下两栏：上=货单列表（跨左两列），下=柜型选择（左）+ 货物锚点（右），顶/侧视图右列通栏
- 后台重建（P4-5a）：
  - 结构：4 个功能分组的侧栏（概览 / 商业化 / 质量与数据 / 算法进化）+ 面包屑 + 页头（标题 + 说明）
  - `admin.css` 重写为令牌化样式（433 行），硬编码颜色与裸 z-index 清零
  - 练功房性能面板配色令牌化：图例与折线在浅底上的对比度从 2.28:1 提升到 AA
- 后台登录修复（P4-5c）：
  - 现象：输入正确密码后仍停在登录页，像是"登不进去"；服务端日志显示 login 200 + /admin/me 200 + /admin/overview 200 全部成功
  - 根因：`.login-shell { display: flex }` 的优先级高于 UA 的 `[hidden] { display: none }`，
    `hidden=true` 后登录遮罩依旧铺满全屏，盖住了主框架
  - 修复：补 `.login-shell[hidden] { display: none; }`；已用浏览器验证 首次进入 / 错误密码 / 正确密码 / 退出 / 刷新保持 五种状态
  - 教训：给带 `display` 的类加 `hidden` 属性时必须配套写 `[hidden]` 规则
- 练功房实时刷新（P4-5b）：
  - 原先每 2.5s 调用一次 `load()` 整页重绘 → 改为 `AdminRsiView.update()` 分段增量替换
  - 实测：连续 3+ 轮轮询后，性能面板 DOM 节点未更换、折线历史保留、滚动位置不变、
    下拉框选中态不变；新增 `frontend/tests/rsiIncremental.test.cjs` 钉住该行为
- 已知无关失败：`frontend/tests/manifestWorkflow.test.cjs`（清单解析，与样式无关）。
