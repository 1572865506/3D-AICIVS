# 3D-AICIVS 全链路架构排查与清理方案

> **文档日期**：2026-12-13  
> **审计范围**：前端全部算柜入口 → 后端 HTTP/API 路由 → 求解引擎分发 → 底层装柜算法与 RSI 生产配置 → 并发与容器部署  
> **宪章红线（`AGENTS.md`）**：严格遵守不可变宪法层（`constraints.py`、`bounds.py`、`independent_validator.py`、`frozen_v2/v3_suite.json` 零修改）、老单体 `unified_solver.py` 冻结仅作基线/兜底不做特性修改、新建模块 ≤ 350 行与 `tmp_path` 隔离测试。  
> **当前状态**：纯深度排查与方案输出阶段，**尚未修改任何业务代码**，待确认后按 P0 → P1 → P2 分步实施。

---

## 一、大白话总览：现在程序到底乱在哪里？

把整条「点按钮 → 后端路由 → 底层求解 → 渲染 3D」的链路从头拆开后，发现当前项目存在 **6 个非常隐蔽、彼此打架的“套娃乱象”**：

1. **挂羊头卖狗肉，而且还会偷偷换人**：
   - 前端页面下拉框默认写着 `UnifiedSolver · 严格 A（生产）`，传给后端 `algorithmMode="unified"`（且商业模式下这个下拉框被隐藏，列表里根本没有 `rsi`）。
   - 后端收到 `unified` 后走默认分支，因为环境变量 `AICIVS_SOLVER_MODE` 默认是 `rsi`，**实际跑的是 RSI 引擎**；更魔幻的是，前端默认带了 `alternatives=1`（多方案对比），后端在备选循环里**硬编码再跑一遍老单体 `UnifiedSolver`**，然后 `rank_plans` 二选一——**最后页面上展示的 3D 结果，可能是 RSI，也可能被老单体备选悄悄替换了，而用户完全看不出来！**
2. **选了原型模式不生效，选了实时推演不仅不推还漏鉴权**：
   - 在默认环境下，切到 `proto_ems` / `proto_ems_flex6` 会被后端静默劫持进 RSI，**压根没执行原型代码**。
   - 勾选「实时推演」（`/api/v1/loading/jobs/progressive`）时，既**漏掉了 SaaS 鉴权与配额扣减**，又因为 `construct.py` 回调的是 `Placement` 对象而 `service.py` 按 `dict.get()` 读取报错被静默吞掉，导致全程 0 箱推送。
3. **RSI 全局冠军选了个“偏科生”，把抗空腔开关全关了**：
   - `scripts/rsi_set_global_champion.py` 直接拿 6 个精英在**各自不同考卷**上的分数硬比，考卷最容易拿高刚性率（99.07%）的杂货铺精英 `high_het_code_g83` 赢成了全国总冠军（`global_champion`）。
   - 它在杂货铺为了提速，把 `enable_composite=false`、`enable_floor_first=false`、`lns_iters=2`、`top_cap_floor_penalty=0.0` 全关/压低了；北极星实测（`data/rsi/reports/north_star/2026-12-13-global.md`）已证实，它在生产口径下**反而不如默认种子基因组（Δutil = -0.802pp，W/T/L = 4/9/11）**！
4. **现引擎底层存在“空腔惩罚恒为 0”等代码级硬伤**：
   - `ems.py` 落位切分时已经直接删光了小于最小剩余箱边的碎片空间，导致 `objective.py` 计算 `dead_cavity_penalty` 时扫描死空腔**几乎恒返回 0.0**；
   - `lns_iters=2` 让 `lns.py` 里 4 种内置算子（`it % 4`）的后两种（释放铺底 `top_cap`、重排高 Z 顶层）沦为**永远不会执行的死代码**；
   - 进化评分算子 `scorer_high_h_g83.py` 反向奖励 `min_rem_dim` 变大，诱使搜索**优先把小箱子清光**，后半程没小箱填缝。
5. **多柜规划、托盘模式、历史快照资产各有断层**：
   - 订单多柜规划（`OrderPlanner`）不接 `algorithmMode`，底层默认跑 `RSISolverFacade`，但注册 3D 时忘传 provenance，前端强行伪造显示 `solver: "UnifiedSolver"`；
   - 托盘模式硬编码 `UnifiedSolver`，丢弃 `timeBudgetSec`，展开原箱后未跑完整物理验证；
   - 本机 `active_champion.json` 当前引用的算子/模型文件都在，但 **105 个历史快照中存在 165 条 `policy_id` 文件缺失**（一旦回滚即报 `MODEL_NOT_FOUND`），且 `data/rsi/` **0 文件入 Git**，换机/容器部署即空盘。
6. **并发模型受限于单进程 GIL，Dockerfile 缺关键运行依赖**：
   - `server.py`（多线程）、`job_queue.py`（线程池）、`orders.py`（**单线程 `max_workers=1` 串行**）全部挤在同一个 Python 进程里争抢 GIL；
   - 本机未编译 Rust 加速核 `aicivs_core`，一直在跑纯 Python fallback；
   - `Dockerfile` 只装了 `openpyxl Pillow`，缺失 `numpy`（导致 RSI 导入即崩溃）、`PyMuPDF/fitz`（导致 PDF 导出崩溃）、未拷贝 `admin.html`、未构建 `aicivs_core`。

---

## 二、项 1：前端全部算柜入口盘点

> 前端 API 根路径由 `index.html:6` 的 `<meta name="loading-api-base" content="/api/v1">` 定义，经 `frontend/src/backendSwitch.js:38-43` 读取拼接。全仓**不存在** `/api/v1/calculate` 或独立 `/api/v1/pallet` 路由，单柜（含托盘）均走 `/api/v1/loading/jobs*`。

### 2.1 前端算柜入口全景表

| # | 业务场景 | 触发函数 & UI 位置 | 目标 API 链路 | 默认请求参数（`algorithmMode` / `engine` / 预算等） |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **主工作台 · 单柜同步算柜（散箱 & 托盘）** | `window.runSmartPackingAlgorithm(true)`（`index.html:6660`）<br>触发：`#btn-run-packing`（`L591`）、导入自动算柜（`L3604`）、过期重算（`L10726-10728`）、`Ctrl+Enter`（`L11096-11098`） | `POST /api/v1/loading/jobs` → `GET /api/v1/loading/{jobId}`（`index.html:6776` → `frontend/src/backendSwitch.js:154-165, 187-191`） | `index.html:6739-6757`：<br>• `solverVersion: 'v2'`<br>• `algorithmMode`: `$('#hud-algo-select').value \|\| 'unified'`（**默认 `'unified'`**）<br>• **无 `engine` 字段**<br>• `mode`: `'BALANCED'`（`mec` 策略时 `'MAX_COMPACT'`）<br>• `timeBudgetSec: 30`（前端超时 300s，`backendSwitch.js:14`）<br>• `randomSeed: 42`<br>• `doorOpenStability: true`<br>• `palletMode`: 默认 `'none'`（可选 `EUR_EPAL`/`US_GMA`/`ISO_1100`）<br>• `industrialTolerancePreset`: 默认 `'standard'`<br>• `alternatives: 1`（**默认 2 方案**，`index.html:2785`） |
| 2 | **主工作台 · 渐进式 / 实时推演** | 同 `runSmartPackingAlgorithm`（`index.html:6758-6774`），需勾选 `#hud-progressive-toggle`（`L180-183`，`.dev-only`，默认关） | `POST /api/v1/loading/jobs/progressive` → 每 300ms 轮询 `GET /api/v1/loading/{jobId}/progress?cursor=0` → `GET /api/v1/loading/{jobId}`（`backendSwitch.js:208-246`）；遇 404/405 自动回退入口 1（`index.html:6770-6778`） | 复用入口 1 同一份 `_payload`（`algorithmMode` 默认 `'unified'`、`timeBudgetSec: 30`） |
| 3 | **主工作台 · 多方案切换** | `window.switchPlan(index)`（`index.html:6003-6033`），点击 `#ph-plans` 的 `.ph-plan-btn`（`L5820-5826`） | `GET /api/v1/loading/{jobId}/plans/{index}`（`index.html:6016` → `backendSwitch.js:169-173`） | 无请求体（拉取本次算柜缓存的第 `index` 个方案） |
| 4 | **主工作台 · 订单级多柜规划** | `OrderPlanner.start(payload)`（`frontend/src/orderPlanner.js:119-149`），由 `#btn-order-planning` → `#op-start` 触发（`frontend/src/orderPlannerUI.js:106-113, 208-234`） | `POST /api/v1/orders/plan` → 轮询 `GET /api/v1/orders/{orderId}`（1s）→ 「查看 3D」拉 `GET /api/v1/loading/{solutionId}`（`orderPlanner.js:135-165, 195-215`） | `frontend/src/orderPlannerUI.js:224-233`：<br>• **未传 `algorithmMode`**<br>• **未传 `engine`**<br>• **未传 `palletMode` / `industrialTolerancePreset`**<br>• `objective`: `'MIN_COST'`（可选 `MIN_CONTAINERS`）<br>• `maxContainers: 10`，`timeBudgetSec: 120`，`perContainerTimeBudgetSec: 8`，`finalTimeBudgetSec: 0`，`randomSeed: 42` |
| 5 | **测试看板 · 批量回归测试** | `test_dashboard.html` 的 `startTest()`（`test_dashboard.html:1026-1068`） | `POST /api/v1/harness/run` → `GET /api/v1/harness/status` | `test_dashboard.html:1038-1044`：仅传 `{ tier, container, tags, limit, timeout: 120 }`，**无 `algorithmMode` / `engine`** |
| 6 | **运营后台 · RSI 进化/测试** | `admin.html` → `frontend/src/admin/app.js:302, 326` | `POST /api/v1/admin/rsi/jobs`、`POST /api/v1/admin/rsi/tests/run` | 仅后台调度训练与测试，非面向业务用户的算柜入口 |
| 7 | **算法空间页（`algorithm_space.html`）** | 无算柜入口 | 无 API 调用 | 纯静态架构与公式展示页（`algorithm_space.html:360`） |
| 8 | **未挂载遗留客户端（僵尸代码）** | `frontend/src/apiClient.js:50-91`（全仓未被任何 `<script>` 加载）；`frontend/src/api/loadingApi.ts:9-24` | 降级调用已不存在的 `/api/solve`、`/api/validate`、`/api/status/{id}`（404） | `apiClient.js:56-61` 硬编码 `algorithmMode: 'unified'`, `timeBudgetSec: 20` |

### 2.2 UI 下拉框与“为何默认 `unified` 且缺少 `rsi`”的真相

全项目唯一的算法内核下拉框在 `index.html:170-179`：

```html
<!-- index.html:170-179 -->
<div class="model-gen-badge dev-only wb-model-badge" id="hud-model-badge">
  <select id="hud-algo-select" class="wb-model-select">
    <option value="unified">UnifiedSolver · 严格 A（生产）</option>
    <option value="auto">通用泛化引擎 · Auto 自适应路由 (P2)</option>
    <option value="v2">通用泛化引擎 · V2 EMS+Block+LNS (P2)</option>
    <option value="proto_ems">原型 · 双向EMS+混高块 (默认朝向)</option>
    <option value="proto_ems_flex6">原型 · 双向EMS+混高块 (6向放开)</option>
  </select>
</div>
```

**原因查实（4 点叠加）**：
1. **HTML 列表漏加 `rsi` 且首项是 `unified`**：5 个 `<option>` 均未设 `selected`，浏览器默认选中首项 `unified`；自 RSI 上线以来从未在前端加过 `<option value="rsi">`。
2. **全仓没有任何 JS 初始化或 `localStorage` 持久化逻辑操作该控件**：`hud-algo-select` 全仓仅出现 3 次（定义 `L172`、算缓存签名 `L3015`、拼请求体 `L6741`），`saveAppState` / `restoreAppState`（`index.html:2942-2996`）均不读写 `algorithmMode`。
3. **商业模式被 CSS 隐藏但值依然生效**：父容器带 `.dev-only`（`index.html:67` 规则 `body:not(.dev-mode) .dev-only{display:none !important;}`），普通用户看不见它，但发请求时 JS 仍读取这个隐藏下拉框的 `.value`（恒为 `'unified'`），且有三处硬编码兜底 `'unified'`（`index.html:3016, 6741`、`apiClient.js:58`）。
4. **前后端语义错位**：前端文案写着 `UnifiedSolver · 严格 A（生产）`，传 `'unified'` 到后端后，后端走默认求解器 `_build_default_solver`（`backend/server.py:213-220`），而 `AICIVS_SOLVER_MODE` 默认是 `'rsi'`，于是底层实际跑的是 `RSISolverFacade`！

### 2.3 前端引擎与版本快照 ID 展示现状（严重盲区）

- **主工作台顶部 KPI HUD / 交付体检卡（`DeliveryCard`） / 算柜完成 Toast**：`index.html:605-640, 6882, 6892`、`frontend/src/ui/deliveryCard.js:145-166` **完全不展示**实际引擎、模式、`snapshot_id`、`genome_id`，Toast 文案写死 `'3D-AICIVS 智能算柜引擎'`。
- **右侧「方案体检」Tab 底部 `#ph-provenance`（`index.html:1042, 5900-5917`）**：需手动切 Tab 并滚到底部才可见，仅展示 `pv.solver` / `pv.profile` / `pv.policy`；**未渲染 `pv.algorithmMode`**（后端已返回 `server.py:2048`），且后端单柜 provenance（`server.py:2045-2067`）**压根没把 RSI 的 `snapshot_id`、`genome_id`、`niche`、`routing_mode` 传出来**。
- **多柜规划结果弹窗（`frontend/src/orderPlannerRender.js:323-389`）**：完全不展示引擎与版本快照；点击「查看 3D」后因为 `orders.py:452-458` 未传 provenance，`service.py:234-235` 甚至会**伪造显示 `UnifiedSolver`**。

---

## 三、项 2：后端路由与求解引擎全链路追踪

### 3.1 当前真实调用链路图（含“套娃”与断层）

```mermaid
flowchart TD
    UI_Single["index.html 单柜/托盘<br/>(默认 algorithmMode='unified', alternatives=1)"]
    UI_Prog["index.html 实时推演<br/>(.dev-only)"]
    UI_Order["orderPlannerUI.js 多柜规划<br/>(无 algorithmMode)"]
    Legacy_V1["外部/遗留 POST /api/v1/pack<br/>(无 solverVersion='v2')"]

    API_Jobs["POST /api/v1/loading/jobs<br/>& /api/v2/pack (server.py:1692)"]
    API_Async["POST /api/v1/jobs<br/>(server.py:1389)"]
    API_Prog["POST /api/v1/loading/jobs/progressive<br/>(server.py:1546 · 漏SaaS鉴权!)"]
    API_Order["POST /api/v1/orders/plan<br/>(server.py:1240 -> orders.py:101)"]

    Pallet["solve_palletized()<br/>(pallet_unwrapper.py:152)<br/>硬编码 UnifiedSolver + 丢预算"]
    Adapter["solve_with_engine()<br/>(engine/adapter.py:105)"]
    DefaultS["_build_default_solver()<br/>(server.py:213 · 读 AICIVS_SOLVER_MODE)"]
    AltLoop["alternatives 备选循环<br/>(server.py:1945-1993)<br/>硬编码 UnifiedSolver + rank_plans 覆盖!"]

    RSIFacade["RSISolverFacade / solve_rsi_plan<br/>(rsi/facade.py:76,242)"]
    V2Engine["solve_v2_construct()<br/>(engine/construct.py:426)"]
    LegacySolver["UnifiedSolver (冻结老单体)<br/>(solver/unified_solver.py:384)"]
    ProtoEMS["solve_bidirectional_ems()<br/>(bidirectional_ems_prototype.py:478)"]
    V1Packer["IndustrialSmartContainerPacker<br/>(industrial_packer.py · 绕过全部校验与鉴权!)"]
    OrderPlanner["OrderPlanner (max_workers=1 串行)<br/>(planning/order_planner.py + planner_fill.py)"]

    UI_Single --> API_Jobs
    UI_Prog --> API_Prog
    UI_Order --> API_Order
    Legacy_V1 --> V1Packer

    API_Jobs -->|"palletMode != none"| Pallet
    API_Async -->|"palletMode != none"| Pallet
    API_Prog -->|"palletMode != none"| Pallet
    Pallet --> LegacySolver

    API_Jobs -->|"algo in (v2,auto,rsi)"| Adapter
    API_Async -->|"algo in (v2,auto,rsi)"| Adapter
    API_Prog -->|"algo in (v2,auto,rsi)"| Adapter

    API_Jobs -->|"unified/proto_ems/其他"| DefaultS
    API_Async -->|"unified/proto_ems/其他"| DefaultS
    API_Prog -->|"unified/proto_ems/其他 (漏写algo)"| DefaultS

    API_Jobs -->|"alternatives>0 (非托盘)"| AltLoop
    AltLoop --> LegacySolver

    Adapter -->|"rsi"| RSIFacade
    Adapter -->|"v2"| V2Engine
    Adapter -->|"auto (0.65 RSI + 0.35 Legacy)"| RSIFacade
    Adapter -->|"auto 兜底"| LegacySolver

    DefaultS -->|"默认 AICIVS_SOLVER_MODE=rsi"| RSIFacade
    DefaultS -->|"AICIVS_SOLVER_MODE=legacy"| LegacySolver

    RSIFacade --> V2Engine
    RSIFacade -->|"非法解/legacy_guard"| LegacySolver
    LegacySolver -->|"仅 legacy 且 algo=proto_ems*"| ProtoEMS

    API_Order -->|"pop('algorithm_mode')"| OrderPlanner
    OrderPlanner -->|"默认 rsi"| RSIFacade
    OrderPlanner -->|"legacy"| LegacySolver
```

### 3.2 六大模式 + 隐藏别名精确执行矩阵

> 前置条件：默认 `AICIVS_SOLVER_MODE=rsi`（`backend/server.py:215`），且本机 `data/rsi/budget_calibration.json:2` 配置了 `prod_equiv_steps = 11368`。

| 模式 | 默认环境实际执行 (`SOLVER_MODE=rsi`) | `SOLVER_MODE=legacy` 时执行 | 预算机制（挂钟 vs 步数） | 硬约束复检链 |
| :--- | :--- | :--- | :--- | :--- |
| **`unified`** | `server.py:1853` → `RSISolverFacade.solve()` → `solve_rsi_plan()` → `solve_v2_construct()`（全局冠军） | `server.py:1853` → `UnifiedSolver.solve()`（冻结老单体多 trial） | **默认**：双预算 `ExecutionBudget(max_steps=11368, wall_timeout_s=budget_s)`（谁先到谁停，`facade.py:119-124`）。<br>**legacy**：纯挂钟 `t0 + time_budget`（`unified_solver.py:642-649`）。 | **默认**：`construct.py` 复检 → `facade.py:138` `validate_plan_hard_constraints`（非法则触发 `legacy_guard`）→ `facade.py:293` `IndependentGlobalValidator` → `evaluate_delivery`（**同一解连验 3 次**）。<br>**legacy**：`IndependentGlobalValidator` → `evaluate_delivery`（**不跑** `validate_plan_hard_constraints`）。 |
| **`rsi`** | `server.py:1842` → `solve_with_engine(engine='rsi')` → `solve_rsi_plan()` → `solve_v2_construct()` | 与左侧一致（忽略环境变量） | 双预算 `ExecutionBudget(max_steps=11368, wall_timeout_s=budget_s)` | `construct.py` → `facade.py:138` `validate_plan_hard_constraints` → `server.py:228` `IndependentGlobalValidator` → `evaluate_delivery`。 |
| **`v2`** | `server.py:1842` → `solve_with_engine(engine='v2')` → `route_solver_config()` → `solve_v2_construct()`（通用默认权重，**不加载 RSI 基因组/算子/策略网**） | 与左侧一致 | **纯挂钟、无步数预算**；且 `construct.py:446` 将 `hard_deadline = now + max(3.5, budget_s * 3.0)`（**挂钟被放大 3 倍**）。 | `construct.py` → `adapter.py:152` `validate_plan_hard_constraints` → `server.py:228` `IndependentGlobalValidator` → `evaluate_delivery`。 |
| **`auto`** | `server.py:1842` → `solve_with_engine(engine='auto')`（`adapter.py:154-171`）：先 `0.65*budget` 跑 RSI；若合法且 `gap<=6%` 直接返回，否则 `max(0.8, 0.35*budget)` 跑 `UnifiedSolver` 并择优 | 与左侧一致 | RSI 段双预算（`11368` 步 + `0.65*budget` 挂钟）；兜底段老单体纯挂钟 `max(0.8, 0.35*budget)`。 | RSI 段已验 + `adapter.py:163` 再验 `validate_plan_hard_constraints`；老单体段 `IndependentGlobalValidator` + `adapter.py:167` `validate_plan_hard_constraints`；回 `server.py:228` 再验一次。 |
| **`proto_ems`** | **静默失效！** 落入 `else` → `RSISolverFacade`（`facade.py` 不读 `algorithm_mode`，完全不跑原型） | 进入 `UnifiedSolver.solve()`（`unified_solver.py:441-448`）→ `solve_bidirectional_ems(..., flexible_unspecified=False)`（注：`progressive` 路由因 `server.py:1591` 漏传 `algorithm_mode` 仍失效） | **默认**：同 RSI。<br>**legacy**：**完全无预算控制**（未传 `time_budget`，固定跑 3 策略 × 主区 500 轮 + 单箱 3000 轮，`bidirectional_ems_prototype.py:384,428,483`）。 | **legacy**：仅内部调 `IndependentGlobalValidator` 做软惩罚打分（**不强制硬过滤，也不跑 `validate_plan_hard_constraints`**）→ `evaluate_delivery`。 |
| **`proto_ems_flex6`** | **静默失效！** 同上被劫持到 RSI | 同上，执行 `solve_bidirectional_ems(..., flexible_unspecified=True)`（放开未锁立放且非易碎货的 6 向旋转） | 同 `proto_ems`（无预算控制） | 同 `proto_ems`（且 `L485` 校验用的是放宽朝向后的 `effective_cargo`，而非原始货单）。 |
| *隐藏别名：`legacy`* | HTTP 传 `algorithmMode="legacy"` **无效**，依然走 `else` → RSI！仅 Python 内部 `solve_with_engine(engine="legacy")` 或 `AICIVS_SOLVER_MODE=legacy` 有效 | 走 `UnifiedSolver` | — | — |

### 3.3 订单多柜规划 `planner_fill.py` 审计

- **底层默认引擎**：`backend/solver_v2/planning/planner_fill.py:32-40` 与 `backend/api/orders.py:467-476` 逻辑一致——读 `AICIVS_SOLVER_MODE`（默认 `'rsi'`），因此**默认调用 `RSISolverFacade(spec)`**（外包 `_GatedSolver`），仅设 `legacy` 时回退 `UnifiedSolver`。注释（`orders.py:17`、`order_planner.py:5,46-47`、`planner_fill.py:5`）仍写“只调用 UnifiedSolver”，已严重过期。
- **是否支持 `algorithmMode` / `engine`**：**不支持**。`OrderPlanRequest`（`planning/models.py:78-94`）无此字段，且 `orders.py:164-166` 显式执行 `solver_options.pop("algorithm_mode", None)` 剥离。
- **元数据造假**：`orders.py:452-458` 调用 `register_solver_output` 时未传 `algorithm_provenance`，导致 `service.py:234-235` 回填默认假值 `{"solver": "UnifiedSolver", "profile": "STRICT_A"}`。

### 3.4 僵尸入口、重复封装、安全缺口与参数透传丢失汇总

| 类别 | 具体问题与精确位置 | 实际后果 |
| :--- | :--- | :--- |
| **僵尸代码 / 死路由** | ① `backend/solver_worker.py`（288 行，零引用，硬编码老单体）<br>② `backend/api/loading_progress.py`（240 行，零引用，与 `service.py` 两套不兼容协议）<br>③ `backend/solver_v2/solver/stack_search/`（10 文件，仅单测引用）<br>④ `frontend/src/apiClient.js`（未挂载，请求不存在的 `/api/solve` 等 404 路由）<br>⑤ `backend/api/routes/loading_export.py:3-6`（返回假文件名空壳） | 维护心智负担重，极易误改死代码 |
| **安全缺口** | ① `POST /api/v1/loading/jobs/progressive`（`server.py:1546-1690`）**完全遗漏 SaaS 鉴权与配额扣减**<br>② 遗留 `POST /api/v1/pack`（不带 `solverVersion="v2"`，`server.py:2117-2142`）**绕过鉴权、配额、大小校验、并发门控与所有物理验证** | 存在免费刷算柜配额与无验证输出风险 |
| **三套复制粘贴的算柜逻辑漂移** | `server.py` 中 `/api/v1/jobs`（`L1389`）、`/progressive`（`L1546`）、`/v2/pack & /loading/jobs`（`L1692`）各写一遍；`AICIVS_SOLVER_MODE` 分发在 4 个文件重复（`server.py:213`, `planner_fill.py:32`, `orders.py:467`, `solver_v2/__init__.py:20`） | 改一处漏两处：`progressive` 漏传 `algorithm_mode`、`sequence_report`；`jobs`/`progressive` 写死 `plan_score={'score':0}` 且重算两遍 `evaluate_delivery` |
| **双并发锁互不见面** | `SOLVE_QUEUE`（2~4 线程，`server.py:52`）管异步/主解；`SOLVE_GATE`（1 并发，`server.py:54`）管 `/v2/pack`、`alternatives` 循环（`L1951`）与 `orders.py`（`L257`） | 队列与闸门互不知情，同时抢占 CPU/GIL |
| **`alternatives` 偷换引擎** | 前端默认 `alternatives=1`（`index.html:2785`）；后端 `server.py:1955` 硬编码 `UnifiedSolver` 跑备选，再由 `rank_plans`（`L1986-1993`）覆盖主解 | 用户以为跑 RSI/v2，实际输出可能被老单体备选替换 |
| **参数透传丢失** | ① `proto_ems*` 在默认 RSI 下静默丢失<br>② 托盘模式丢失 `timeBudgetSec`（`pallet_unwrapper.py:192` 未传 `time_budget`，`UnifiedSolver` 不读 `options['time_budget_sec']`）与 `seed`<br>③ `mode`（`FAST`/`BALANCED`/`MAX_COMPACT`）在 RSI/V2 下被忽略（`facade.py:259`）<br>④ 产品选项 `door_open_stability`/`door_seal_confine`/`door_step_depth` 在整个 `engine/` 与 `rsi/` 下**零处读取**<br>⑤ 渐进推演回调在默认 RSI 下因 `Placement` 非 `dict` 抛 `AttributeError` 被 `construct.py:370` 静默吞掉 | 开关点了没效果，实时推演全程黑屏到结束才闪现 |
| **默认预算四处打架** | `index.html`: 30s；`apiClient.js`: 20s；`server.py` 主路由: 20s；`progressive`: 30s；`engine/adapter.py`: 30s；`rsi/facade.py`: 10s；`budget_calibration.json`: 11368 步封顶 | 前端传 30s/60s，RSI 跑满 11368 步就提前收工，而 `v2` 则把预算放大 3 倍 |

---

## 四、项 3：RSI 生产路线、当前冠军配置、并发模型与依赖体检

### 4.1 `facade.py` 与 `routing.py` 实际加载逻辑

- **默认路由模式**：`backend/solver_v2/rsi/routing.py:40-43` 默认 `RSI_ROUTING_MODE="global"`（可设 `experts` 回退 6 场景专家路由）。
- **解析流程**（`facade.py:93-100` → `routing.py:89-100`）：
  1. 提取货单特征并判定 6 场景 `niche`（`general_standard` 等），再映射到 3 大合并组（`standard_mixed` / `fragile_door` / `dense_multi`）；
  2. `global` 模式下直接读取 `active_champion.json` 的 `global_champion`（缺失时用 `_best_elite()` 选分最高精英）；
  3. 尝试读取 `data/rsi/routing_overrides.json` 按合并组覆写最多 3 个参数（`beam_widths`, `rollout_max_steps`, `lns_iters`）——**实测本地不存在 `data/rsi/routing_overrides.json`**，因此所有 6 类场景全部原封不动运行同一个 `global_champion` 配置！
  4. 通过 `OperatorRegistry.load_callable()`（`registry.py:127-146`）加载 `block`/`scorer`/`lns` 算子（缺失则静默回退内置种子算子），通过 `load_policy_hook_with_status()`（`nn_infer.py:309-318`）加载 `policy_id` 策略网络。

### 4.2 `active_champion.json` 资产完整性与“缺失风险”审计

对 `data/rsi/active_champion.json`（`snap_rebaseline_20261213044449`，gen 88）及全量 `data/rsi/snapshots/`（105 个快照）执行了真实加载校验，结果如下：

1. **当前激活快照（本机状态）**：
   - `global_champion`（`high_het_code_g83`）及 6 大精英引用的全部自定义算子（`scorer_high_h_g83.py`、`lns_high_h_g69.py`、`lns_multis_g79.py`、`lns_door_t_g82.py`、`scorer_fragil_g70.py`、`lns_fragil_g1.py`、`scorer_dense__g73.py`、`lns_dense__g38.py`、`lns_genera_g20.py`）和 4 个 `pv_net_v3_20261211_*` 策略模型，在**当前本机**均存在且成功加载（`loaded=True, err=None`）。
   - `seed_blocks_v1` / `seed_scorer_v1` 属于内置 ID（`registry.py:42-46`），直接映射原生函数，无需磁盘文件。
2. **三大真实资产缺失隐患（为何会出现 `MODEL_NOT_FOUND`）**：
   - **隐患 A（历史快照大规模断链）**：扫描 `data/rsi/snapshots/` 全部 105 个快照，发现 **165 处 `policy_id` 引用的模型文件在本地 `data/rsi/models/` 中已不存在**（主要集中在 `snap_gen15` 等 12 月 10 日快照引用的 `pv_net_v3_20261210_*`）。只要在 `admin.html` 执行历史快照回滚，立刻触发 `MODEL_NOT_FOUND`！
   - **隐患 B（跨机路径硬编码与零 Git 跟踪）**：`data/rsi/models/pv_net_v3_20261211_*.json` 中 `npz_path` 仍写死训练机绝对路径 `/home/anthony_wlsuser/aicivs/data/rsi/models/...`（仅靠 `resolve_npz_path()` `nn_infer.py:284-300` 优先找相对 `npz_file` 才幸免）；且 `git ls-files data/rsi` 结果为 **0 个文件**——一旦在新机器、CI 或 Docker 中启动且未手动同步 `data/rsi/models/` 与 `operators/`，所有 `policy_id` 必报 `MODEL_NOT_FOUND`，所有进化算子全部静默退回内置版本！
   - **隐患 C（加载失败仅打 warning 无 UI 告警）**：`facade.py:113-115` 仅写 `logging.warning` 并塞进 `EnginePlan.metadata["policy_error"]`，前端与健康检查接口完全感知不到模型降级。

### 4.3 为什么 `high_het_code_g83` 成了 `global_champion` 且配置如此畸形？

**直接破案（证据链完整）**：
1. **选冠军机制有“跨考卷硬比”的结构性 Bug**：
   - `scripts/rsi_set_global_champion.py:34-46` 与 `backend/solver_v2/rsi/routing.py:72-86` 的 `_best_elite()` 遍历 6 个精英，直接比较它们在**各自场景考卷**上的 `FitnessScore.sort_key()`。
   - `backend/solver_v2/rsi/constitution.py:160-192` 的 `sort_key()` 第一档看 `is_valid`，第二档看 `rigid_tier()`（`avg_rigid_fulfillment_pct >= 99.0` 才进最高的 6 档）。
   - 查看 `data/rsi/active_champion.json` 六大精英在各自考卷上的刚性履约率：
     - `high_hetero_mixed`（杂货铺零散混装，天然好填缝）：**99.07%（唯一进入 6 档！）**
     - `dense_thin_panel`：95.32%（4 档）
     - `general_standard`：94.79%（3 档，尽管其平均利用率 **85.57%** 是全场最高！）
     - `multistop_lifo`：90.81%（3 档）
     - `door_thin_seal`：84.82%（2 档）
     - `fragile_top_cap`：80.37%（2 档）
   - 于是**拿“最容易拿高刚性率的小学算术卷”考到 99.07% 的偏科生 `high_het_code_g83`，直接力压所有选手当选了全局冠军**！
2. **杂货铺特化参数反噬常规/大批量/易碎货单**：
   - `high_het_code_g83`（`active_champion.json:728-769`）为适应 20+ SKU 杂货铺，进化出了极端特化配置：
     - `enable_composite: false`（`L755`）、`enable_floor_first: false`（`L757`）、`lns_iters: 2`（`L754`）、`beam_widths: [1, 2]`（`L747-750`）、`branch_k: 4`（`L752`）；
     - `dead_cavity_penalty: 2.3788`（`L737`）、`wall_compactness_bonus: 3.9109`（`L741`）、`top_cap_floor_penalty: 0.0`（`L742`）、`support_contact_bonus: 97.2258`（`L740`）；
     - 配有杂货铺专用算子 `scorer_high_h_g83.py` 和 `lns_high_h_g69.py` + 杂货铺策略网 `pv_net_v3_20261211_033644`。
   - **官方北极星实测已经亮红灯**：`data/rsi/reports/north_star/2026-12-13-global.md:8-14` 显示，该全局冠军在综合考卷上：
     - train 口径 vs seed：**Δutil = -0.328pp**（W/T/L = 5/10/9）；
     - prod 口径 vs seed：**Δutil = -0.802pp**（W/T/L = 4/9/11）！
   - 反观 `general_standard` 精英（`general__cma_g35_5757`，`active_champion.json:607-650`）：`enable_composite: true`、`enable_floor_first: true`、`lns_iters: 7`、`beam_widths: [1, 2, 4]`、`branch_k: 6`、无外挂偏科策略网、常规单平均利用率 85.57%，结构健康得多！

### 4.4 并发模型（GIL 瓶颈）与 Dockerfile / 部署依赖体检

1. **并发模型体检（全员单进程多线程，严重受 GIL 制约）**：
   - HTTP 服务：`backend/server.py:291, 2183` 使用标准库 `ThreadedHTTPServer(ThreadingMixIn, HTTPServer)`（单进程多线程）。
   - 单柜队列：`backend/api/job_queue.py:34-38, 105` 使用 `ThreadPoolExecutor(max_workers=clamp(cpu, 2, 4))`（同进程线程池）。
   - 多柜规划：`backend/api/orders.py:287, 293` 使用 **`ThreadPoolExecutor(max_workers=1)`**（**单进程、单线程完全串行**！）。
   - RSI 后台任务：`backend/api/rsi_admin_api.py:246` 使用 `threading.Thread`。
   - **实害**：装柜算法（EMS 切分、束搜索、LNS、验证器）是 100% Python CPU 密集型计算。CPython GIL 导致线程池并发不仅无法多核加速，反而互相争抢 GIL，且**一个重度单柜/多柜请求会直接拖慢同进程里的静态文件、进度轮询与 `/api/v1/health` 探针**（容易触发 Docker `HEALTHCHECK` 3 秒超时误判重启）。
2. **`Dockerfile` 与本地运行环境依赖缺失清单**（对照 `Dockerfile:1-35` 与全仓实际 `import`）：

| 依赖 / 资产 | 生产代码中实际使用位置 | `Dockerfile` 现状 | 本机 Python 环境现状 | 缺失后果 |
| :--- | :--- | :--- | :--- | :--- |
| **`numpy`** | `backend/solver_v2/rsi/nn_infer.py:25`（被 `facade.py:43` 顶层无条件导入） | ❌ **缺失**（`L14` 仅装 `openpyxl Pillow`） | ✅ 已安装 | **Docker 容器内调用默认 RSI 引擎直接 `ModuleNotFoundError` 崩溃！** |
| **`PyMuPDF` (`fitz`)** | `backend/api/export/pdf_builder.py:14` 等 5 个导出模块顶层导入（被 `export_report.py:15` 引用） | ❌ **缺失** | ✅ 已安装 | **Docker 容器内点击「导出 PDF 报告」直接崩溃！** |
| **`aicivs_core`（Rust PyO3 加速核）** | `backend/solver_v2/engine/_accel/__init__.py:33`（源码在 `native/aicivs_core/`，有 `native/build.sh`） | ❌ **未编译安装** | ❌ **未安装**（`No module named 'aicivs_core'`） | 自动降级纯 Python，EMS 切分热点性能损失明显 |
| **`admin.html`** | `backend/api/security.py:22` 白名单允许访问 `/admin.html` | ❌ **未 `COPY`**（`L17-20` 仅拷贝了 `backend/`, `config/`, `frontend/`, `index.html`） | ✅ 存在 | Docker 容器内访问 `/admin.html` 返回 404 |
| **`data/rsi/` 资产包** | `active_champion.json`、`budget_calibration.json`、`operators/`、`models/` | ⚠️ 依赖 `docker-compose.yml:21` 宿主挂载 `./data:/app/data`；裸跑镜像为空目录 | ✅ 当前快照齐全（历史快照缺 165 个模型） | 裸镜像/新机器部署后无冠军配置与策略模型 |

---

## 五、项 4：空腔成因的代码层快速排查（通用几何逻辑）

现引擎产生大空腔，是 **“底层 6 处代码级结构缺陷” × “偏科全局冠军 `high_het_code_g83` 放大效应”** 叠加造成的。

### 5.1 底层代码级 6 大结构缺陷

1. **`dead_cavity_penalty` 在代码层几乎恒为 0（最核心 Bug）**：
   - `construct.py:280, 358` 每次提交块时调用 `ems.place(b, min_dim=md)`，`ems.py:168-191` 直接把 `min_dim <= md` 的碎片空间全部剪枝丢弃。
   - 随后 `objective.py:159-162` 调用 `ems_set.dead_volume(min_dim)`（`ems.py:279-284`）去统计 `s.min_dim < md` 的空间体积——**早就被剪光了，所以返回值几乎恒为 `0.0`**！同时对尺寸 `>= min_dim` 但被锁死的中大型内部空腔完全无感知。
2. **复合块生成器（`blocks.py`）能力天花板 + 全局冠军彻底关闭**：
   - 即使打开 `enable_composite=True`，`blocks.py:252-270` 仅生成满宽/满深/单列、`Y` 仅减 1 列且 `X` 固定 `nx=1`；缺少老单体 `composite_strip.py:1246-1310, 1934-1971` 的 **同 SKU 0°/90° 任意列数拼宽 + 多排深度同步（`r_a*dx_a ≈ r_b*dx_b`）**。
   - `_merge_two_blocks`（`blocks.py:148-161`）硬卡 `bbox 填充率 >= 0.88`，导致常见长宽比 `<0.8` 的箱子 0° 与 90° 各自单排拼接时被直接拒掉；且 `blocks.py:282-296` 只做两两合并、原料池仅 6~11 个、`ems.volume < 3%` 禁止复合。
   - 在 `high_het_code_g83` 下 `enable_composite=false`（`active_champion.json:755`），初始构造与 ID-Beam 100% 禁用复合块；`id_beam.py:153`、`floor_first.py:166,181,237`、`lns.py:106,120` 也硬编码 `enable_composite=False`。
3. **EMS 选位与回填的三大几何盲区（`ems.py` / `construct.py` / `lns.py`）**：
   - **缺少 X 轴 `-X` 反向贴前墙落位**：`construct.py:234, 287` 仅在 Y 轴支持贴左右壁，**X 轴永远只能贴 `ems.x0` 正向落位**。细长易倾覆箱在墙间凹槽中无法贴 `ems.x1` 获取前向支承，会被 `construct.py:347` 的 `strict_tipping` 全部拒掉，直接留下死空腔（对比老单体 `unified_solver.py:2609-2883` 的双向贴墙）。
   - **EMS 硬截断与提前放弃**：`ems.py:91, 232-235` `max_spaces=360` 按 `(x0, z0, -vol)` 截断，大中小混装高碎片化时直接丢弃中后段合法大空间；`id_beam.py:103-104` 每步仅看前 2~3 个 EMS；`construct.py:418` 与 `id_beam.py:151` 对遍历次数过早 `break`。
   - **`gap_fill_state` 上限过低且无跨墙平齐顶面聚合**：`lns.py:69-138, 212, 274` 单箱回填步数上限仅 `90~110` 次，大量小箱缝隙填不完；且缺少老单体的精确侧壁长条缝填补（`unified_solver.py:2448-2607`）与跨墙连续平齐顶面聚合铺顶（`unified_solver.py:2885-3071`）。
4. **`lns.py` 粗暴一刀切 + `lns_iters=2` 导致半数算子变死代码**：
   - `lns.py:240` 按 `op_kind = it % 4` 轮转：0=低填充切片、1=最大空腔切片、2=释放铺底 `top_cap`（`L171-177, 256`）、3=高 Z 顶层重排（`L242-247`）。当 `lns_iters=2` 时，**算子 2 和 3 永远不会执行！**
   - 拆除采用 `max_x <= cut_x` 一刀切后半柜（`lns.py:263`），再跑单次 `greedy_rollout(max_steps=160)`（`L269`，大批量单甚至重排不完），缺乏老单体 `unified_solver.py:6904-7180` 的「空腔外扩 0.8m 局部壳层拆除」。
5. **`top_cap` 判定口径分裂**：
   - `blocks.py:52-57` 的 `_is_top_cap_sku` 判了 `max_stack_layers <= 1` 却**漏判 `CargoClass.FRAGILE`**；
   - `objective.py:39-48` 与 `router.py:62-71` 判了 `CargoClass.FRAGILE` 却**漏判 `max_stack_layers <= 1`**！
6. **`high_het_code_g83` 权重与算子的多重反向激励**：
   - `enable_floor_first=false`（`active_champion.json:757`）跳过 `floor_first.py` 的 **2D MaxRects 底座面积摊平（`spread_h = base_vol / floor_area`，`L206`）** 与 **按 `max_cap_dz` 精准留顶（`L203, 207`）**；
   - `top_cap_floor_penalty = 0.0`（`L742`）叠加 `support_contact_bonus = 97.23`（`L740`），导致 `top_cap` 铺地面**零惩罚还白赚触地高分**；
   - `scorer_high_h_g83.py:8-9` 叠加 `+200.0 * (placed_vol/c_vol + min_rem_dim/min_c_dim)`，把体积权重拉高至 `349.7` 淹没空腔与紧致度项，且对“最小剩余箱边变大”给巨额奖励，**迫使搜索尽早把小箱用完**；
   - `lns_high_h_g69.py:6-15` 硬编码 `0.58 * Lx` 切片，既不看空腔位置也不调 `gap_fill_state`，步数上限仅 70~123 步。

### 5.2 三大通用几何场景成因速查表

| 通用场景 | 典型空腔形态 | 核心代码级成因 |
| :--- | :--- | :--- |
| **A. 少 SKU 大批量非整除尺寸** | 侧壁贯穿整柜的 0.15~0.45m 长条死缝、门端整片空带 | ① `enable_composite=false` + `blocks.py` 缺 0°/90° 混宽与深度同步；② `dead_cavity_penalty` 恒为 0，搜索分不清死缝大小；③ 无 `-X` 贴前墙导致细长 90° 旋转箱被 `strict_tipping` 拒掉；④ `lns_iters=2` 且重排步数仅 160。 |
| **B. 高比例 `top_cap` 不可压顶** | `top_cap` 铺满地板，上方整片垂直空间永久报废 | ① `enable_floor_first=false` 跳过底座面积摊平与 `max_cap_dz` 留空；② `top_cap_floor_penalty=0` + `support_contact_bonus=97.23` 反向鼓励落地；③ `lns_iters=2` 使 `op_kind=2`（释放底层 `top_cap`）成死代码；④ `blocks.py` 与 `objective.py` `top_cap` 判定口径分裂；⑤ `pv_net` 重排无 `cap_pri` 保护。 |
| **C. 大中小混装** | 大箱间零碎空隙、凹凸顶面与中后段留空 | ① `scorer_high_h_g83` 反向奖励先清光小箱；② 无多 SKU 宽度拼墙与“看剩余防死缝”惩罚；③ `ems.py` `max_spaces=360` 截断丢失中后段空间；④ `gap_fill_state` 单箱步数上限 90~110 且无跨墙平齐顶面聚合、无局部壳层 LNS。 |

---

## 六、项 5：《程序架构整理与清理方案》

### 6.1 整理后的清爽目标架构

核心理念：**“一条统一求解分发总线 + 三档清晰正式模式 + 原型收归开发者抽屉 + 全链路真实引擎/快照透出”**。

```mermaid
flowchart LR
    subgraph Frontend["前端统一接入"]
        WB["主工作台单柜/推演/托盘<br/>默认 algorithmMode='rsi'"]
        OP["多柜规划 OrderPlanner<br/>默认 algorithmMode='rsi'"]
        HUD["全局引擎徽章 & 交付卡<br/>实时展示: 引擎 · 模式 · snapshot_id · genome_id"]
    end

    subgraph BackendAPI["后端统一入口层 (单一核心管线)"]
        Pipeline["unified_pack_pipeline()<br/>鉴权/配额 -> 校验 -> 预算规范 -> 并发池 -> 单次硬验证 -> provenance"]
        Dispatch["resolve_solver_engine(algorithm_mode)<br/>唯一路由真相 (无暗中切换)"]
    end

    subgraph Modes["收敛后的求解模式"]
        M_RSI["rsi (默认唯一生产)<br/>RSI 进化引擎 + 修复后的通用全局冠军"]
        M_V2["v2 (生产对照/无模型兜底)<br/>纯净通用构造+Beam+LNS"]
        M_Legacy["unified (冻结历史守门员)<br/>仅作基线对比与兜底"]
        M_Dev["proto_ems / proto_ems_flex6<br/>仅 dev-mode + 显式允许才可见可用"]
    end

    WB --> Pipeline
    OP --> Pipeline
    Pipeline --> Dispatch
    Dispatch --> M_RSI
    Dispatch --> M_V2
    Dispatch --> M_Legacy
    Dispatch -.->|"仅 dev_mode"| M_Dev
    Pipeline -->|"返回完整 algorithm_provenance"| HUD
```

### 6.2 模式收敛与命名规范（彻底告别“挂羊头卖狗肉”）

| 模式值 | 定位 | 面向谁可见 | 底层实际执行 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| **`rsi`** | **默认正式生产引擎** | 全体用户（默认） | `solve_rsi_plan()`（健康全局冠军 / 按 `RSI_ROUTING_MODE` 路由） | 唯一主干生产路线；兼容历史未传 `algorithmMode` 的调用默认映射至 `rsi`。 |
| **`v2`** | **正式对照 / 纯引擎模式** | 开发者 & 高级设置 | `solve_v2_construct()`（纯规则与默认权重，不加载神经网络与进化算子） | 用于排除 RSI 进化模型干扰、验证底层几何算法改进。 |
| **`unified`** | **冻结历史兜底** | 开发者 & 兼容回退 | `UnifiedSolver`（**真正执行老单体，不再暗中劫持到 RSI！**） | 遵守 `AGENTS.md` 铁律 2：仅作基线对照与兜底，不加新特性。 |
| **`auto`** | **可选融合（次级/观察）** | 开发者选项 | `solve_with_engine(engine='auto')`（RSI 优先 + 老单体兜底） | 仅保留在高级对比，待 RSI 全面胜出后可下线。 |
| **`proto_ems` / `proto_ems_flex6`** | **实验原型（收敛归档）** | 仅 `dev-mode` 且需后端开启 `AICIVS_ENABLE_PROTO_MODES=1` | 显式路由到 `solve_bidirectional_ems()`（**不再静默落入 RSI**，未开启时返回明确 400 错误） | 彻底杜绝“选了原型实际跑了 RSI”的假象，未来可直接迁入 `_archive/`。 |

> **关键原则**：消除 `AICIVS_SOLVER_MODE` 对显式 `algorithmMode` 的暗中篡改！仅当请求**未传 `algorithmMode`** 时，才按环境变量决定默认模式（默认 `'rsi'`）；只要前端/调用方显式传了 `unified` / `v2` / `rsi`，后端必须言行一致地执行对应引擎，并在响应中如实回报！

### 6.3 分阶段落地清单（P0 / P1 / P2）

#### 【P0 立即止血：修安全漏洞、修全局冠军、修 Docker 必崩依赖、消除“偷换引擎”】

| 编号 | 任务 | 改动要点 | 涉及文件 |
| :--- | :--- | :--- | :--- |
| **P0-1** | **修复当前异常的 `global_champion` 与路由覆写** | 1. 修正 `scripts/rsi_set_global_champion.py` 与 `routing.py:_best_elite()`：**严禁拿不同考卷的分数跨场景硬比**，改为基于统一全场景综合考卷（如 `frozen_v3` / `val_v3` 全部 6 场景并集）的 `FitnessScore` 挑选 `global_champion`；<br>2. 立即执行一次统一评估，将健康的通用冠军（优先验证 `general__cma_g35_5757` 或默认 seed 基线，确保 `enable_composite=true`、`enable_floor_first=true`、`lns_iters>=8`、`top_cap_floor_penalty>=16`）写为新快照 `snap_global_*` 替换 `high_het_code_g83`；<br>3. 增加 `data/rsi/routing_overrides.json`（符合 `routing.py:37` 的 ≤3 项覆写规范），为 `fragile_door` 与 `dense_multi` 保证足够 `lns_iters` 与 `beam_widths`；<br>4. 编写离线自检脚本校验 `active_champion.json` 与所有可回滚快照的算子/模型文件完整性，对缺模型的陈旧历史快照在 `admin.html` 标记「资产缺失/不可回滚」。 | `scripts/rsi_set_global_champion.py`<br>`backend/solver_v2/rsi/routing.py`<br>`data/rsi/active_champion.json`（通过脚本生成新快照）<br>`data/rsi/routing_overrides.json`<br>`backend/api/rsi_admin_api.py` |
| **P0-2** | **修补 2 个安全缺口与 `alternatives` 偷换引擎问题** | 1. 给 `POST /api/v1/loading/jobs/progressive` 补齐 SaaS 鉴权与配额扣减；<br>2. 下线或加鉴权+开关保护遗留 V1 `POST /api/v1/pack`（默认拒绝无 `solverVersion='v2'` 请求，或强制要求环境变量 `AICIVS_ALLOW_LEGACY_V1=1`）；<br>3. 修复 `server.py:1955` 的 `alternatives` 备选方案循环：**禁止硬编码 `UnifiedSolver`**，改为与主方案使用同一套引擎（仅切换不同 `seed` / 策略偏好），避免主方案被老单体暗中覆盖！ | `backend/server.py` |
| **P0-3** | **打通单一真源的引擎分发与全链路 `provenance` 透出** | 1. 抽离 `backend/api/solver_dispatch.py`（≤200 行）：统一白名单校验 `algorithmMode`，言行一致分发 `rsi` / `v2` / `unified` / `auto` /（dev 开关下的）`proto_ems*`；<br>2. 统一 `RSISolverFacade`、`solve_with_engine`、`OrderPlanService`、托盘模式在 `algorithm_provenance` 中返回标准结构：`{ engine, algorithmMode, solver, routingMode, niche, routedGroup, snapshotId, genomeId, generation, policyId, policyLoaded, policyError, accelBackend, budgetMode, stepsUsed, maxSteps }`；<br>3. 修复 `orders.py:452` 与 `service.py:234`，禁止再伪造 `solver: "UnifiedSolver"`。 | `backend/api/solver_dispatch.py`（新建）<br>`backend/server.py`<br>`backend/api/orders.py`<br>`backend/api/service.py`<br>`backend/solver_v2/rsi/facade.py`<br>`backend/solver_v2/planning/planner_fill.py` |
| **P0-4** | **统一前端默认 `rsi` 接入与可见的引擎/快照徽章** | 1. 更新 `index.html:172-179` 下拉框：首项改为 `<option value="rsi" selected>RSI 自进化引擎（生产默认）</option>`，保留 `v2`、`unified`（标注「冻结兜底」）、`auto`，将 `proto_ems*` 归入 `<optgroup label="实验原型（仅开发）">`；<br>2. 更新 `index.html:3016, 6741` 默认兜底值为 `'rsi'`，并在 `saveAppState`/`restoreAppState` 持久化（商业模式固定用 `'rsi'`）；<br>3. 在主工作台交付体检卡（`deliveryCard.js`）、方案体检 `#ph-provenance`（`index.html:5900`）与多柜弹窗（`orderPlannerRender.js`）增加**引擎与快照小徽章**（例如 `RSI · snap_global_xxx · general_cma_g35`，若 `policyError` 非空则显示黄色降级提示）；<br>4. 多柜规划前端 `orderPlannerUI.js` 允许在 `dev-mode` 下选择 `algorithmMode`（默认 `'rsi'`），后端 `orders.py` 白名单放行正式模式（仍拒绝 `proto_ems*`）。 | `index.html`<br>`frontend/src/ui/deliveryCard.js`<br>`frontend/src/orderPlannerUI.js`<br>`frontend/src/orderPlannerRender.js` |
| **P0-5** | **修复 `Dockerfile` 缺失依赖与容器构建** | 1. 在 `Dockerfile` 中补齐 `numpy`、`PyMuPDF`（建议抽独立 `requirements-prod.txt` 锁定版本）；<br>2. 补上 `COPY admin.html ./admin.html`；<br>3. 增加多阶段构建（Rust builder stage 编译 `native/aicivs_core` wheel 并安装到运行镜像），同时在本机执行 `native/build.sh` 激活 Rust 加速核；<br>4. 明确生产部署时 `data/rsi/` 的打包/挂载与启动自检策略（`/api/v1/health` 返回 `rsi_snapshot_id`、`policy_loaded`、`accel_backend`）。 | `Dockerfile`<br>`requirements-prod.txt`（新建）<br>`docker-compose.yml`<br>`backend/server.py`（健康检查增强） |

#### 【P1 架构瘦身与核心 Bug 修复：消除重复、修复参数丢失与空腔代码硬伤】

| 编号 | 任务 | 改动要点 | 涉及文件 |
| :--- | :--- | :--- | :--- |
| **P1-1** | **合并 `server.py` 三套重复单柜管线 + 清理僵尸代码** | 1. 抽出 `backend/api/pack_pipeline.py`（≤300 行），供 `/api/v1/loading/jobs`、`/api/v2/pack`、`/api/v1/jobs`、`/api/v1/loading/jobs/progressive` 四条路由共享同一套解析、鉴权、求解、拓扑排序、评估与注册逻辑，消除重复验证（同一方案不再连跑 3 次 `IndependentGlobalValidator` / 2 次 `evaluate_delivery`）；<br>2. 修复 `progressive` 回调协议：统一在 `construct.py` 或 `service.py` 适配 `Placement` 对象与 `dict`，让默认 RSI 模式下实时推演真正逐帧出箱；<br>3. 归档/删除确认零引用的僵尸模块：`backend/solver_worker.py`、`backend/api/loading_progress.py`、`frontend/src/apiClient.js`（或明确移至 `_archive/`）、空壳 `loading_export.py`；清理过期 docstring。 | `backend/api/pack_pipeline.py`（新建）<br>`backend/server.py`<br>`backend/api/service.py`<br>`backend/solver_v2/engine/construct.py`<br>清理/归档 4 个僵尸文件 |
| **P1-2** | **修复全链路参数透传丢失** | 1. 托盘模式（`pallet_unwrapper.py`）：显式透传 `time_budget` 与 `seed`，支持通过 `solver_factory` 接入正式引擎，并在展开原箱后补跑 `validate_plan_hard_constraints`；<br>2. 统一默认时间预算（如前后端对齐 `default=20s`，并理清 `RSI_PROD_EQUIV_STEPS` 步数上限与前端 `timeBudgetSec` 的关系——当用户显式传更长预算时按比例放宽步数或标注为“确定性步数定额模式”）；<br>3. `v2` 模式去掉 `construct.py:446` 挂钟放大 3 倍的隐性行为；<br>4. 将产品安全选项（`door_open_stability`、`door_seal_confine`）显式接入 `engine/router.py` 与 `construct.py`，或在前端标注当前引擎支持状态，不再静默丢弃。 | `backend/solver_v2/palletization/pallet_unwrapper.py`<br>`backend/solver_v2/engine/construct.py`<br>`backend/solver_v2/engine/router.py`<br>`backend/solver_v2/rsi/facade.py` |
| **P1-3** | **修复现引擎通用空腔代码级硬伤（不针对单货单调参）** | 1. **修复 `dead_cavity_penalty` 恒为 0**：在 `ems.py` 中独立记录被 `min_dim` 剪枝丢弃的碎片体积累计（或计算“当前已占包络体积 − 已装体积”的真实内部空腔率），让 `objective.py` 的空腔惩罚真正产生梯度；<br>2. **统一 `top_cap` 判定函数**：`blocks.py`、`objective.py`、`router.py` 统一调用同一份 `is_top_cap_sku`（同时包含 `not allow_stacking_on_top`、`CargoClass.FRAGILE`、`max_stack_layers <= 1`、`max_bearing_kg < 1.5*w`）；<br>3. **增强 `blocks.py` 与 `construct.py` 几何能力**：新增同 SKU 0°/90° 混宽+多排深度同步块生成（适度放宽复合块 `min_fill` 至 0.80 并按剩余宽度惩罚死缝）；为 `try_commit_block` 增加 X 轴 `-X` 贴前墙落位以解决细长箱填凹槽被 `strict_tipping` 拒掉的问题；<br>4. **增强 `lns.py` 与 `ems.py`**：将 `lns_iters` 默认下限设为 ≥ 4（保证 4 类算子全覆盖），增加「空腔局部壳层拆除」算子，提高 `gap_fill_state` 单箱步数上限与中后段 EMS 保留策略（避免 `max_spaces=360` 丢弃后段大空间）；<br>5. 每次算法改动必须通过 `frozen_v2` / `frozen_v3` 盲测与 `gate_decision_v2` 门禁验证。 | `backend/solver_v2/engine/ems.py`<br>`backend/solver_v2/engine/objective.py`<br>`backend/solver_v2/engine/blocks.py`<br>`backend/solver_v2/engine/router.py`<br>`backend/solver_v2/engine/construct.py`<br>`backend/solver_v2/engine/lns.py` |

#### 【P2 并发解耦与长期工程化】

| 编号 | 任务 | 改动要点 | 涉及文件 |
| :--- | :--- | :--- | :--- |
| **P2-1** | **解决单进程 GIL 瓶颈与双锁分裂** | 1. 统一 `SOLVE_QUEUE` 与 `SOLVE_GATE` 为单一调度器，消除互相争抢；<br>2. 将计算密集型单柜/多柜求解迁移至 `ProcessPoolExecutor`（多进程 Worker 池，支持进程级超时与隔离，彻底释放 HTTP 主进程 GIL，防止 `/api/v1/health` 与进度轮询卡顿）；<br>3. 订单多柜规划 `OrderPlanService` 解除 `max_workers=1` 限制，支持按 CPU 核数配置并发任务数。 | `backend/api/job_queue.py`<br>`backend/api/orders.py`<br>`backend/server.py` |
| **P2-2** | **RSI 资产制品化与版本同步规范** | 建立“发布级 RSI Bundle”机制（仅把当前通过门禁的 `active_champion.json` + 对应算子 `.py` + 对应 `.npz/.json` 打包归档为不可变发布目录或制品，与离线练功房临时快照解耦），确保新机器与 Docker 镜像开箱即用零 `MODEL_NOT_FOUND`。 | `scripts/rsi_sync_bundle.py`<br>`docs/RSI_TRAINING_DATA_POLICY.md` |

---

### 6.4 风险评估与回归测试方案

#### 风险评估与规避
1. **宪章与基线守护风险**：修改 `engine/`（`ems.py`、`blocks.py`、`objective.py`、`lns.py`）绝不触碰不可变层（`constraints.py`、`bounds.py`、`independent_validator.py`、`frozen_v2/v3_suite.json`），也不修改冻结的 `unified_solver.py`；每次修改前跑 `verify_constitution_integrity()`。
2. **线上兼容性风险**：外部旧集成若继续传 `algorithmMode="unified"` 或不传该字段，需分两步平滑迁移——不传时默认走 `rsi`；显式传 `unified` 时改为真正走冻结 `UnifiedSolver`（并在更新日志明确告知），避免继续语义误导。
3. **全局冠军切换退化风险**：替换 `high_het_code_g83` 前，必须在 `frozen_v3` + `val_v3` + `real_holdout` 三套考卷上用 `gate_decision_v2` 与北极星脚本对比通过，且保留旧快照 `snap_rebaseline_20261213044449` 支持 1 秒热回滚。
4. **多进程序列化风险（P2）**：`ProcessPoolExecutor` 要求请求对象与结果可 pickle，且需在 `if __name__ == '__main__'` / `spawn`（macOS 默认）下无副作用加载模型，因此放到 P2 独立灰度验证。

#### 回归测试方案（所有测试必须用 `tmp_path` 隔离 `data/rsi/`）
1. **宪章与资产完整性测试**：
   - 运行 `pytest tests/test_rsi_*.py` 与 `verify_constitution_integrity()`；
   - 新增单测断言：`active_champion.json` 引用的所有算子与 `policy_id` 在目标目录均可无错加载（`policy_error is None`），且 `_best_elite` 不再跨考卷误选偏科冠军。
2. **全链路路由与参数透传测试（新增 `tests/test_solver_routing_contract.py`）**：
   - 覆盖 `POST /api/v1/loading/jobs`、`POST /api/v1/jobs`、`POST /api/v1/loading/jobs/progressive`、`POST /api/v1/orders/plan`；
   - 断言传入 `rsi` / `v2` / `unified` / `auto` 各自真正命中对应求解器，且返回的 `algorithm_provenance` 包含准确的 `engine`、`algorithmMode`、`snapshotId`、`genomeId`；
   - 断言默认 `alternatives=1` 时备选方案使用与主方案一致的引擎，不再被 `UnifiedSolver` 偷换；
   - 断言 `progressive` 路由受 SaaS 鉴权保护且默认 RSI 模式下能收到非空 `items` 进度快照；
   - 断言托盘模式正确透传 `timeBudgetSec` 且展开后通过硬约束复检；
   - 断言未开启 `AICIVS_ENABLE_PROTO_MODES` 时传 `proto_ems` 返回明确 400 而非静默跑 RSI。
3. **空腔修复与盲测验收（P1-3）**：
   - 运行北极星评测（train + prod + real_holdout）与 `frozen_v3` 6 场景盲测：要求 `0 硬违规`、`0 刚性饥饿`、`0 弹性倒挂`，重点核验「少 SKU 非整除」「高比例 `top_cap`」「大中小混装」三类通用场景的利用率、gap-to-UB 与 P10 托底显著提升。
4. **前端与容器冒烟验证**：
   - 运行 `frontend/tests/` 现有前端单测（含 `backendSwitch.test.cjs` 等），并人工验收主工作台、交付卡、方案体检与多柜弹窗正确展示引擎与 `snapshotId`；
   - 执行 `docker build` + `docker compose up` 验证 `/api/v1/health`、`/admin.html`、默认 RSI 算柜、Excel/PDF 导出全链路 200 OK 且 `aicivs_core` 已激活。
