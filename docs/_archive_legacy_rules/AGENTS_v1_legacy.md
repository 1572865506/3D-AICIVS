# AGENTS.MD — Agent 开发协作规范

> 本文档规范所有参与 3D-AICIVS 项目开发的 AI Agent 的行为边界、职责分工和交付标准。
> 任何 Agent 在开始工作前**必须阅读本文档**。

---

## ⛔ 强制执行声明（Agent 必读 — 最高优先级）

**任何 Agent 在本项目中执行第一个代码修改之前，必须在对话中输出以下确认声明：**

```
📋 AGENTS.MD 合规确认：
1. 我的角色是：[A/B/C/D/E]
2. 本次修改涉及的文件：[文件列表]
3. 这些文件在我的角色权限范围内：[是/否]
4. 本次使用的测试级别：[L1/L2/L3]
5. 我不会在对话中逐个 SKU 打印分析：[确认]
6. 我不会每次微小修改后运行全量 benchmark：[确认]
```

**未输出此声明就开始修改代码的 Agent，其所有修改视为无效。**

### Agent 行为红线（违反任意一条 → 立即停止工作）

```
🚫 连续两次"改代码 → 跑全量测试 → 逐 SKU 分析"循环 → 立即停止，改用批诊断脚本
🚫 单次对话中测试输出超过 50 行 → 立即停止，只摘录 summary 单行
🚫 修改不在自己角色权限内的文件 → 立即停止，说明理由并请求授权
🚫 未经 L1 冒烟验证就运行 L3 全量测试 → 立即停止，按测试阶梯执行
```

---

## 一、核心铁律（所有 Agent 必须遵守）

### 1.1 绝对禁止

```
❌ 禁止在后处理阶段（PASS5 或任何 post-placement 逻辑）中删除已放置的箱子
   → 正确做法：在放置前预检（pre-check gate），拒绝不安全的放置
   
❌ 禁止修改 _has_sufficient_support 的返回值语义
   → z < 1e-3（地面层）永远返回 True，不附加任何额外检查
   
❌ 禁止在一次 PR 中同时修改算法逻辑和稳定性检查
   → 必须分开提交，分别验证

❌ 禁止跳过基准测试就提交算法修改
   → 每次修改必须运行 tests/benchmark_suite.py 并对比前后数据

❌ 禁止通过“塞满弹性件”牺牲刚性SKU履行率来虚增利用率 (Priority Inversion)
   → 刚性SKU未装完时，弹性件放入量必须受控，严禁丢弃小件/刚性件装弹性件

❌ 禁止出现任何 SKU 饥饿/弃装 (SKU Starvation)
   → 任何指定要装的SKU（required > 0）放置数不得为 0

❌ 禁止在对话中逐个 SKU 交互式打印日志排查 (Token Waste)
   → 必须统一使用本地诊断工具进行批量提取与分析，严禁将大量上下文与 Token 浪费在单点逐个 SKU 查询上

❌ 禁止创建 > 500 行的新文件
   → 超过 500 行必须拆分为多个模块

❌ 禁止在 backend/ 中使用 from src. 导入
```

### 1.2 必须遵守

```
✅ 任何算法修改前，先记录当前基准数据（利用率、刚性履行率、放入数、violations）
✅ 任何算法修改后，运行基准并在 commit message 中包含对比数据
✅ 排查 SKU 漏装、履约率与倒挂问题时，必须优先运行本地批诊断脚本提取全貌
✅ 修改 unified_solver.py 前，必须说明修改的具体 PASS/方法和行号范围
✅ 优先保证所有刚性SKU 100% 装载，在满足物理/业务约束前提下提升空间利用率
✅ 新增模块必须有 docstring 说明用途、输入/输出、被谁调用
✅ 所有报告和注释使用中文
```

---

## 二、Agent 角色定义

### 🔧 角色 A: 算法工程师

**职责**: 优化装柜利用率和放入数量

**可触碰的文件**:
- `backend/solver_v2/solver/unified_solver.py` 的算法逻辑（PASS 1-4, 试算策略, headroom relay）
- `backend/solver_v2/solver/composite_strip.py` — 截面宽度引擎
- `backend/solver_v2/solver/gap_filler.py` — 间隙填充
- `backend/solver_v2/solver/compaction.py` — 缩紧优化
- `backend/solver_v2/solver/swap_optimizer.py` — 交换启发
- `backend/solver_v2/solver/elastic_recovery.py` — 弹性恢复
- `backend/solver_v2/solver/scorer.py` — 评分器

**禁止触碰**:
- `_has_sufficient_support`, `_check_cog_projection`, `_check_lateral_stability` — 稳定性工程师专属
- `validation/independent_validator.py` — 验证器不可修改
- `stability/` 目录 — 稳定性工程师专属

**交付标准**:
```
刚性SKU履行率不得低于当前基准 (严禁倒挂，优先 100%)
饥饿SKU数必须保持 0 (严禁弃装指定货物)
利用率不得低于当前基准 -2%
violations 必须保持 0 (含承重/层数/朝向/顶叠/落地)
碰撞必须保持 0
放入数不得低于当前基准 -5 箱
```

---

### 🛡️ 角色 B: 稳定性工程师

**职责**: 倾覆安全、支撑检查、物理约束

**可触碰的文件**:
- `backend/solver_v2/stability/` — 全部
- `unified_solver.py` 的稳定性方法: `_has_sufficient_support`, `_check_cog_projection`, `_check_lateral_stability`, `_is_placement_tipping_safe`
- `unified_solver.py` 的 PASS 5 区域（L1358-1373）
- `validation/independent_validator.py` 的稳定性检查部分

**核心约束**:
```
⚠️ 修改稳定性参数（阈值、margin_ratio 等）必须说明物理依据
⚠️ 任何拒绝逻辑必须在放置前（pre-check），不在放置后（post-removal）
⚠️ 修改后利用率下降不得超过 3%
⚠️ 如果利用率下降超过 1%，必须提供替代朝向方案
```

**禁止**:
- 删除已放置的箱子（`placements.pop()`, `placements.remove()` 等）
- 修改 PASS 1-4 的算法逻辑
- 修改试算策略列表

---

### 🧪 角色 C: 测试工程师

**职责**: 测试覆盖、基准维护、回归守护

**可触碰的文件**:
- `tests/` — 全部
- `config/` — 测试配置

**交付标准**:
```
新增测试必须使用 pytest 框架
新增测试必须可在 60s 内完成
基准测试修改后必须更新 benchmark_results.json
```

---

### 🎨 角色 D: 前端工程师

**职责**: 3D 可视化、用户交互、API 集成

**可触碰的文件**:
- `frontend/src/` — 全部
- `index.html`
- `backend/server.py` — 仅 API 路由层

**禁止**:
- 修改 `solver_v2/` 下的任何算法文件
- 修改 `validation/` 下的任何文件

---

### 📐 角色 E: 架构审计

**职责**: 代码结构、模块拆分、文档同步

**可触碰的文件**:
- `docs/` — 全部
- `README.md`
- 模块 `__init__.py` 文件
- 文件拆分重构（需先提出方案获批准）

**核心任务**:
- 保持文档与实际代码一致
- 识别并标记孤岛代码
- 审查跨 Agent 的修改冲突

---

## 三、文件所有权矩阵

| 文件/目录 | 角色A(算法) | 角色B(稳定) | 角色C(测试) | 角色D(前端) | 角色E(架构) |
|:---|:---:|:---:|:---:|:---:|:---:|
| solver/unified_solver.py (PASS 1-4) | ✅ | ❌ | ❌ | ❌ | ❌ |
| solver/unified_solver.py (稳定性方法) | ❌ | ✅ | ❌ | ❌ | ❌ |
| solver/unified_solver.py (PASS 5) | ❌ | ✅ | ❌ | ❌ | ❌ |
| solver/composite_strip.py | ✅ | ❌ | ❌ | ❌ | ❌ |
| stability/ | ❌ | ✅ | ❌ | ❌ | ❌ |
| validation/ | ❌ | ✅ | ❌ | ❌ | ❌ |
| tests/ | 🔵 | 🔵 | ✅ | 🔵 | ❌ |
| frontend/src/ | ❌ | ❌ | ❌ | ✅ | ❌ |
| docs/ | ❌ | ❌ | ❌ | ❌ | ✅ |
| server.py | ❌ | ❌ | ❌ | ✅ | ❌ |

> 🔵 = 可读、可添加测试，不可修改已有代码

---

## 四、分支与交接策略

### 4.1 分支命名

```
feat/algo-<描述>      — 算法工程师
feat/stab-<描述>      — 稳定性工程师
feat/test-<描述>      — 测试工程师
feat/ui-<描述>        — 前端工程师
refactor/arch-<描述>  — 架构审计
fix/<模块>-<描述>      — 紧急修复
```

### 4.2 Commit Message 格式

```
<type>(<scope>): <简述>

Benchmark: 14-SKU <利用率>% (刚性履行: <刚性率>%, 放入 <箱数>箱) / violations: <数量> / health: <健康状态>
Changed: <修改的方法/PASS 列表>
```

示例:
```
feat(solver): add section-width knapsack engine

Benchmark: 14-SKU 88.02% (刚性履行: 98.5%, 放入 2092箱) / violations: 0 / health: HEALTHY
Changed: _solve_single_trial PASS1, composite_strip.py
```

### 4.3 交接协议

当一个 Agent 完成工作并交接给下一个 Agent 时，必须提供：

```markdown
## 交接清单
- [ ] 修改文件列表及行号范围
- [ ] 基准对比数据（前 vs 后，含利用率、刚性履行率、弹性完成率）
- [ ] 饥饿SKU排查结果（必须为 0）
- [ ] 约束合规审计（承重/层数/朝向/顶叠/落地/门区）
- [ ] 已知的遗留问题/风险
- [ ] 未完成的待办事项
- [ ] 对后续 Agent 的建议/约束
```

---

## 五、测试门禁与 Token 节约铁律

### 5.1 三级测试阶梯（严格按级执行，禁止跳级）

| 级别 | 何时触发 | 命令 | 耗时 | 说明 |
|:---:|:---|:---|:---:|:---|
| **L1** | 每次代码修改后 | 见下方 | <30s | 冒烟验证：只确认不崩溃 |
| **L2** | L1 通过 + 修改了算法逻辑 | 见下方 | 30-60s | 核心基线：单用例验证关键指标 |
| **L3** | 准备提交或交接时 | 见下方 | 5-10min | 全量回归：15 用例完整审计 |
| **L4** | 重大重构/发布前/批量归因 | 见下方 | 10-30min | 平台级大规模工况与随机对抗压测 (100~300+用例) |

**L1 冒烟测试**（每次修改后必跑）：
```bash
python -c "from backend.solver_v2 import solve; print('import OK')"
```

**L2 核心基线**（算法修改后跑）：
```bash
python scripts/batch_sku_diagnostic.py --case "14-SKU"
```

**L3 全量回归**（仅提交/交接时跑一次）：
```bash
python tests/benchmark_suite.py --run
python tests/regression_guard.py
```

**L4 平台级测试与故障归因**（扩展至 100~300+ 生产级与随机工况）：
```bash
# Tier 1: 核心 100 用例自动化闭环（自动运行、归因并输出精简报告）
python scripts/test_harness/runner.py --tier 1

# 指定特定约束或柜型批量诊断
python scripts/test_harness/runner.py --tags door,bearing
python scripts/test_harness/runner.py --container 20GP,45HQ

# 增量模式（只跑发生变动的用例）
python scripts/test_harness/runner.py --incremental
```

> ⚠️ **禁止跳级**：不准跳过 L1 直接跑 L3/L4。不准每次微小修改后跑 L3/L4。

### 5.2 Token 节约绝对禁止事项

```
❌ 禁止每次微小修改后运行全量 benchmark_suite.py（15 用例 × 17-72 秒）
   → 正确做法：L1 冒烟通过后仅跑 L2 单用例

❌ 禁止在对话中逐个 SKU、逐个立方块打印分析
   → 正确做法：运行 batch_sku_diagnostic.py 一次性输出全貌

❌ 禁止将 benchmark 完整输出（数千行 JSON）粘贴到对话中
   → 正确做法：只摘录 summary 段的关键指标（见 5.3 格式）

❌ 禁止循环"改一行 → 跑全量 → 逐SKU分析 → 再改一行"
   → 正确做法：积攒一批相关修改 → L1 → L2 → 确认方向正确 → 继续积攒

❌ 禁止在对话中输出超过 50 行的测试/诊断原始输出
   → 正确做法：摘录关键行，其余说"详见终端输出"
```

### 5.3 诊断输出格式规范（Agent 在对话中报告结果时必须使用此格式）

Agent 在对话中报告测试结果时，**只允许**输出以下单行格式：

```
L1 结果: import OK ✅
L2 结果: 14-SKU | 利用率 85.0% | 刚性 100% | 弹性 12.3% | 违规 0 | 碰撞 0 | HEALTHY ✅
L3 结果: 15用例 | 14 PASS / 1 WARN | 全局碰撞 0 | 倒挂 0 | 饥饿 0 ✅
```

如需报告异常，额外附加**最多 5 行**异常摘要：
```
⚠️ 异常: TALL-SLENDER-TIPPING | 刚性 41.67% | 饥饿 2 SKU | PRIORITY_INVERSION
⚠️ 异常: 45HQ-EXTENDED | 违规 7 | VIOLATED
```

**严禁输出原始 JSON、完整 SKU 列表、逐箱坐标等大段内容。**

### 5.4 SKU 漏装与倒挂批量诊断规范

严禁在 Agent 对话中逐个 SKU 打印日志排查。分析漏装与优先级倒挂问题时，必须直接运行统一诊断脚本：

```bash
# 全量用例诊断
python scripts/batch_sku_diagnostic.py

# 单个或指定用例诊断（支持模糊匹配）
python scripts/batch_sku_diagnostic.py --case "14-SKU"
```

该工具将自动汇总并清晰输出：
- 空间利用率、刚性履行率、弹性完成率
- 0 碰撞与 0 约束违规审计状态
- 优先级倒挂判定（刚性未满 99% 时是否有弹性件抢占）
- 所有未满载 SKU 列表、缺额件数与所属类型（刚性/弹性）
- 严重饥饿/弃装 SKU 清单

### 5.5 回归守护

```bash
python tests/regression_guard.py
```

满足以下任一条件立即**阻止提交/拒绝合并**：
- 刚性SKU履行率出现倒挂（刚性未满先塞弹性件）
- 出现饥饿/弃装SKU（`starved_skus > 0`）
- 利用率低于基准 2%（相对棘轮；截止时间敏感用例按 `PER_CASE_UTIL_TOLERANCE` 放宽）
- violations > 0 或 碰撞 > 0
- 利用率低于 `REGRESSION_THRESHOLDS` 绝对红线（兜底防线，仅评审后可移动）

**锚点维护纪律（基线裁决·架构修正案 A）**：`tests/baseline_report.json` 是棘轮锚点，
表示"已接受状态"——基准变化被接受的提交**必须在同一 commit 内显式更新锚点**
（禁止自动覆盖，自动同步会让棘轮退化为"这次和上次比"）；
`REGRESSION_THRESHOLDS` 绝对红线仅允许在评审后移动。

### 5.6 交付门禁（Delivery Gate）

求解结果**不得直接交付**，必须先通过独立质检门禁：

```bash
# API 结果中的 metrics.delivery_gate 即为门禁报告；verdict ∈ PASS / WARN / REJECT
```

- 实现：`backend/solver_v2/validation/delivery_gate.py`，策略：`config/delivery_gate.json`；
- 独立于求解器（只读 placements + 独立验证器 + 几何体检），不采信求解器自述；
- **BLOCK 类**（不通过必须拦截）：硬约束违规、碰撞、载重超限、刚性 SKU 饥饿、
  体积可装下时履约率不足 99%、重心严重偏载（纵向>20% 或 横向>10%）、不可解释空腔；
- **WARN 类**（提示）：隐蔽空洞、顶面硬台阶、半悬空箱、孤立箱、重心偏载提示、
  顺序可行性（已改为真实拓扑校验）、墙体连续性(DG-015)、层平面度(DG-016)、
  同SKU聚集度(DG-017)、重心高度(DG-018)、碎片化指数(DG-019)；
- 阈值属交付政策，业务可调；调整须记录理由，不得用于掩盖算法缺陷。

### 5.7 唯一生产路径（Single Production Path）

**生产链路只有一个求解器：`backend/solver_v2/solver/unified_solver.py::UnifiedSolver`**
（`backend/server.py` → `UnifiedSolver` → 统一前置门禁 `_check_candidate_validity_with_reason`）。

以下实现**不属于生产路径**，其约束覆盖与生产不一致，禁止在 server/API 请求路径调用：

| 模块 | 类 | 状态 |
|:---|:---|:---|
| `solver/baseline_solver.py` | BaselineGreedySolver | 遗留（测试用），无倾覆门禁 |
| `solver/cpsat_hybrid_solver.py` | CPSATHybridSolver | 实验（未接入 API） |
| `solver/lns_optimizer.py` | LNSOptimizer | 实验（生产 LNS 已内置于 UnifiedSolver） |
| `solver/constructive_placer.py` / `gap_filler.py` | ConstructivePlacer / GapFiller | 孤岛 |
| `solver/elastic_recovery.py` / `swap_optimizer.py` | — | 孤岛 |
| `solver/compaction.py` | CompactionPass | 孤岛（生产压缩内联在 UnifiedSolver `_compact_placements`） |
| `search/`（9 模块） | HierarchicalSearchSolver 等 | **已归档** → `_archive/search/` |
| `placement_engine/guided_beam_search.py` | GuidedBeamSearch | **已归档** → `_archive/placement_engine/` |
| `physics_kernel/`（7 模块） | UnifiedConstraintGate 等 | **已归档** → `_archive/physics_kernel/` |
| `cpsat_hybrid_solver.py` / `cpsat_engine.py` | CPSATHybridSolver | **已归档** |

> 归档说明见 `backend/solver_v2/_archive/README.md`；`solver_v2.solve()` 现仅保留
> UnifiedSolver 单一入口（`engine=` 实验参数已移除）。归档模块的测试移至
> `tests/_archive/`，由 `tests/conftest.py` 排除收集。

> 新增求解能力**必须**在 UnifiedSolver + 统一门禁内实现；如需替换生产引擎，
> 先提交架构评审，不得并行维护第二套约束语义。

新增守卫测试 `tests/test_production_path_guard.py` 钉住：server 只构造 UnifiedSolver、
不再导入其他求解器、统一门禁被 11 个放置站点共用。

---

## 六、当前活跃代码地图（Agent 必读）

```
backend/solver_v2/
├── __init__.py               ← solve() 入口
├── solver/
│   ├── unified_solver.py     ← ⚠️ 核心引擎 (1777行)
│   ├── composite_strip.py    ← 截面宽度引擎 (49KB)
│   ├── compaction.py         ← 缩紧后处理
│   ├── swap_optimizer.py     ← 交换启发
│   ├── gap_filler.py         ← 间隙填充
│   ├── elastic_recovery.py   ← 弹性恢复
│   ├── scorer.py             ← 评分器
│   └── baseline_solver.py    ← SolverSolution 数据类
├── stability/
│   └── tipping_moment.py     ← PASS5 倾覆审计
├── geometry/
│   ├── aabb.py               ← 包围盒
│   └── spatial_index.py      ← 空间哈希索引
├── validation/
│   └── independent_validator.py ← 10维验证器 (57KB)
└── domain/
    └── models.py             ← 所有数据模型 (21KB)
```

> 以上是**活跃调用路径**涉及的文件。
> 
> ### ⚠️ 方案 C 架构隔离铁律（冻结目录清单）
> 以下目录属于历史实验模块与独立测试用例，**当前主算柜链路未被调用，处于严格冻结状态**：
> - `backend/solver_v2/search/` (包括 `engine.py`, `beam.py` 等)
> - `backend/solver_v2/topfill/` (包括 `planner.py`, `terminal_repair.py` 等)
> - `backend/solver_v2/world/` (包括 `state.py` 等)
> - `backend/solver_v2/loading/` (包括 `planner.py` 等)
> - `backend/solver_v2/door/` (包括 `closure_planner.py` 等)
> - `backend/solver_v2/structure/` (包括 `wall_model.py`, `cavity_classifier.py` 等)
> 
> **所有 Agent 必须遵守**:
> 1. ❌ 严禁在上述冻结模块中编写新代码或新增依赖。
> 2. ❌ 严禁在 `unified_solver.py` 中引用这些冻结模块（避免引入死锁与计算爆炸）。
> 3. ✅ 所有业务逻辑、装载算法优化与倾覆防范，必须严格在【活跃调用路径】所列模块中闭环解决。
> 4. 待核心算法达标稳定后，由架构审计 Agent 统一将冻结代码迁移到 `_archive/` 目录。

---

## 七、订单级多柜规划专项规范（2026-11 增补）

订单级多柜规划（Order Planning）是本项目从“单柜工具”升级为“运输成本优化器”的核心特性。
它**不改动** `UnifiedSolver` PASS1–5，而是在新增的 `backend/solver_v2/planning/` 编排层中，
把求解器当作单柜 oracle，完成柜型选择、货物分配、刚性救援与合并优化。

### 7.1 专项角色与文件所有权

订单规划特性的角色划分、RACI、跨角色变更协议与测试门禁，统一见：
**`docs/ORDER_PLANNING_AGENT_ROLES.md`**。

该文档定义 OP-0（集成/发布）、OP-1（编排算法）、OP-2（API/服务）、
OP-3（前端）、OP-4（测试/质量）、OP-5（契约/文档）、OP-6（多站/稳定性审阅）
的职责边界。它与本文冲突时，以本文的安全红线为准。

### 7.2 关键约束（订单规划）

```
✅ 只可新增/修改 backend/solver_v2/planning/ 下的编排逻辑；
✅ 多站语义必须原样复用 loading/multistop.py（一柜多站，不按站分柜）；
✅ 未装刚性件必须显式返回 unplaced + suggestions，禁止静默丢弃；
✅ 订单规划属于增量特性，单柜 /api/v1/loading/jobs 行为必须零变化；
❌ 禁止为了柜数/成本修改独立验证器、稳定性阈值或 PASS1–5；
❌ 禁止在编排层复制物理规则（支撑/承重/倾覆）——只调用统一门禁。
```

### 7.3 当前落地模块（M1/M2/M3）

```
backend/solver_v2/planning/
├── __init__.py
├── models.py          # ContainerOption / ContainerPlan / OrderPlan / OrderPlanRequest
├── allocation.py      # 下界、数量拆分、多站统计
├── constants.py       # 共享阈值
├── planner_fill.py    # 柜型选择 + 单柜求解（FillMixin）
├── planner_repair.py  # 刚性救援/合并/终检（RepairMixin）
├── planner_report.py  # 汇总/建议/择优（ReportMixin）
└── order_planner.py   # 编排入口（组合三个 Mixin）
backend/api/orders.py         # 订单异步 API / 任务存储 / 每柜 3D job 注册
frontend/src/orderPlannerStyles.js  # 弹窗样式
frontend/src/orderPlannerRender.js  # 双语文案/格式化/渲染
frontend/src/orderPlannerUI.js      # 弹窗交互 / payload
frontend/src/orderPlanner.js        # 工具栏入口 / API / 轮询 / 3D
scripts/run_order_benchmark.py       # 14-SKU 订单级基准（单柜 vs 多柜）
scripts/run_real_manifest_benchmark.py # 真实客户 xlsx 订单级基准
tests/test_order_frontend_contract.py # 前端静态契约/语法
tests/test_order_planner.py           # FakeSolver 单测
tests/test_order_planner_api.py       # 解析 / 异步任务 / HTTP 路由
tests/test_order_planner_integration.py # 真实求解器多站多柜集成
docs/ORDER_LEVEL_PLANNING.md  # 设计与 API 契约
```

> 注：本文第六节的代码地图仍保留历史行数（`unified_solver.py` 已增长至 4000+ 行），
> 行数以实际文件为准；订单规划模块不在冻结目录清单内。
