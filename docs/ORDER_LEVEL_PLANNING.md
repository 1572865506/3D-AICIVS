# 订单级多柜优化 — 设计与实施说明（v0.2）

> 目标：输入一票货，输出“最少柜/最低成本 + 每柜 3D 方案 + 明确不可行原因”。
> 约束：不改 `UnifiedSolver` PASS1–5；把现有求解器当作**单柜 oracle**。
> 默认目标：`MIN_COST`。多站：**一柜多站**，不按站分柜。

---

## 1. 范围

### 做

- 一票货 + 多种柜型（20GP/40GP/40HQ/45HQ…）+ 每柜运费；
- 目标 `MIN_COST`（默认）/ `MIN_CONTAINERS`；
- 每柜可服务多个卸货站，站序由 `unload_stop` 原样透传给求解器；
- 顺序填充、刚性救援、最后一柜合并/降柜型；
- 异步任务 + 进度；每柜注册为独立 3D job；
- 不可行时列出未装 SKU/数量/原因，绝不静默丢弃刚性件。

### 不做（后续）

- 多柜 3D 联合优化（NP-hard；MVP 用启发式编排）；
- 柜型库存/实时运价/订舱；
- 轴重/VGM/危险品 IMDG；
- 跨柜的“先卸柜优先”调度（每柜内部已保证站序）。

---

## 2. 关键设计：一柜多站怎么落地

现有求解器已具备：

1. `backend/solver_v2/loading/multistop.py::plan_stop_regions`
   按各站体积占比把柜长分区：**终点站在柜尾（x 小），第一站在门端（x 大）**；
2. 放置门禁 `MULTISTOP_REGION_VIOLATION`：候选必须落在所属站区段内；
3. 求解前按 `unload_stop` 降序排序：**先装终点站，最后装第一站**。

因此编排层**不拆站**，只做三件事：

- 把“剩余全量货单”（含所有仍存在的 `unload_stop`）交给单柜求解器；
- 捕获 `MULTISTOP_UNSATISFIABLE`（区段容量不足）时，先尝试更大柜型；
  仍失败才退回“该柜只服务部分站”，并标记 `stopSplitFallback=true`；
- 输出每柜 `stops[]`（站序、SKU、数量、区段 x 范围）与 `stopOrder`（降序）。

> 不按站分柜：用户已明确“分柜分站用户可手动完成”，系统默认应尽量让一个柜
> 连续服务多个站，减少柜数。

### 多站容量估算

每多一个站，至少多 0.6m 区段开销。下界估算使用：

```
efficiency = max(0.55, 1 - 0.06 * (stop_count - 1))
k_est = ceil(total_volume / (max_container_volume * efficiency))
```

`k_est` 只用于初始估算/建议，不替代真实求解。

---

## 3. 架构

```
Frontend (orderPlanner.js)
  │ POST /api/v1/orders/plan
  ▼
OrderPlanService (OP-2) ── 鉴权/配额/任务队列/进度
  │
  ▼
OrderPlanner (OP-1, planning/order_planner.py)
  ├── allocation.py        下界/数量拆分/多站统计
  ├── TypeSelector         柜型选择（成本/容积）
  ├── SequentialFiller     UnifiedSolver × N（每次“剩余全量”）
  ├── RigidRescue          未装刚性件救援
  ├── Consolidator         吸收最后一柜/换大柜
  └── Finalizer            逐柜评估 + 订单汇总
  │
  ├── UnifiedSolver        现有生产引擎，零修改
  ├── LoadingAPIService    每柜注册独立 job（3D 复用）
  └── OrderPlanStore       内存 LRU+TTL（MVP）
```

### 模块拆分（每个文件 < 500 行）

```
backend/solver_v2/planning/
├── __init__.py
├── models.py          数据契约
├── allocation.py      下界/数量拆分/多站统计
├── constants.py       共享阈值
├── planner_fill.py    柜型选择 + 单柜求解（FillMixin）
├── planner_repair.py  刚性救援/合并/终检（RepairMixin）
├── planner_report.py  汇总/建议/择优（ReportMixin）
└── order_planner.py   编排入口（组合三个 Mixin）
```

---

## 4. 数据契约（摘要）

### 请求

```json
{
  "orderId": "optional-idempotency-key",
  "manifest": [ /* 现有 sku 数组，含 unloadStop */ ],
  "containerTypes": [
    {"code":"20GP","usable":{"L":5.898,"W":2.352,"H":2.393},
     "maxPayloadKg":28000,"cost":1800,"currency":"USD","available":10},
    {"code":"40HQ","usable":{"L":12.032,"W":2.352,"H":2.698},
     "maxPayloadKg":26500,"cost":3200,"currency":"USD","available":10}
  ],
  "objective": "MIN_COST",
  "maxContainers": 20,
  "timeBudgetSec": 120,
  "perContainerTimeBudgetSec": 8,
  "mode": "BALANCED",
  "policy": "SAFETY_FIRST",
  "randomSeed": 42
}
```

### 响应（结果）

```json
{
  "orderId": "ord_...",
  "status": "complete",
  "feasible": true,
  "objective": "MIN_COST",
  "summary": {
    "containerCount": 3,
    "byType": {"40HQ": 2, "20GP": 1},
    "totalCost": 8200,
    "currency": "USD",
    "avgUtilizationPct": 86.2,
    "rigidCompletionPct": 100.0,
    "unplacedCartons": 0,
    "worstGateVerdict": "WARN",
    "runtimeMs": 84000
  },
  "containers": [
    {
      "index": 1, "type": "40HQ", "cost": 3200,
      "placed": [{"sku":"SKU-01","qty":120}],
      "utilizationPct": 88.1, "weightKg": 18000,
      "stops": [
        {"stop":2,"quantity":80,"region":{"x_start":0.0,"x_end":7.1}},
        {"stop":1,"quantity":40,"region":{"x_start":7.1,"x_end":11.99}}
      ],
      "stopOrder": [2, 1],
      "gateVerdict": "PASS",
      "sequenceFeasible": true,
      "solutionId": "ord_..._c1",
      "loadingApiBase": "/api/v1/loading/ord_..._c1"
    }
  ],
  "unplaced": [],
  "suggestions": [],
  "warnings": []
}
```

---

## 5. 算法（MVP）

```
plan(request):
  remaining = 全量 required
  for candidate_pool in [cost_pool, largest_pool]:
      result = fill(request, candidate_pool)
      keep better by objective

fill(request, pool):
  containers = []
  while remaining 有货 and 柜数 < max and 未超时:
      for option in ordered_options(pool, remaining):
          sol = UnifiedSolver(option).solve(remaining, FAST, budget)
          if sol 放入了至少一箱: break
      if 没有可放柜型: break
      containers.append(sol); remaining -= placed

  containers = rigid_rescue(containers)   # 未装刚性件：塞已有柜 / 新开柜
  containers = consolidate(containers)    # 最后一柜 <75%：吸收/换大柜
  containers = finalize(containers)       # 逐柜复算 + 评估
  return result
```

### 柜型选择

- `MIN_COST`：按 `cost / volume` 升序；若剩余体积 ≤ 最大柜型 60%，优先试小柜（降柜型）；
- `MIN_CONTAINERS`：按容积降序；
- 过滤“最大单件放不进”的柜型；
- 每步最多试 3 种柜型，避免组合爆炸。

### 刚性救援

- 每轮重算 `unplaced_rigid`；
- 逐柜把未装件并入后重解，只有“放入总数增加”才接受；
- 仍装不下且未达 `maxContainers`，新开一柜只装刚性剩余；
- 仍失败 → `feasible=false` + `unplaced` + `suggestions`。

### 合并

- 最后一柜利用率 <75% 时，尝试并入前面任一柜（同柜型或更大柜型）；
- 只有“已放入件不丢失、未装刚性件不增加、总成本不升高”才接受；
- 最多 2N 次重解。

---

## 6. 运行时

| 项 | 默认 | 上限 |
|:---|:---:|:---:|
| 每柜 FAST | 8s | 20s |
| 每柜终检 | 12s | 30s |
| 订单总预算 | 120s | 300s |
| 最大柜数 | 20 | 20 |

- 顺序执行（CPU-bound，线程并行无收益）；
- 复用 `SOLVE_GATE`，每柜 acquire/release；
- 超时返回 `partial` + 已完成柜 + 建议，不抛 500；
- 每柜 `seed = randomSeed + index * 1009`，可复现。

---

## 7. 测试

- 单元测试（FakeSolver，毫秒级）：下界、柜型、拆分、顺序填充、多站透传、
  救援、合并、不可行、超时；
- 集成测试（M2）：3 个合成订单 + 真实 14-SKU 1/2/3 柜；
- 回归：单柜接口零变化；`test_production_path_guard.py` 继续通过；
- L1 → 单测 → L2 → L3。

---

## 8. 里程碑

| 阶段 | 内容 | 状态 |
|:---|:---|:---|
| M0 | 角色权限 + 设计文档 | 完成 |
| M1 | planning 核心 + FakeSolver 单测 | 完成（16 单测 + 真实求解器 smoke） |
| M2 | 真实求解器 + 订单 API + 任务存储 | 完成（异步服务 + 路由 + 真实多站集成测试） |
| M3 | 前端多柜面板 + 逐柜 3D | 完成（Chrome headless 端到端验收） |
| M4 | 错误/进度/配额收口 + L3 | 待开始 |

### 真实客户货单验收（2026-11-21）

脚本：`scripts/run_real_manifest_benchmark.py`（20s/柜，原始文件仅本地保留并 gitignore）。

| 货单 | SKU / 箱数 / CBM | 结果 | 柜型组合 | 运费 | 刚性 | 平均利用率 | gate | 耗时 |
|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| 越南SINGPC 11.26 | 14 / 267 / 29.42 | 1柜 | 40GP×1 | $2600 | 100% | 43.45% | WARN | 27.0s |
| 智慧 9.19 合并 | 81 / 1940 / 76.88 | 2柜 | 40GP×2 | $5200 | 100% | 56.77% | WARN | 183.0s |
| 印尼何总 0805 | 30 / 2474 / 71.58 | 2柜 | 40GP+20GP | $4400 | 100% | 70.93% | WARN | 160.7s |

数据质量说明：

- 越南 SINGPC 原始表无长宽高，解析器按单箱体积 + 标准箱型比反推尺寸（14 行全部 AUTO_FIXED）；
- 印尼何总原始表无单件毛重，按 180kg/m³ 中位密度估算（30 行 NEED_CONFIRM）；
- 三份货单均 0 箱未装、刚性 100%、gate WARN。

选柜对比（确认当前结果不是选柜错误）：

- #2 智慧：2×40GP = $5200 / 2柜；限制 40HQ+20GP 反而 3柜 / $6800；
- #1 越南：1×40GP = $2600 / 1柜；限制 20GP 反而 2柜 / $3600。

修复（2026-11-21）：`3d26001` 曾按名称含“玻璃/易碎”推断 `allow_stacking_on_top=False`，
导致 REAL-81SKU 中液晶玻璃 SKU 成为不可上压孤岛，填充率从 73.19% 跌到 42.03%。
已恢复“未显式声明则默认可上压”，并新增 `tests/test_stacking_defaults.py` 钉住语义：
**“不可压”必须由业务显式声明，不能仅凭名称推断。**
修复后 REAL-81SKU 52.08% → 73.68%（刚性 69.95% → 86.6%），真实 #2 首柜 45.83% → 70.85%；
仍为 REJECT（DG-004 刚性缺口），因为总 CBM 76.88 > 40HQ 76.0，属容量与求解质量遗留问题。

遗留质量点：#2 的两只 40GP 利用率为 45.8% / 67.7%，属于 81 SKU 求解器填充质量
问题（时间预算 20s/柜），不是柜型组合错误；后续应优先优化多 SKU 场景的填充率。

### M4 基准（14-SKU，2026-11-21）

脚本：`scripts/run_order_benchmark.py`（默认 20s/柜、240s 总预算）。

| 指标 | 单柜基线 | 订单级多柜 |
|:---|:---:|:---:|
| 柜型组合 | 1×40HQ | 2柜（40GP×1 + 20GP×1） |
| 装入/请求 | 1754 / 2145 | **2145 / 2145** |
| 刚性完成率 | 99.73% | **100%** |
| 平均利用率 | 87.99%（单柜） | 72.00%（两柜加权） |
| 交付门禁 | WARN | WARN |
| 运行时间 | 49.6s | 148.3s |

结论：单柜基线有 391 箱装不下（含刚性缺口）；订单级多柜用“多一个 20GP”换取
全部装入与刚性 100%，是订单场景的正确取舍。45HQ 单柜在 45/60s 下仍只能装 1871 箱
（剩余 274 箱受几何/约束限制），因此 2 柜是合理结果。

### M3 已实现前端

| 文件 | 职责 |
|:---|:---|
| `frontend/src/orderPlannerStyles.js` | `.op-*` 弹窗样式（不污染全局 CSS） |
| `frontend/src/orderPlannerRender.js` | 中英双语文案、公英制格式化、摘要/进度/结果渲染 |
| `frontend/src/orderPlannerUI.js` | 弹窗挂载、打开/关闭、柜型/运费输入、payload 组装 |
| `frontend/src/orderPlanner.js` | 工具栏入口、`/orders/plan` 调用、轮询、取消、逐柜 3D |
| `index.html` | 脚本挂载 + `window.OrderPlanningBridge`（复用真实 activeManifest/currentSpec/3D 渲染） |

验收（Chrome headless + CDP，真实后端）：

- 工具栏按钮可见（约 61×36），点击打开弹窗；
- 中文/英文、公制/英制切换即时生效；
- 2 站共 160 箱 → 1×40HQ / 刚性 100% / gate WARN / 站序 `2 → 1`；
- 点击“查看 3D”后弹窗关闭，160 个箱体成功渲染到现有 Three.js 场景；
- 修改货单后重新打开，旧订单结果自动隐藏，避免过期方案误导。

### M2 已实现接口

| 方法 | 路径 | 说明 |
|:---|:---|:---|
| `POST` | `/api/v1/orders/plan` | 入队，返回 `202 {orderId, statusUrl}`；若秒级完成可返回 200 |
| `GET` | `/api/v1/orders/{orderId}` | 查询 `queued/running/complete/partial/failed/cancelled` 与结果 |
| `POST` | `/api/v1/orders/{orderId}/cancel` | 请求取消（运行中任务在返回后丢弃结果） |
| `GET` | `/api/v1/loading/{solutionId}` | 每柜独立 3D job，复用现有 LoadingAPIService |

实现要点：

- `backend/api/orders.py`：`OrderPlanService` + `OrderJobStore`（LRU+TTL）+ `_GatedSolver`；
- 每柜注册为 `orderId_c{index}`，`loadingApiBase` 直接可用；
- 汇总 `worstGateVerdict` 取每柜真实 `delivery_gate`（不是 planner 阶段的 UNKNOWN）；
- 多站关键修复 `_offer_quantities`：按单柜目标容积分摊到各站后再交给求解器，
  避免“剩余全量 > 单柜区段容量”直接 `MULTISTOP_UNSATISFIABLE`；
- 配额：M2 MVP 一单扣 1 次；M4 改为按柜扣费。

---

## 9. 已知风险

| 风险 | 对策 |
|:---|:---|
| 多站区段开销导致柜数上升 | 下界估效率、优先大柜、失败时回退“部分站” |
| 顺序填充留下难装件 | 刚性救援 + 求解器 PASS4.5 防饥饿 |
| 最后一柜半空 | 降柜型 + 吸收合并 |
| 柜型组合局部最优 | MVP 接受；后续枚举/DP |
| 50s+ 单柜耗时 | FAST 预算 + deadline + partial |
| 全局求解闸门被占用 | 退避重试 + 队列提示 |
