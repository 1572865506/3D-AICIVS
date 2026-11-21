# 订单级多柜规划 — Agent 角色与权限划分（2026-11 增补）

> 本文件是 `AGENTS.md` 在“订单级多柜规划（Order Planning）”特性上的专项补充规范。
> 与 `AGENTS.md` 冲突时，以 `AGENTS.md` 的安全红线（禁止后处理删箱、禁止饥饿/倒挂、
> 唯一生产路径、测试阶梯）为准。

---

## 1. 目的

订单级多柜规划会同时触及编排、API、前端、测试与多站语义，容易出现“多人改同一文件”
或“算法改动绕过门禁”的冲突。本文件把该特性拆成 7 个角色，明确：

- 谁可以写哪些文件；
- 谁只能读、只能审；
- 跨角色变更如何审批与交接；
- 每个角色的测试门禁与交付物。

---

## 2. 角色定义

### OP-0 集成与发布（Lead Agent）

| 项 | 内容 |
|:---|:---|
| 职责 | 需求裁决、跨角色协调、最终合并、回归门禁、发布签字 |
| 可写 | 全部文件（但不得绕过其他角色的测试门禁） |
| 必须做 | 合并前跑 L1 + 新增测试 + L2；发布前跑 L3；审查最终 diff |
| 禁止 | 以“紧急”为由跳过 L1/L2；直接改算法后不跑基准 |

### OP-1 编排算法 Owner

| 项 | 内容 |
|:---|:---|
| 职责 | 订单编排核心：下界、柜型选择、顺序填充、刚性救援、合并、多站透传 |
| 可写 | `backend/solver_v2/planning/**`；`tests/test_order_planner*.py`（与 OP-4 共管） |
| 可读 | `solver/unified_solver.py`、`loading/multistop.py`、`evaluation/**`、`validation/**` |
| 禁止 | 修改 `unified_solver.py` PASS1–5、`stability/`、`validation/independent_validator.py`；修改 `loading/multistop.py` 需 OP-6 审阅 + OP-0 批准 |
| 交付 | 模块 + 单测 + 设计说明；每次变更附 L1 结果 |

### OP-2 API / 服务 Owner

| 项 | 内容 |
|:---|:---|
| 职责 | 订单 API、任务存储、配额接入、错误码、进度轮询 |
| 可写 | `backend/api/orders.py`；`backend/server.py` 中**仅订单路由挂载块**；`backend/api/request_limits.py` 中订单相关限额（需 OP-0 复核） |
| 可读 | `backend/api/service.py`、`backend/saas/**`、`planning/**` |
| 禁止 | 修改求解器、前端、`loading/multistop.py` |
| 交付 | 路由 + 集成测试 + 错误码表 |

### OP-3 前端 Owner

| 项 | 内容 |
|:---|:---|
| 职责 | “多柜规划”面板、进度、逐柜 3D 切换、导出入口 |
| 可写 | `frontend/src/orderPlanner.js`；`index.html` 中**仅按钮/弹窗容器**；`frontend/src/i18n.js` 中**仅新增 key** |
| 可读 | `frontend/src/backendSwitch.js`、`uiHandlers.js`、`visualizationCore.js` |
| 禁止 | 修改后端、求解器、现有 UI 逻辑（只做增量） |
| 交付 | 可交互面板 + 手工验证记录 |

### OP-4 测试 / 质量 Owner

| 项 | 内容 |
|:---|:---|
| 职责 | 单测、集成测试、回归守护、性能断言、测试数据 |
| 可写 | `tests/test_order_planner*.py`；`tests/fixtures/order_*`；`tests/conftest.py`（仅收集配置，需 OP-0 同意） |
| 可读 | 全部代码 |
| 禁止 | 修改生产代码来“让测试变绿” |
| 交付 | 失败可复现、断言可解释；报告只给 summary 行 |

### OP-5 契约 / 文档 Owner

| 项 | 内容 |
|:---|:---|
| 职责 | 请求/响应契约、错误码、验收标准、设计文档、变更记录 |
| 可写 | `docs/ORDER_LEVEL_PLANNING.md`、`docs/ORDER_PLANNING_API.md`、`backend/api/schemas/order_*.py`（若新增） |
| 可读 | 全部代码 |
| 禁止 | 修改算法/API 实现 |
| 交付 | 契约变更必须先于实现，且与实现同 PR |

### OP-6 多站 / 稳定性审阅（只读）

| 项 | 内容 |
|:---|:---|
| 职责 | 审阅多站区段、装载顺序、支撑/倾覆语义；对跨柜多站方案签字 |
| 可写 | 无（只读）；如需修改，由 OP-1 提案、OP-6 审阅、OP-0 批准 |
| 重点 | `loading/multistop.py`、`loading/sequence_planner.py`、`stability/**`、`validation/independent_validator.py` |
| 交付 | 审阅意见（必须包含“是否引入饥饿/后处理删箱/区段越界”三项结论） |

---

## 3. RACI 矩阵

> R=负责执行，A=最终签字，C=需咨询，I=知会。

| 交付物 | OP-0 | OP-1 | OP-2 | OP-3 | OP-4 | OP-5 | OP-6 |
|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| 编排模块 `planning/**` | A | R | C | I | C | I | C |
| 订单 API `api/orders.py` | A | C | R | I | C | C | I |
| `server.py` 路由挂载 | A | I | R | I | I | I | I |
| 前端面板 `orderPlanner.js` | A | I | C | R | C | I | I |
| 单元测试 | A | C | I | I | R | I | I |
| 契约/设计文档 | A | C | C | I | I | R | C |
| 多站语义 | A | R | I | I | C | I | C |
| 发布/回归 | A/R | C | C | C | C | I | C |

---

## 4. 跨角色变更协议

任何跨角色修改必须先在对话中提交：

```markdown
## 跨角色变更申请
- 申请角色：OP-x
- 目标文件：
- 变更原因：
- 影响范围（算法/API/前端/契约）：
- 测试计划（L1/L2/L3）：
- 回滚方案：
- 需要谁签字：OP-0 / OP-6（如涉及多站）
```

OP-0 批准后才能动文件；未批准的文件修改视为无效。

---

## 5. 测试门禁（按角色）

| 角色 | 最低门禁 |
|:---|:---|
| OP-1 | L1 + 新增单测；改算法逻辑时加 L2 |
| OP-2 | 路由单测 + 至少 1 个端到端请求 |
| OP-3 | 手工验证 + 不破坏现有单柜流程 |
| OP-4 | 新增测试全部通过；失败用例可复现 |
| OP-0 | 合并前 L1+L2；发布前 L3 + `regression_guard.py` |

---

## 6. 当前迭代（M1/M2/M3）分配

| 任务 | Owner | 说明 |
|:---|:---|:---|
| `planning/models.py` | OP-1 | 数据契约 |
| `planning/allocation.py` | OP-1 | 下界/数量拆分/多站统计 |
| `planning/order_planner.py` | OP-1 | 顺序填充/救援/合并 |
| `planning/planner_fill.py` | OP-1 | 柜型选择 + 多站单柜配额 |
| `tests/test_order_planner.py` | OP-4 | FakeSolver 单测 |
| `backend/api/orders.py` | OP-2 | 异步订单 API / 任务存储 / 3D job 注册 |
| `tests/test_order_planner_api.py` | OP-4 | 解析 / 异步 / 路由 |
| `tests/test_order_planner_integration.py` | OP-4 | 真实求解器多站多柜 |
| `frontend/src/orderPlannerStyles.js` | OP-3 | 弹窗样式 |
| `frontend/src/orderPlannerRender.js` | OP-3 | 双语文案/格式化/渲染 |
| `frontend/src/orderPlannerUI.js` | OP-3 | 弹窗交互/payload |
| `frontend/src/orderPlanner.js` | OP-3 | 工具栏入口/API/轮询/3D |
| `index.html` | OP-3 | 脚本挂载 + OrderPlanningBridge |
| `tests/test_order_frontend_contract.py` | OP-4 | 前端静态契约/语法 |
| `scripts/run_order_benchmark.py` | OP-4 | 14-SKU 订单级基准 |
| `scripts/run_real_manifest_benchmark.py` | OP-4 | 真实客户 xlsx 订单级基准 |
| 设计文档 | OP-5 | 本目录 `ORDER_LEVEL_PLANNING.md` |
| 集成与验收 | OP-0 | L1 + 单测 + 集成 + diff 审查 |
| 多站语义审阅 | OP-6 | 只读审阅“是否拆站/是否越界” |

> 当前会话由同一 Agent 承担 OP-0 + OP-1，属于单人自审；M2 接入真实 API 前，
> 必须由 OP-6 对多站透传语义做一次独立审阅（可由独立 subagent 执行）。

---

## 7. 变更记录

| 日期 | 变更 | 角色 |
|:---|:---|:---|
| 2026-11-21 | 初版：订单级多柜规划专项角色与权限 | OP-0 |
