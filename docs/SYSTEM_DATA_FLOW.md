# 3D-AICIVS 系统数据流总览

> 本文按**当前代码路径**整理，不按产品愿景画。
> 配套图：[system-data-flow.png](assets/system-data-flow.png)
> 生成脚本：`scripts/render_system_data_flow.py`
> 单 SKU 内部流转（字段/门禁/未装排查）：[SKU_LIFECYCLE.md](SKU_LIFECYCLE.md)
> 下一步算法方案（柱位模板/前瞻/回溯）：[STACK_LOOKAHEAD_ALGORITHM.md](STACK_LOOKAHEAD_ALGORITHM.md)

![3D-AICIVS 系统数据流](assets/system-data-flow.png)

## 0. 读图方式

| 颜色 | 含义 |
|:---|:---|
| 绿色 | 单柜装柜主链路 |
| 蓝色 | 订单级多柜规划 |
| 橙色 | 人工编辑 / 反馈 / 学习 |
| 红色 | 独立校验 / 交付门禁 |
| 灰色 | 管理 / 鉴权 / SaaS |
| 紫色虚线 | 语义层（已实现，尚未接入主链路） |

图中四个泳道：

```
① 客户端 / 前端
② API / 编排
③ 求解 / 校验 / 门禁
④ 数据 / 反馈 / 学习 / 运营
```

## 1. 单柜装柜主链路

### 1.1 请求进入

```
浏览器
  └─ index.html + frontend/src
       POST /api/v1/loading/jobs
       （兼容 /api/v1/pack、/api/v2/pack）
```

`backend/server.py` 负责：

- 鉴权 / SaaS 配额 / 求解并发闸门；
- 请求体大小与参数校验；
- 解析 `container` / `manifest`；
- 调用 `InputAdapter`；
- 调用 `precheck_manifest` 做约束可满足性预检；
- 通过 `detect_scenario` + `build_product_options` 生成策略选项；
- 通过 `UnifiedSolver.solve()` 求解；
- 计算装载顺序、方案评分、候选方案；
- 通过 `LoadingAPIService` 注册结果；
- `/api/v1/loading/jobs` 返回 `job_id` + `result_url`；`/api/v1/pack` 或 `/api/v2/pack` 返回完整结果（含 `solutionId` / `loadingJobId`）。

### 1.2 解析与语义

```
manifest / container
  └─ backend/solver_v2/api/adapter.py: InputAdapter
       ├─ Container
       └─ CargoSKU[]
```

语义层（**规划中，尚未接入主链路**）：

```
manifest 要求文本
  └─ backend/solver_v2/constraints/semantic.py
       SemanticRule:
         phase / zone / door_closure /
         stack / orientation / optionality /
         fragile / priority / diagnostics
```

图中用紫色虚线标出，表示“已实现但未接管 solver”。

### 1.3 求解

```
UnifiedSolver
  ├─ PASS1–4：主区/墙/层/间隙
  ├─ PASS4.5：刚性恢复
  ├─ PASS4.6：弹性填充
  ├─ LNS：可选破坏-重建
  └─ 每次放置前：_check_candidate_validity_with_reason
```

求解器内部只有一条生产路径：`UnifiedSolver`。  
`BaselineGreedySolver`、CP-SAT、搜索/束搜索等不是生产路径。

### 1.4 校验与门禁

```
候选 placements
  ├─ 统一候选门禁（solver 前置）
  ├─ IndependentGlobalValidator
  │    碰撞 / 支撑 / 层数 / 朝向 / 载重 / 越界
  └─ DeliveryGate
       PASS / WARN / REJECT
       规则：config/delivery_gate.json
```

**模型、编辑、建议都不能绕过这两层。**

### 1.5 结果与回读

```
SolverSolution
  ├─ SequencePlanner：真实拓扑装载顺序
  ├─ Evaluation：plan score / grade / deductions
  ├─ Geometry QA：空腔 / 顶层台阶 / 重心等
  └─ OutputAdapter：legacy response
        placedBoxes / metrics / planScore / plans

LoadingAPIService
  ├─ build_loading_result：layout / cargo / scene /
  │  animation / camera / sequence / repair
  ├─ register_solver_output
  ├─ register_alternatives（候选方案）
  └─ LoadingJobStore（内存 LRU，默认 32；TTL 1h）
```

前端回读：

```
GET /api/v1/loading/{solutionId}
GET /api/v1/loading/{solutionId}/plans
GET /api/v1/loading/{solutionId}/plans/{idx}
GET /api/v1/loading/{solutionId}/layout
GET /api/v1/loading/{solutionId}/sequence
GET /api/v1/loading/{solutionId}/export
```

对应前端模块：

- `frontend/src/visualizationCore.js`
- `frontend/src/sceneManager.js`
- `frontend/src/packingAnimation.js`
- `frontend/src/dataImportExport.js`

### 1.6 失败路径

```
输入非法           → 4xx INPUT_INVALID
约束不可满足       → CONFIG_UNSATISFIABLE
SaaS 配额不足      → 402/403
求解器忙           → 429 SOLVER_BUSY
候选非法           → 不提交
DeliveryGate REJECT→ 结果标记，不视为可交付
```

## 2. 订单级多柜（M1–M3）

```
浏览器订单规划弹窗
  └─ frontend/src/orderPlanner*.js
       POST /api/v1/orders/plan
         └─ OrderPlanService
              ├─ 柜型选择 / 数量拆分 / 多站统计
              ├─ 每柜调用 UnifiedSolver
              ├─ 每柜注册 LoadingAPI job
              └─ OrderPlan 记录

前端轮询
  GET /api/v1/orders/{order_id}
    └─ 每柜再 GET /api/v1/loading/{solutionId}
```

关键约束：

- 编排层不改 PASS1–5；
- 多站语义复用 `loading/multistop.py`；
- 未装刚性件显式进入 `unplaced + suggestions`；
- 单柜 `/api/v1/loading/jobs` 行为不变。

## 3. 人工编辑 / 反馈 / 学习

### 3.1 采集入口

| 用户动作 | API | 持久化 |
|:---|:---|:---|
| 方案对比后“采用” | `POST /api/v1/feedback/plan-adoption` | `feedback.db:plan_feedback` |
| 专家候选选择 | `/api/v1/annotations` / harness | `data/annotations/*.jsonl` |
| 人工移动/旋转/锁定/交换/删除/新增 | `POST /api/v1/feedback/edits` | `feedback.db:edit_events` |
| 编辑建议 | `POST /api/v1/feedback/suggest-edits` | 返回候选，不落库 |
| 编辑校验 | `POST /api/v1/feedback/validate` | 不落库 |
| 完成编辑会话 | `POST /api/v1/feedback/edit-session` | `feedback.db:edit_sessions` |
| 反馈汇总 | `GET /api/v1/feedback/summary` | 读 SQLite |
| 运营后台看板 | `/api/v1/admin/*` | `saas.db` / 反馈汇总 |

编辑/建议路径的关键约束：

```
前端候选
  → Feedback API
  → validate_layout()
      ├─ InputAdapter
      ├─ IndependentGlobalValidator
      └─ DeliveryGate
  → 接受才保留；拒绝事件也记录（负样本）
```

### 3.2 数据到模型

```
data/annotations/*.jsonl
data/feedback.db(plan_feedback)
        │
        └─ scripts/build_plan_ranking_dataset.py
              └─ plan_ranking_dataset.jsonl
                    └─ scripts/train_plan_ranker.py
                          └─ data/models/plan_ranker.json

data/feedback.db(edit_events/edit_sessions)
        │
        └─ scripts/build_edit_dataset.py
              └─ edit_dataset.jsonl
                    └─ scripts/train_edit_ranker.py
                          └─ data/models/edit_ranker.json
```

模型接入：

```
AICIVS_PLAN_RANKER=1   → 候选排序影子输出
AICIVS_EDIT_RANKER=1   → 编辑建议重排
默认关闭                → 不改变系统推荐/交付
```

原则：

- 模型只做排序/建议，不生成 placement；
- 模型输出必须仍过验证器 + 门禁；
- 删除模型文件或去掉环境变量即可回退。

## 4. 管理 / 鉴权 / SaaS

```
admin.html + frontend/src/admin/*
  └─ /api/v1/admin/*
       ├─ admin_api.py
       └─ saas/admin_store.py → data/saas.db
            users / orders / quota / audit / shares

登录 / 注册 / 计费
  ├─ POST /api/v1/auth/register
  ├─ POST /api/v1/auth/login
  ├─ POST /api/v1/billing/checkout
  ├─ POST /api/v1/billing/webhook/{provider}
  └─ POST /api/v1/share
```

SaaS 模式下，装柜请求会经过：

```
鉴权 → 配额检查/扣减 → entitlements → 求解
```

## 5. 数据资产总表

| 数据 | 位置 | 生命周期 |
|:---|:---|:---|
| 求解 job / 候选方案 | `LoadingJobStore` 内存 | LRU 32 / TTL 1h；重启丢失 |
| 采用反馈 | `data/feedback.db:plan_feedback` | 持久化 |
| 编辑事件 | `data/feedback.db:edit_events` | 持久化，含负样本 |
| 编辑会话 | `data/feedback.db:edit_sessions` | 持久化，含空腔 KPI |
| 专家标注 | `data/annotations/annotations.jsonl` | 持久化 |
| 候选排序训练集 | `plan_ranking_dataset.jsonl` | 脚本生成 |
| 编辑训练集 | `edit_dataset.jsonl` | 脚本生成 |
| 模型 | `data/models/*.json` | 可删除回退 |
| SaaS 数据 | `data/saas.db` | 持久化 |
| 运营审计 | `data/saas.db:audit` | 持久化 |

## 6. 当前系统边界（必须知道）

1. **生产单柜只有 `UnifiedSolver` 一条路径**；
2. **模型/编辑/建议都不能绕过独立验证器和交付门禁**；
3. **语义层 `semantic.py` 已实现，但尚未接入主链路**；
4. **门区严格 A 的结果仍受门区混合堆叠限制**；
5. **旧 88.51% 包含门封件越界，不能作为当前合规基线**；
6. **真实采纳/编辑数据目前仍为 0**，P1/P3 只有合成 smoke；
7. **生产接入评审仍为 No-Go**（租户隔离/审计/监控/回滚演练未完成）。

## 7. 可编辑 Mermaid 源

```mermaid
flowchart TB
  subgraph C[客户端]
    UI[浏览器 UI]
    EDIT[人工编辑]
    ORDER[订单规划]
    FEED[专家标注/采用]
    ADMIN[运营后台]
  end

  subgraph A[API/编排]
    SRV[server.py]
    LOAD[LoadingAPIService]
    OPS[OrderPlanService]
    FAPI[Feedback API]
    AAPI[Admin API]
  end

  subgraph S[求解/校验]
    AD[InputAdapter]
    SEM[SemanticRule]
    PRE[Precheck/Policy]
    SOL[UnifiedSolver]
    VAL[IndependentGlobalValidator]
    SEQ[SequencePlanner]
    GATE[DeliveryGate]
    OUT[OutputAdapter]
  end

  subgraph D[数据/学习]
    FDB[(feedback.db)]
    ANN[(annotations.jsonl)]
    DS[(datasets)]
    MOD[(models)]
    SDB[(saas.db)]
  end

  UI --> SRV --> AD --> PRE --> SOL
  SEM -. 规划中 .-> PRE
  SOL --> VAL --> SEQ --> GATE --> OUT
  OUT --> LOAD --> UI
  EDIT --> FAPI --> FDB
  FEED --> ANN
  FDB --> DS --> MOD --> FAPI
  FAPI --> VAL
  ORDER --> OPS --> SOL
  OPS --> LOAD
  ADMIN --> AAPI --> SDB
```

> 图与本文以当前仓库代码为准；研究脚本（门区块、局部降层、刚性救援、CP-SAT 等）不进入生产路径。
