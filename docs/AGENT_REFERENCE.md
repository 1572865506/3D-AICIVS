# AGENT_REFERENCE.md — 3D-AICIVS Agent 协作详细参考手册

> 本文档承接自 `AGENTS.md` 的按需查阅部分（架构地图、分支与交接模板、交付门禁细则、归档清单、订单级多柜规划规范）。
> 核心红线与每轮必守规则见根目录 `AGENTS.md`。

---

## 一、角色详细交付标准

### 🔧 角色 A: 算法工程师
- **可触碰**：`unified_solver.py`（PASS 1-4、试算策略、headroom relay）、`composite_strip.py`、`gap_filler.py`、`compaction.py`、`swap_optimizer.py`、`elastic_recovery.py`、`scorer.py`。
- **禁止触碰**：稳定性方法（`_has_sufficient_support` / `_check_cog_projection` / `_check_lateral_stability`）、`validation/independent_validator.py`、`stability/`。
- **交付标准**：刚性履行率不低于基准（优先 100%，严禁倒挂）；饥饿 SKU = 0；利用率不低于基准 -2%；violations = 0；碰撞 = 0；放入数不低于基准 -5 箱。

### 🛡️ 角色 B: 稳定性工程师
- **可触碰**：`stability/` 全部、`unified_solver.py` 稳定性方法与 PASS 5 区域、`validation/independent_validator.py` 稳定性部分。
- **核心约束**：修改阈值/margin_ratio 须说明物理依据；拒绝逻辑仅可在放置前（pre-check）；利用率下降不得超过 3%（超 1% 需提供替代朝向方案）；禁止删除已放置箱子或改动 PASS 1-4 / 试算策略。

### 🧪 角色 C: 测试工程师
- **可触碰**：`tests/`、`config/`、`scripts/` 测试工具。
- **交付标准**：新增测试使用 `pytest` 且 ≤ 60s；修改基准后需同步更新 `tests/baseline_report.json` / `benchmark_results.json`。

### 🎨 角色 D: 前端工程师
- **可触碰**：`frontend/src/`、`index.html`、`backend/server.py`（仅 API 路由层）。
- **禁止**：修改 `solver_v2/` 或 `validation/` 下任何算法文件。

### 📐 角色 E: 架构审计
- **可触碰**：`docs/`、`README.md`、`AGENTS.md`、模块 `__init__.py`、经批准的文件拆分重构。

---

## 二、分支、Commit 与交接协议

### 2.1 分支命名
- `feat/algo-<描述>` / `feat/stab-<描述>` / `feat/test-<描述>` / `feat/ui-<描述>` / `refactor/arch-<描述>` / `fix/<模块>-<描述>`

### 2.2 Commit Message 格式
```text
<type>(<scope>): <简述>

Benchmark: 14-SKU <利用率>% (刚性履行: <刚性率>%, 放入 <箱数>箱) / violations: <数量> / health: <健康状态>
Changed: <修改的方法/PASS 列表>
```

### 2.3 交接清单
- 修改文件列表及行号范围
- 基准对比数据（前 vs 后：利用率、刚性履行率、弹性完成率）
- 饥饿 SKU 排查结果（必须为 0）
- 约束合规审计（承重/层数/朝向/顶叠/落地/门区）
- 已知遗留问题/风险、未完成待办、对后续 Agent 的建议

---

## 三、测试命令详解与回归/交付门禁

### 3.1 分级命令
```bash
# 本地一键零 Token 验收（推荐）
python3 scripts/local_verify.py --mode quick
python3 scripts/local_verify.py --mode frontend --budget 30
python3 scripts/local_verify.py --mode full

# L1 冒烟
python3 -c "from backend.solver_v2 import solve; print('import OK')"

# L2 核心基线与批诊断
python3 scripts/batch_sku_diagnostic.py --case "14-SKU"

# L3 全量回归（仅提交/交接）
python3 tests/benchmark_suite.py --run
python3 tests/regression_guard.py

# L4 平台级大规模压测（重大重构/发布前）
python3 scripts/test_harness/runner.py --tier 1
python3 scripts/test_harness/runner.py --tags door,bearing
python3 scripts/test_harness/runner.py --container 20GP,45HQ
python3 scripts/test_harness/runner.py --incremental
```

### 3.2 回归守护与锚点纪律
- `tests/regression_guard.py` 阻断条件：刚性倒挂、`starved_skus > 0`、利用率低于基准 2%（截止时间敏感用例按 `PER_CASE_UTIL_TOLERANCE` 放宽）、violations > 0 或碰撞 > 0、低于 `REGRESSION_THRESHOLDS` 绝对红线。
- `tests/baseline_report.json` 是棘轮锚点：基准变化被接受时须在同一 commit 显式更新，禁止自动覆盖；`REGRESSION_THRESHOLDS` 仅评审后可移动。

### 3.3 交付门禁（Delivery Gate）
- 实现：`backend/solver_v2/validation/delivery_gate.py`，策略：`config/delivery_gate.json`；独立于求解器，输出 `verdict ∈ PASS / WARN / REJECT`。
- **BLOCK**：硬约束违规、碰撞、载重超限、刚性 SKU 饥饿、体积可装下时履约率 < 99%、重心严重偏载（纵向 > 20% 或横向 > 10%）、不可解释空腔。
- **WARN**：隐蔽空洞、顶面硬台阶、半悬空箱、孤立箱、重心偏载提示、顺序可行性、墙体连续性(DG-015)、层平面度(DG-016)、同 SKU 聚集度(DG-017)、重心高度(DG-018)、碎片化指数(DG-019)。

---

## 四、唯一生产路径、归档模块与冻结目录

### 4.1 唯一生产路径
- `backend/server.py` → `UnifiedSolver` (`backend/solver_v2/solver/unified_solver.py`) → 统一前置门禁 `_check_candidate_validity_with_reason`。
- 守卫测试：`tests/test_production_path_guard.py`。

### 4.2 非生产/归档模块（禁止在 API 路径调用）
| 模块 | 类 | 状态 |
|:---|:---|:---|
| `solver/baseline_solver.py` | BaselineGreedySolver | 遗留（测试用），无倾覆门禁 |
| `solver/cpsat_hybrid_solver.py` / `cpsat_engine.py` | CPSATHybridSolver | 已归档 |
| `solver/lns_optimizer.py` | LNSOptimizer | 实验（生产 LNS 已内置于 UnifiedSolver） |
| `solver/constructive_placer.py` / `gap_filler.py` / `elastic_recovery.py` / `swap_optimizer.py` / `compaction.py` | — | 孤岛（生产压缩内联在 UnifiedSolver） |
| `search/`、`placement_engine/guided_beam_search.py`、`physics_kernel/` | — | 已归档 → `_archive/`（测试移至 `tests/_archive/`） |

### 4.3 冻结目录清单（严禁新增代码或从 `unified_solver.py` 引用）
- `backend/solver_v2/search/`、`topfill/`、`world/`、`loading/`、`door/`、`structure/`

### 4.4 活跃代码地图
- `backend/solver_v2/__init__.py` (`solve()` 入口)
- `backend/solver_v2/solver/`: `unified_solver.py` (核心引擎, 4000+行)、`composite_strip.py`、`scorer.py`、`baseline_solver.py` (`SolverSolution`)
- `backend/solver_v2/stability/tipping_moment.py`
- `backend/solver_v2/geometry/`: `aabb.py`、`spatial_index.py`
- `backend/solver_v2/validation/`: `independent_validator.py`、`delivery_gate.py`
- `backend/solver_v2/domain/models.py`

---

## 五、订单级多柜规划专项规范（Order Planning）

- 角色与 RACI 详见 `docs/ORDER_PLANNING_AGENT_ROLES.md`，设计与 API 契约详见 `docs/ORDER_LEVEL_PLANNING.md`（与 `AGENTS.md` 安全红线冲突时以安全红线为准）。
- **关键约束**：
  - 仅在 `backend/solver_v2/planning/` 下迭代编排层，不改动 `UnifiedSolver` PASS 1-5 或单柜 `/api/v1/loading/jobs` 行为；
  - 多站语义原样复用 `loading/multistop.py`（一柜多站，不按站分柜）；
  - 未装刚性件必须显式返回 `unplaced + suggestions`，禁止静默丢弃；
  - 禁止在编排层复制物理规则，也不得为降柜数修改验证器或稳定性阈值。
- **落地模块**：
  - 后端：`backend/solver_v2/planning/`（`models.py` / `allocation.py` / `constants.py` / `planner_fill.py` / `planner_repair.py` / `planner_report.py` / `order_planner.py`）、`backend/api/orders.py`
  - 前端：`frontend/src/orderPlanner*.js`
  - 测试与基准：`tests/test_order_*.py`、`scripts/run_order_benchmark.py`、`scripts/run_real_manifest_benchmark.py`
