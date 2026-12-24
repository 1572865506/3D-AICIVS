# 3D-AICIVS 合法空腔回收：生产化方案与分阶段任务单

## 0. 原型复盘：违规的真实来源

原型 A 的 21 条 FATAL 来自四处缺陷，与空腔本身是否可用无关。

1. **上下文标签与几何脱钩。** 原型把所有回收件一律标成 `PlacementContext.GAP_FILL`。按 `models.py::OrientationPolicy.context_region`，`GAP_FILL` 和 `DOOR_SEAL` 都映射到 `DOOR_ZONE`，与箱子的实际 x 位置无关。所以一块落在主体区顶面的板件，也被当成门区件判了 FLAT 违规。
2. **朝向分类自造。** 原型 `orientations_for` 用 `dz == box.z / dy == box.y` 判定 UPRIGHT/FLAT/SIDE，与 `get_legal_orientations` 的定义不一致。例如 (dx=z, dy=y, dz=x) 在原型里算 FLAT，在领域模型里属于 SIDE_ZY。朝向名也不同（`FLAT_NORMAL` 对 `FLAT_XZ`）。
3. **验证时篡改了输入。** 原型把 `allow_side=True` 写进 `validation_cargo` 后才交给验证器。侧放违规因此被掩盖，按原始策略验证，违规数只会多于 21 条。
4. **绕过统一门禁。** 原型自建了碰撞、支撑和前向支撑检查，没有承重、层数、`max_flat_stack_layers=1`、`flat_only_on_top`、TopFill 准入、倾覆和重心检查。它在一个空腔里叠了 nz 层平放板，直接违反单层平放限制。

几何事实：原型平放尺寸为 0.488×0.336×0.080。按 `FLAT_XZ = (x, z, y)` 反推，SKU-14 原始尺寸约为 x=0.488、y=0.080、z=0.336，直立高 0.336 m。这个推断由 Phase 0 核实。由此得出：

- 空腔高 < 0.336 m 时，任何合法直立都放不进去。
- 平放只在 TOP_FILL 区域合法，且最多 1 层、上方不得再压货。在高 0.6 m 的空腔里，平放只能用掉底部 0.08 m。
- 56 件中只有 21 件报违规，提示验证器可能按几何而非标签判定区域，也可能另外 35 件本来就是直立。这一点决定方案细节，列为 Phase 0 必答问题 Q1。

原型 B 证明块内空隙已经没有收益，本方案不再投入这条路线。

---

## 1. 候选方案对比

| 方案 | 做法 | 收益预期（14-SKU） | 风险 | 改动面 | 结论 |
|:---|:---|:---|:---|:---|:---|
| **(a) 求解器内合法空腔回收 PASS** | 在 UnifiedSolver 内、PASS4 之后、PASS5 之前新增回收步骤。用求解器自身空闲空间（EMS/极点）枚举空腔内候选，上下文由与主流程相同的几何规则推导，朝向只取 `get_legal_orientations`，每个候选过 `_check_candidate_validity_with_reason`，经现有原子提交落地。候选按刚性优先排序，不硬编码 SKU-14 | 预计 +0.15~0.45 m³，util +0.2~0.6 pp。上限取决于 ≥0.336 m 高的空腔体积和 TOP_FILL 单层平放面积，由 Phase 0 实测 | 低。功能开关默认关闭；开关关闭时输出逐位不变；只新增放置，不删除 | 新文件 `solver/cavity_recovery.py`；`unified_solver.py` 一处调用点；守卫测试的放置站点数从 11 改为 12 | **推荐，首先实施** |
| **(b) 空腔/余隙信息前移到主放置评分** | 在 `scorer.py` 增加余高质量项：门区和顶部若留下 0 < h < 0.336 m 的余高（剩余弹性件直立放不进）则惩罚，余高接近 0 或可容纳直立件则奖励。可复用 `TopFillPolicy.residual_height_target` | 不确定，0~0.8 pp，方差大。理论上能消除部分薄层空腔，而不是事后填补 | 中高。改变主流程决策，可能影响 15 个用例，刚性履行和其他用例利用率都可能回退 | `scorer.py` 评分项；PASS1-4 候选排序（按需） | **有条件实施**：Phase 0 显示主要体积落在门区 < 0.336 m 薄层时才做，单独 PR |
| **(c) 空腔分类 + 放宽策略 + 验证器白名单** | 对门区顶部薄层允许 SKU-14 平放，附物理证据，请验证器加白名单 | 至多 +0.735 m³（+0.96 pp） | 高。`independent_validator.py` 只读，白名单在技术上不可行；放宽 `door=VERTICAL` 等于改写客户约束；改输入后基准不可比 | 业务输入或验证器 | **不建议**。唯一合规路径是业务方在订单输入中把 SKU-14 门区策略显式改为 USER_DEFINED，这属于业务决策，不属于角色 A |
| (d) 搜索期 LNS 局部重排 | 在求解内部对门区末段做移除再插入，为薄板腾出直立高度 | 可能较大 | 高。容易被解读为"删除已放置箱"红线；计算时间不可控 | PASS1-4 + LNS | 不纳入本轮 |

---

## 2. 推荐方案与不可破坏不变量

**推荐：** 先做 Phase 0 只读诊断，确定合法回收上限；然后实施方案 (a)；方案 (b) 依据 Phase 0 数据决定是否做；方案 (c) 不做，只把业务选项交给产品方。

**不变量（任一被破坏即回滚）**

| 编号 | 不变量 | 判定方式 |
|:---|:---|:---|
| INV-1 | 刚性 SKU 履行率 ≥ 基线（Phase 0 记录） | batch_sku_diagnostic |
| INV-2 | 饥饿 SKU = 0 | 同上 |
| INV-3 | violations = 0（含 FORBIDDEN_ORIENTATION、承重、层数、顶叠、落地、门区） | 独立验证器，**使用原始 cargo** |
| INV-4 | 碰撞 = 0 | 同上 |
| INV-5 | delivery_gate verdict ≠ REJECT，blocked_by = []，且不新增 WARN 项 | delivery_gate 明细对比 |
| INV-6 | 回收步骤只追加放置；已提交放置的 id、坐标、朝向在步骤前后完全一致 | 前后 placement 指纹对比 |
| INV-7 | 所有放置经 `_check_candidate_validity_with_reason`，不存在第二套检查语义 | 守卫测试 |
| INV-8 | 每个回收件的 `context` 由主流程相同的几何规则推导，不允许调用方指定 | 单测 + Carbon 几何复核 |
| INV-9 | 刚性 SKU 仍有剩余且某空腔存在其合法候选时，该空腔不得放弹性件 | 反例测试 |
| INV-10 | 开关关闭时，输出与基线逐位一致（placement 哈希相同） | 哈希对比 |
| INV-11 | 不修改 `independent_validator.py`、`stability/`、三个稳定性方法、PASS5、`config/delivery_gate.json` | git diff 文件清单 |
| INV-12 | 不导入冻结目录（含 `structure/cavity_classifier.py`），不导入 `validation/` 下的检测逻辑作为求解依据 | import 静态检查 |

INV-12 说明：空腔检测如果复用交付门禁的 geometry_qa 代码，求解器就会针对验收工具做优化，门禁也就不再独立。求解器应基于自身 EMS/极点状态枚举空腔，门禁的空腔指标只作为外部验收量。

---

## 3. 分阶段任务单

> 行号锚点：`unified_solver.py` 已增长到 4000+ 行，AGENTS.md 中的历史行号失效。Neon 在 Phase 0 用 grep 定位方法和 PASS 边界，把实际行号回填到本任务单后才能进入 Phase 1，以满足"修改前说明 PASS/方法和行号范围"的要求。

### Phase 0：只读诊断与上限测算（不改生产代码）

- **目标：** 回答 Q1~Q7，并测出合法回收的理论上限，作为是否继续的依据。
- **必答问题：**
  - Q1：验证器判定朝向区域时，依据 `placement.context` 还是几何位置（x 是否落入 `Lx - door_zone_length_m`）？只读阅读验证器代码。
  - Q2：主流程在哪个方法里为放置赋 `PlacementContext`，规则是什么？门区上方的顶面放置被标成 TOP_FILL 还是 DOOR_SEAL/GAP_FILL？
  - Q3：`_check_candidate_validity_with_reason` 的实际签名、所需的求解器内部状态，以及它是否检查 `max_flat_stack_layers`、`flat_only_on_top`、TopFill 准入。
  - Q4：现有 11 个放置站点的位置；原子提交方法名；PASS4 结束点、`_compact_placements` 和 PASS5 起点的行号。
  - Q5：geometry_qa 空腔检测所在模块，确认是否在冻结目录或 `validation/` 内。
  - Q6：基线数据：util、刚性履行率、弹性完成率、placed、violations、碰撞、DG 明细（含 WARN 列表）、运行时长、placement 哈希。
  - Q7：核实 SKU-14 原始尺寸、`is_elastic`、`orientation_policy.rules` 的实际内容。
- **产出：**
  - 新脚本 `scripts/diag_cavity_legal_capacity.py`（≤300 行，只读）。流程：跑一次求解；对 20 个 open 空腔按"几何区域 × 高度分档（<0.08 / 0.08–0.336 / ≥0.336）"汇总；对每个空腔用原始策略的 `get_legal_orientations` 生成候选，逐个对门禁做 dry-run（不提交），统计可通过数量和体积。输出为汇总表，不逐 SKU、不逐箱打印。
  - `docs/` 下的诊断报告由角色 E 归档；Neon 只提交数据摘要。
- **验收：** Q1~Q7 全部有书面答案；输出"合法上限体积 V_legal"和按区域、高度的分布。
- **Go/No-Go：**
  - V_legal ≥ 0.12 m³（约 +0.15 pp）：进入 Phase 1。
  - V_legal < 0.12 m³，且门区薄层（< 0.336 m）体积占比 ≥ 60%：跳过 Phase 1，评估 Phase 3（方案 b）。
  - 两者都不满足：关闭本路线（见第 6 节）。
- **测试级别：** L1。
- **回滚条件：** 无生产改动，不涉及。

### Phase 1：求解器内合法回收 PASS（开关默认关闭）

- **目标：** 实现方案 (a)，开关关闭时行为零变化。
- **涉及文件：**
  - 新增 `backend/solver_v2/solver/cavity_recovery.py`（≤500 行，角色 A）。
  - `backend/solver_v2/solver/unified_solver.py`：在 Phase 0 确定的"最后一次改动既有放置几何的步骤之后、PASS5 之前"插入一处调用（角色 A，PASS1-4 区域尾部）。PASS5 本体不动。
  - 求解器 options 增加 `cavity_recovery_enabled`（默认 False）和 `cavity_recovery_budget_ms`。
- **数据结构（新模块内部）：**
  - `CavityRegion`：aabb、几何区域（由主流程规则推导）、可用高度、来源（EMS/极点）。
  - `RecoveryCandidate`：sku_id、Orientation3D（取自 `get_legal_orientations`）、Point3D、推导出的 context、排序键。
  - `RecoveryReport`：遥测字段，见第 4 节。
- **实施要点：**
  1. 空腔枚举基于求解器自身的空闲空间状态，不导入门禁或冻结模块。
  2. context 调用 Q2 确认的主流程推导函数。若主流程没有独立的推导函数，Neon 停止并提交评审，不在新模块里另写一套规则。
  3. 候选 SKU 集合是所有仍有剩余的 SKU：刚性在前，弹性在后；同类内按体积从大到小；排序键在相同输入下完全确定。
  4. 每个候选只经统一门禁判定；拒绝原因按 reason 计数。
  5. 提交走现有原子提交路径，保证空间索引、EMS、重心、剩余数量同步更新。
  6. 超出预算时停止并标记 truncated，已提交部分保持合法。
- **验收（开关关闭）：** placement 哈希与 Phase 0 基线一致；L1 通过。
- **验收（开关开启，仅 14-SKU）：** 不变量 INV-1~INV-9 全部满足；util ≥ 基线 + 0.15 pp；placed ≥ 1636；FORBIDDEN_ORIENTATION = 0；回收步骤耗时 ≤ min(3 s, 总预算的 5%)。
- **测试级别：** L1 → L2。
- **回滚条件：** 开关开启后任一不变量失败，且连续两轮修正仍不过（遵守红线，不进入第三轮循环），则保持开关关闭并提交诊断。

### Phase 2：守卫测试与开关默认开启

- **目标：** 把回收 PASS 纳入守卫，跑全量回归，接受新基线。
- **涉及文件：**
  - `tests/test_production_path_guard.py`：放置站点计数 11 → 12。属角色 C，**需评审**。
  - 新增 `tests/test_cavity_recovery.py`（角色 C 或经授权由 Neon 新增）：覆盖 INV-6/8/9/10 和第 5 节反例。
  - `tests/baseline_report.json`：锚点更新必须与开关默认开启在**同一 commit** 内，**需评审**。
- **验收：** L3 15 用例 regression_guard 全部通过；每个用例 util 不低于基线；全局碰撞 0、倒挂 0、饥饿 0；commit message 符合 4.2 格式并附前后对比。
- **测试级别：** L1 → L2 → L3。
- **回滚条件：** 任一用例被 regression_guard 阻止，则把开关默认值改回 False，锚点不更新。

### Phase 3（条件触发）：空腔感知评分（方案 b）

- **触发条件：** Phase 0 判定门区薄层占主导，或 Phase 2 上线后剩余 open 空腔中 < 0.336 m 的门区薄层仍 ≥ 4 m³。
- **涉及文件：** `backend/solver_v2/solver/scorer.py` 新增余高质量项，权重通过配置可调，默认 0（等价关闭）。只有数据证明必要时才改 PASS1-4 候选排序，且需另立 PR。
- **实施要点：** 惩罚项只依赖"剩余未装 SKU 的最小合法直立高度"和"候选上方到柜顶或上层的余高"两个量，不写 SKU-14 专属逻辑；与 Phase 1 分开提交。
- **验收：** 14-SKU util 在 Phase 2 基础上 ≥ +0.2 pp；其他 14 个用例 util 下降 ≤ 0（权重非 0 时）；不变量全部满足。
- **测试级别：** L1 → L2 → L3。
- **回滚条件：** 任一用例刚性履行率下降，或 util 净收益 < 0.2 pp，则权重回到 0。

### Phase 4：收尾

- `scripts/prototype_cavity_fill.py` 文件头加"非生产、验证输入被篡改、结果不可作为验收依据"声明；不得被 `backend/` 导入，由守卫测试覆盖。
- 交接清单按 AGENTS.md 4.3 填写。
- **测试级别：** L1。

---

## 4. 给执行工程师（Neon）的实现契约

**合规前置：** 每次修改代码前，输出 AGENTS.md 要求的合规确认声明。本任务角色为 A；涉及 `tests/` 和锚点的修改需评审授权。

**主入口（新模块）**

- `run_cavity_recovery(solver_state, cargo_remaining, container, *, budget_ms, enabled) -> RecoveryReport`
  - 入参：
    - `solver_state`：UnifiedSolver 内部状态句柄（只通过求解器公开或内部方法访问，不复制状态）。
    - `cargo_remaining`：sku_id → 剩余数量，以及 SKU 定义（原始策略，不做 `replace` 修改）。
    - `container`：ContainerSpec。
    - `budget_ms`、`enabled`。
  - 出参：`RecoveryReport`。放置结果通过求解器原子提交写入，函数不返回 Placement 列表给调用方二次处理。
  - `enabled=False` 时立即返回空报告，不读写任何状态。

**内部函数（签名供参考，以 Phase 0 实际情况为准）**

- `enumerate_cavities(solver_state, container) -> list[CavityRegion]`：只读。
- `derive_context(solver_state, position, orientation) -> PlacementContext`：薄封装，内部直接调用主流程现有的推导规则，不得自带分支逻辑。
- `generate_candidates(cavity, sku, context) -> Iterator[RecoveryCandidate]`：朝向只来自 `sku.orientation_policy.get_legal_orientations(sku.box, context)`。生成后需复核：推导 context 时使用的位置与最终提交位置一致，若候选位置改变了区域，必须重新推导 context。
- `order_candidates(...)`：刚性优先，排序完全确定，不使用随机数和集合遍历顺序。

**与统一门禁的复用方式**

- 每个候选调用 `_check_candidate_validity_with_reason`，参数与其他 11 个站点的用法一致（Phase 0 记录参考站点）。
- 不在新模块里预先实现任何支撑、承重、朝向、倾覆判定。为提速可做纯几何预筛，只限"尺寸大于空腔"这一种，预筛不得放行门禁会拒绝的候选。
- 门禁返回的 reason 原样计入遥测。

**与 PlacementContext / OrientationPolicy 的对接**

- 不新增 PlacementContext 枚举值，不改 `models.py`。如确需改动，停止并提交架构评审（`domain/` 不在角色 A 权限内）。
- 不修改任何 SKU 的 `orientation_policy`，不使用 `dataclasses.replace` 改策略。

**幂等性与确定性**

- 同一输入、同一预算，运行两次结果相同。
- 回收完成后再调用一次，新增 0 件。
- 不依赖墙钟时间做排序；墙钟只用于预算截断，截断后在遥测中标记。

**超时预算**

- 默认 `budget_ms = min(3000, 0.05 × 总时间预算)`。
- 每处理完一个空腔检查一次预算；超时立即停止，`truncated=True`。

**遥测字段（写入 `telemetry.cavity_recovery`）**

- `enabled`, `budget_ms`, `elapsed_ms`, `truncated`
- `cavities_scanned`, `cavities_eligible`
- `candidates_generated`, `gate_pass`, `gate_reject_by_reason`（reason → 计数）
- `committed_count`, `committed_volume_m3`
- `committed_by_sku`（汇总表，仅进遥测不打印）, `committed_by_context`
- `rigid_remaining_before`, `rigid_remaining_after`
- `placement_fingerprint_before`（用于验证 INV-6）

**报告格式：** 对话中只用 AGENTS.md 5.3 的单行格式，异常摘要不超过 5 行。

---

## 5. 给独立验收官（Carbon）的验收清单

### 5.1 复现命令（按阶梯执行）

```bash
# L1
python -c "from backend.solver_v2 import solve; print('import OK')"
# L2：开关关闭 / 开启各跑一次
python scripts/batch_sku_diagnostic.py --case "14-SKU"
# L3：仅在 Phase 2 交付时
python tests/benchmark_suite.py --run
python tests/regression_guard.py
# 专项验收
pytest tests/test_cavity_recovery.py -q
```

开关的切换方式由 Neon 在 Phase 1 交付中给出。Carbon 自写的验收断言脚本放在 `tests/` 下，不使用 Neon 提供的任何检查函数。

### 5.2 14-SKU 断言

| 项 | 断言 |
|:---|:---|
| 输入一致性 | 验收时用的 cargo 的 `compute_problem_hash` 与基准用例相同，SKU-14 策略未被修改 |
| util | ≥ 86.43% + 0.15 pp（目标 ≥ 86.58%） |
| placed | ≥ 1636 |
| 刚性履行率 | ≥ Phase 0 基线值 |
| 饥饿 SKU | 0 |
| violations | 0；按类型单独确认 FORBIDDEN_ORIENTATION = 0 |
| 碰撞 | 0 |
| delivery_gate | verdict ∈ {PASS, WARN}，`blocked_by == []`；WARN 项集合 ⊆ 基线 WARN 集合（逐项列 diff） |
| 重心 | 纵向偏载 ≤ 20%、横向 ≤ 10%，且与基线相比的变化量写入报告 |
| 空腔 | open 空腔总体积下降；不新增"不可解释空腔" |
| 只追加 | 基线放置子集的 id、坐标、朝向与回收后逐项一致 |
| 几何复核 | Carbon 独立按坐标计算每个回收件的区域，与 `context` 标签对比，不一致数 = 0 |
| 开关关闭 | placement 哈希与基线一致 |
| 幂等 | 回收后再跑一次，新增 0 件 |
| 性能 | 总耗时增加 ≤ 3 s 或 ≤ 5% |

### 5.3 必须构造的反例

1. **原型 A 回放：** 原样运行 `scripts/prototype_cavity_fill.py`，但用原始 cargo 验证，门禁必须 REJECT。用来确认门禁对门区朝向违规敏感；违规数预期 ≥ 21。
2. **标签洗白：** 把一块位于门区 x 范围内的平放 SKU-14 标成 TOP_FILL 注入结果。若验证器没有拦截，记录为验证器盲区并通报角色 B（不改验证器）；同时确认求解器侧 INV-8 测试能拦住这种情况。
3. **util 升但朝向违规：** 构造一个 util 更高但含 1 条 FORBIDDEN_ORIENTATION 的结果，确认 regression_guard 和 delivery_gate 都阻止。
4. **弹性抢占导致刚性倒挂：** 构造小用例：一个刚性 SKU 剩余若干件，某空腔同时能放该刚性件和一个弹性件。断言回收 PASS 先放刚性件；人为把弹性件排在前面时，测试必须失败。
5. **平放层数：** 在 TOP_FILL 空腔里构造两层平放，必须被拒绝（`max_flat_stack_layers=1`）。
6. **平放上方压货：** 平放件上方再放任意箱，必须被拒绝（`flat_only_on_top`）。
7. **侧放：** SKU-14 任意 SIDE 朝向在任何区域都不得出现。
8. **极小预算：** `budget_ms=1`，结果合法，`truncated=True`，不崩溃。
9. **载重临界：** 把柜子 `max_payload_kg` 设为基线总重 + 1 件 SKU-14 重量，回收至多新增 1 件。
10. **门区重心：** 构造只剩门区空腔的用例，确认纵向重心不超 BLOCK 阈值，超限候选被门禁拒绝。

---

## 6. 风险与关闭条件

### 6.1 主要风险

| 风险 | 表现 | 缓解 |
|:---|:---|:---|
| 合法上限过低 | 大部分空腔是门区 < 0.336 m 薄层，直立放不进 | Phase 0 的 Go/No-Go；转方案 b 或关闭 |
| 区域语义不清 | 门区上方顶面属 TOP_FILL 还是 DOOR_ZONE，主流程与验证器口径可能不一致 | 由 Q1/Q2 确定；口径不一致时停止，提交 D1 决策 |
| 验证器盲区 | 验证器只看标签，标签错误能通过 | INV-8 + Carbon 几何复核 + 通报角色 B |
| 刚性倒挂 | 弹性薄板抢先占空腔 | 刚性优先排序 + 反例 4 |
| 跨用例回退 | 方案 b 改变主流程 | 方案 b 单独 PR，权重默认 0 |
| 越权改动 | 碰到 PASS5、稳定性方法、`models.py`、验证器 | INV-11 文件清单审查 |

### 6.2 失败判定与回退

- **Phase 1 失败：** 开关开启时任一不变量不满足，或 util 收益 < 0.15 pp。处理：开关保持关闭，代码可合入（零行为变化）或整体回退，锚点不动。
- **Phase 2 失败：** regression_guard 阻止任一用例。处理：开关默认值改回 False，同一 commit 内不更新锚点。
- **Phase 3 失败：** 任一用例刚性履行率下降，或净收益 < 0.2 pp。处理：权重回 0。
- **上线后发现：** 生产结果出现 DG REJECT 且与回收件相关（遥测 `committed_count > 0`）。处理：配置层关闭开关，无需发版。

### 6.3 路线关闭条件

满足任一条即关闭"空腔回收"路线，记录结论后不再投入：

- Phase 0 测得 V_legal < 0.12 m³，且方案 b 的触发条件也不满足。
- Phase 1 和 Phase 3 都无法在不变量全部满足的前提下拿到 ≥ 0.15 pp。
- 门区薄层的回收只能依靠放宽 SKU-14 门区朝向。此时把选项交给业务方：由业务方在订单输入中显式修改策略，算法侧不做任何放宽。

---

## 7. 权限归属

| 改动 | 归属 | 是否需评审 |
|:---|:---|:---|
| `scripts/diag_cavity_legal_capacity.py`（只读诊断） | 角色 A | 否 |
| `solver/cavity_recovery.py`（新模块） | 角色 A | 否（需 docstring） |
| `unified_solver.py` PASS4 后的一处调用 + options | 角色 A | 否，但需先申报行号范围 |
| `scorer.py` 余高质量项 | 角色 A | 否，单独 PR |
| `tests/test_production_path_guard.py` 站点数 | 角色 C | **是** |
| `tests/test_cavity_recovery.py` | 角色 C（Neon 可新增，不可改已有测试） | 是 |
| `tests/baseline_report.json` 锚点 | 提交者，与行为变更同一 commit | **是** |
| `domain/models.py`（如需新增上下文或字段） | 未列明 | **是，架构评审** |
| `independent_validator.py`、`stability/`、稳定性方法、PASS5 | 角色 B | 本方案不改 |
| SKU-14 门区策略放宽 | 业务方 | 不属于工程决策 |

## 8. 需要你确认的事项

- **D1：** 门区上方的顶面在业务上算 TOP_FILL（SKU-14 可单层平放）还是 DOOR_ZONE（只能直立）？如果 Phase 0 发现主流程与验证器口径不一致，需要你拍板。默认沿用主流程现有口径，不新增规则。
- **D2：** 是否把"SKU-14 门区允许平放"作为业务选项提交给产品方评估？本方案默认不提交。
- **D3：** 若 Phase 0 证明必须修改 `domain/models.py`，由谁评审（建议角色 E 牵头）。