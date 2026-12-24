# RSI 进化体系纠偏实施方案（2026-12-12）

> **依据**：RSI 进化方案审评（2 天运行数据）与 [RSI_EFFECTIVENESS_REPORT_20261212.md](RSI_EFFECTIVENESS_REPORT_20261212.md)。
> **核心判断**：现在的门禁分辨不出真进步和噪声，所以账本里的 85 次晋升，在客户视角货单上收益为 0（−0.34pp，t≈−0.43）。
> **本方案目标**：先把"尺子"修准（让门禁和指标能分辨真进步），再消除训练和生产口径不一致的问题，然后把算力挪到真正的瓶颈上。
> **执行对象**：开发 Agent。各工单之间的依赖关系见第 9 节。

---

## 0. 红线与需人工审批的事项

### 0.1 不变的红线（沿用 AGENTS.md）
- 不修改 `engine/constraints.py`、`validation/independent_validator.py`、`engine/bounds.py`、`bench/suites/frozen_v2_suite.json(.sha256)`；
- 不修改 `solver/unified_solver.py`；
- 新模块 ≤350 行，带中文 docstring；用 `from backend.solver_v2...` 绝对导入；测试用 `tmp_path` 隔离 `data/rsi/`；
- 生产推理不引入 PyTorch。

### 0.2 必须由用户（项目负责人）事先批准的变更
| 编号 | 变更 | 原因 |
|:---|:---|:---|
| A1 | 在 `constitution.py` 中**新增**登记 `frozen_v3_suite.json(.sha256)` 为不可变文件（v2 保留不动） | 扩充宪法层 |
| A2 | 修改 AGENTS.md：第一章铁律 3 的门禁描述、第二章 niche 门槛表 | 宪章是唯一事实源，现在和代码不一致 |
| A3 | 新门禁上线前冻结晋升（W0） | 防止冠军继续在噪声里漂移 |

没拿到批准前，A1/A2 相关代码只能写在分支里，不能合入。

---

## W0：立即冻结晋升（0.5 小时，最先执行）

**改动**：`backend/solver_v2/rsi/archive.py` 的 `promote_elite()`
- 读环境变量 `RSI_PROMOTION_FREEZE`（默认 `0`）；
- 值为 `1` 时不切换冠军、不生成快照，只调用 `ledger.record_generation(..., promoted=False, reject_reason="PROMOTION_FROZEN")`，把候选的完整指标写进账本，并返回 `None`；
- 所有调用方（`tuner_cmaes.py`、`gp_evolver.py`/`evolver.py`、`distiller.py`、`selfplay_loop.py`、`bundle_import.py`）必须能处理返回值为 `None`：不更新 `best_genome`/`base_stats`。

**练功房操作**：在 `systemd`/启动脚本里设 `RSI_PROMOTION_FREEZE=1` 并重启 daemon。

**验收**：单测：冻结状态下调用 `promote_elite`，`active_champion.json` 的字节内容不变，账本新增一条 `PROMOTION_FROZEN` 记录。

---

## W1：修数据卫生（0.5 天，与 W2 并行）

### W1.1 模型路径改为相对路径，加载失败时报错，不再静默
- `training/rsi_torch/export.py`：元数据新增字段 `npz_file`（只写文件名，例如 `pv_net_v3_20261211_123512.npz`）；`npz_path` 保留，仅供展示。
- `backend/solver_v2/rsi/nn_infer.py::load_pv_net_from_meta(meta, data_dir=None)`：按以下顺序解析权重路径：
  1. `data_dir/models/<npz_file>`
  2. `data_dir/models/<basename(npz_path)>`
  3. 原 `npz_path`

  三处都不存在就抛 `FileNotFoundError`。`load_policy_hook_from_dir` 和 `pruner_models.load_pruner_hook_from_dir` 透传 `data_dir`。
- `backend/solver_v2/rsi/facade.py`：基因组配了 `policy_id`/`value_pruner_id` 却加载失败时，`metadata` 写入 `policy_loaded=False` 和 `policy_error`，并用 `logging.warning` 输出；求解照常继续（不影响线上可用性）。
- 一次性迁移脚本 `scripts/rsi_fix_model_paths.py`：给 `data/rsi/models/*.json` 补上 `npz_file` 字段，写入是原子的。

**验收**：单测：元数据里是练功房绝对路径、`tmp_path/models/` 下只有同名 npz 时，能加载成功；npz 缺失时 `facade` 的 metadata 里 `policy_loaded=False`。

### W1.2 冠军档案按当前口径重算
- `backend/solver_v2/rsi/champion_rebaseline.py::rebaseline_all()`：每个场景测完后，调用 `archive.update_baseline_metrics(niche, dev_fitness)` 把新口径成绩写回 `active_champion.json` 的 `fitness`，同时写入 `legacy_baseline_util`（老单体在同一 dev 题集上的平均利用率，通过 `adapter.solve_with_engine(engine="legacy")` 计算）。
- W3 上线后，`rebaseline` 改用新套件（`dev_select` / `val_v3` / `frozen_v3`）。

**验收**：rebaseline 跑完后，各场景的 `fitness.case_count` 等于当前 dev 题量，`legacy_baseline_util` 不为 `null`。

---

## W2：北极星评测（1 天，后续所有工作的验收尺子）

### W2.1 新建 `scripts/rsi_north_star.py`（≤300 行）
- **题源**：`order_factory.generate_batch()`，用盲测种子区间 **98000~99999**（训练用 20000~79999；val_v3 和 frozen_v3 另占区间，见 W3）。
  - **固定集**：种子 98000~98179，共 180 题，按 8 类发货方画像分层，永久不变，用于跨日对比；
  - **轮换集**：每晚从 98180~99999 中按日期确定性抽 60 题，用来发现固定集过拟合。
- **对照组**（三方配对）：当前冠军（`archive` 按货单路由到对应场景的冠军）、Gen-0 种子（`build_seed_genomes()`）、老单体（`engine="legacy"`）。
- **评测口径**：两档都跑——
  1. 训练口径：`max_steps` 与 `RSI_EVAL_STEP_FLOOR` 和练功房一致；
  2. 生产口径：W4 标定出的步数 `RSI_PROD_EQUIV_STEPS`。
- **输出** `data/rsi/reports/north_star/<date>.json` 和 `.md`，内容包括：
  - 总体和各画像、各场景的 Δ利用率、Δgap、Δ刚性；
  - **配对 bootstrap 95% 置信区间**（2000 次重采样，种子固定）；
  - 胜/平/负计数（平局阈值 |Δ|<0.05pp）；
  - 硬违规数、无效数、零放置题。
- 统计函数写在 `backend/solver_v2/rsi/stats.py`（新建，≤150 行，纯 Python，**W3 门禁和这里共用**）：
  ```python
  def paired_deltas(cand: Sequence[float], base: Sequence[float]) -> List[float]: ...
  def bootstrap_ci(deltas: Sequence[float], *, n_boot: int = 2000, alpha: float = 0.05, seed: int = 20261212) -> Tuple[float, float, float]:
      """返回 (mean, lo, hi)，确定性。"""
  def sign_test_p(deltas: Sequence[float], *, tie_eps: float = 0.05) -> float:
      """单侧精确二项检验 p 值（H1：候选更好）。"""
  ```
- 接入 daemon：新增 `RSI_NORTH_STAR_EVERY_CYCLES`（默认 `0` 表示关闭）；另外推荐用 cron 每晚跑一次。
- admin 后台：在 `backend/api/rsi_admin_api.py` 新增 `GET /api/rsi/north_star/latest`，前端展示总体 Δ 和置信区间。

**验收**：
- 单测：`bootstrap_ci` 结果确定；全零 deltas 时 CI 为 `(0,0,0)`；`sign_test_p` 与手算二项分布一致；
- 在练功房跑一次，作为 **Day-0 基线**写进报告（预期冠军 vs 种子的 CI 跨 0，和效果报告一致）。

---

## W3：统计显著性门禁 + 新验证/盲测套件（2 天，核心工单，依赖 W2.1 的 stats.py 和审批 A1）

### W3.1 新套件
- 新建 `scripts/rsi_build_gate_suites.py`，从 `order_factory` 生成：
  - `bench/suites/val_v3_suite.json`：种子 **90000~93999**，每场景 ≥30 题（按分类器结果分桶，不够就继续往后取种子；**不得**按场景定向生成）；
  - `bench/suites/frozen_v3_suite.json` + `.sha256`：种子 **94000~97999**，每场景 ≥30 题、总计 ≥180 题，覆盖 8 类画像。
- 扩充 dev 题池：在 `data/rsi/virtual_orders/train.jsonl` 后**追加**新种子（不能重建，避免已有题序漂移），让每场景达到 **≥96 题**。
- `constitution.py`（审批 A1 后）：新增 `_FROZEN_V3_SUITE` 和 `_FROZEN_V3_SHA` 的校验，指纹加入 `fingerprints`；v2 的校验保持不变。
- `curriculum.py::SUITE_PATHS` 新增 `val_v3` 和 `frozen_v3`；`load_cases_for_niche` 读新套件时不走虚拟池、错题本和合成补题（只用套件原题）。

### W3.2 dev 题集拆分，抵消赢家诅咒
`gates.py` 改造如下：
```python
GATE_SUITE_LIMITS = (
    ("dev_select",  int(os.environ.get("RSI_DEV_SELECT_LIMIT")  or 48)),
    ("dev_confirm", int(os.environ.get("RSI_DEV_CONFIRM_LIMIT") or 48)),
    ("val_v3",      int(os.environ.get("RSI_VAL_LIMIT")         or 30)),
    ("frozen_v3",   int(os.environ.get("RSI_FROZEN_LIMIT")      or 30)),
)
```
- `gate_cases()`：从每场景 dev 池里确定性拆分（按 `case_id` 的 crc32 奇偶），得到互不相交的 `dev_select` 和 `dev_confirm`。**拆分结果固定，不随冠军变化**。
- `dev_select` 用于种群排序和 `es.tell()`；`dev_confirm` **只用于确认**，不参与任何候选排序。

### W3.3 新判定函数 `gate_decision_v2(cand, base)`（替换 `gate_decision`，旧函数保留供测试对照）
逐题配对，把双方都贴着 UB（gap<0.05）的中性题排除后计算：

| 步骤 | 套件 | 判定 | 失败原因码 |
|:---|:---|:---|:---|
| 1 | 全部套件 | 0 硬违规、0 刚性饥饿、0 倒挂、全部有效 | `INVALID_HARD_RULE` |
| 2 | dev_select | 满足下列**任一条**：① Δgap CI 下界 > 0，且 Δrigid CI 下界 > −0.5；② Δrigid CI 下界 > 0，且 Δutil CI 下界 > −0.3 | `NO_SIGNIFICANT_GAIN` |
| 3 | dev_confirm | 第 2 步命中的那条在这里**再次成立**（同样的 CI 条件），否则视为赢家诅咒 | `CONFIRM_FAIL` |
| 4 | val_v3 | 非劣效：Δutil CI 下界 > −0.5，且 Δrigid CI 下界 > −0.5 | `GENERALIZATION_GUARD_FAIL` |
| 5 | frozen_v3 | 同第 4 步 | `GENERALIZATION_GUARD_FAIL` |

- 阈值全部做成环境变量（`RSI_GATE_NONINF_UTIL=0.5`、`RSI_GATE_NONINF_RIGID=0.5`、`RSI_GATE_ALPHA=0.05`），默认值写在 `gates.py` 顶部常量里；
- `GateResult` 新增字段：`ci`（各套件各指标的 mean/lo/hi）、`n_informative`、`stage_failed`；
- 删除 `MIN_GAP_GAIN`、`MIN_RIGID_GAIN`、`MIN_P10_GAIN` 这类绝对小阈值（或者只作为附加条件保留，但不能单独作为晋升依据）。

### W3.4 调用方迁移（全部改为 `gate_cases()` + `gate_decision_v2()`）
| 文件 | 改动要点 |
|:---|:---|
| `tuner_cmaes.py` | 种群只评 `dev_select`，`es.tell` 用它的标量。按 `sort_key` 取前 `RSI_CMAES_FINALISTS`（默认 2）名，**逐个**跑 `dev_confirm → val_v3 → frozen_v3`（不再"第一名失败就 break"），第一个通过的晋升。第一阶段不显著时整代结束，不跑后续套件（省算力） |
| `gp_evolver.py` / `evolver.py` | 沙盒初筛继续用 `SANDBOX_DEV_LIMIT` 小样本；冠军提交时走完整的 v2 门禁 |
| `distiller.py` / `selfplay_loop.py` | 同上 |
| `bundle_import.py` / `sync_bundle.py` | 本地复考改用 v2 门禁；`GATE_LIMITS` 引用新元组 |
| `champion_rebaseline.py` | 套件改为新的四套件 |
| `scripts/rsi_test_stages.py` | "三套件确定性"阶段改为四套件 |

### W3.5 验收
- 单测 `tests/test_rsi_gates_v2.py`（用 `tmp_path`）：
  1. 候选逐题都比基线高 +0.05pp 但每题噪声 ±3pp（40 题）→ 不晋升；
  2. 候选在 dev_select 上显著、在 dev_confirm 上不显著 → `CONFIRM_FAIL`；
  3. 候选真实 +1.5pp（噪声 ±2pp，48 题）→ 晋升；
  4. 第一名在 confirm 阶段失败、第二名通过 → 第二名晋升；
  5. `val_v3` 上退化 1pp 且显著 → `GENERALIZATION_GUARD_FAIL`；
- 回归：`pytest tests/test_rsi_*.py` 全绿，`rsi_test_driver.py --profile smoke` 全绿；
- 上线后解除 W0 冻结（设 `RSI_PROMOTION_FREEZE=0`）。**预期晋升率降到个位数百分比**，这是正常现象。

---

## W4：统一训练与生产的预算口径（1 天，可与 W3 并行）

### W4.1 标定生产等效步数
- 新建 `scripts/rsi_calibrate_budget.py`：在**生产机（Mac）**上，对北极星固定集中 30 道代表题，用生产默认的 `budget_s` 跑 `solve_rsi_plan`（需要 W4.2 的步数统计），记录每题实际消耗的 `steps_used`，取 **P25** 作为 `RSI_PROD_EQUIV_STEPS`（保守值，确保线上大多数单子能跑满）。结果写入 `data/rsi/budget_calibration.json`（包含机器信息和日期）。

### W4.2 生产端记录并限制步数
- `facade.py::solve_rsi_plan`：构造
  `ExecutionBudget(max_steps=calib_steps or None, wall_timeout_s=budget_s, deterministic=False)` 放进 `opts["exec_budget"]`（不覆盖调用方显式传入的值），求解完把 `steps_used` 写进 `metadata`。
  这样线上同时受"标定步数"和"挂钟时间"约束，搜索行为和训练口径对齐。
- 读取 `budget_calibration.json` 时只按 `data_dir` 读，文件缺失时 `max_steps=None`（退回纯挂钟，行为和现在一致）。

### W4.3 训练门禁对齐
- `curriculum.py`：`RSI_EVAL_STEP_FLOOR` 的默认值从 `48000` 改为读取 `budget_calibration.json` 里的 `prod_equiv_steps`（缺失时仍用 48000）；
- `eval_cache`（如果已经按性能方案实施）的缓存键里加入 `prod_equiv_steps`。

**验收**：
- 单测：有标定文件时，`facade` 传入的 `exec_budget.max_steps` 等于标定值；没有标定文件时行为和旧版完全一致；
- 北极星报告里，"训练口径"和"生产口径"两档冠军 vs 种子的 Δ 都要给出；如果两档方向相反，必须在报告中显式标红。

---

## W5：场景划分对照实验与校准（1.5 天，依赖 W2、W3）

### W5.1 消融实验 `scripts/rsi_niche_ablation.py`
- **A 组（6 专家）**：当前 MAP-Elites 冠军集合；
- **B 组（1 全局冠军）**：以 Gen-0 `general_standard` 种子为起点，在**所有场景 dev_select 的并集**上跑 CMA-ES（代数和总评测次数与 A 组近 2 天的累计量对齐，或固定 200 代），门禁使用并集版的 `gate_decision_v2`；
- **C 组（Gen-0 种子集合）**：对照基线；
- 在北极星固定集上比较 A/B/C，按画像和场景分组报告置信区间。

### W5.2 根据结果决策（写进报告，由负责人拍板）
| 结果 | 动作 |
|:---|:---|
| A 显著优于 B | 保留 6 专家，执行 W5.3 校准分类器 |
| A 与 B 无显著差异 | 改为"1 全局冠军 + 少量场景覆盖参数（只覆盖 `weights` 中 ≤3 个关键项）"，场景从 6 个合并为 ≤3 个 |
| B 显著优于 A | 直接改用全局冠军，MAP-Elites 只保留为多样性档案，不参与路由 |

### W5.3 分类器校准（仅在保留专家时做）
- 在虚拟池 288+ 题上统计各特征的分布，调整 `NICHE_THRESHOLDS`，目标是任一场景占比 ≤35%、任一场景 ≥8%；
- 门槛定稿后，**同步修改 AGENTS.md 第二章表格**（审批 A2），并新增单测 `test_niche_thresholds_match_agents_md`：解析 AGENTS.md 表格里的数值，和 `NICHE_THRESHOLDS` 比对。

---

## W6：调整算力分配（1 天，依赖 W2）

### W6.1 暂停低效的策略蒸馏
- `daemon.py::_selfplay`：新增 `RSI_SELFPLAY_NICHES`（逗号分隔的白名单，默认空 = 全部关闭训练、只保留采样）。推荐值：`fragile_top_cap,multistop_lifo`（盲测中唯一有正向信号的两个场景）；
- `selfplay_loop.py`：新增前置条件——累计样本数 < `RSI_PV_MIN_SAMPLES`（默认 20000）时**只采样不训练**；
- 训练完成后，模型必须在离线验证集上达到 `policy_acc ≥ max(当前模型, 均匀猜测基线 × 2)`，否则不进入门禁（在 `_model_improved` 中加入基线比较，均匀猜测基线 = 1/平均候选数，从样本统计中得出）。

### W6.2 gap 分解探针 `scripts/rsi_gap_probe.py`
- 从北极星固定集中取 24 题（每画像 3 题）；
- 每题跑三档：生产口径、10× 步数、`max_steps=None` 加 `budget_s=600` 的长预算，再加上老单体长预算；
- 输出每题的 `UB − 最佳长预算解` 和 `最佳长预算解 − 生产口径解`，汇总为两部分：
  - **上界松弛部分**（长预算也拿不到的 gap，大概率是体积上界太松）；
  - **算法可达部分**（长预算能拿到、生产预算拿不到的 gap）。
- **决策规则**：算法可达部分平均 <2pp → 停止大规模调参，算力转到 W6.3；>5pp → 说明搜索预算和效率是瓶颈，优先做性能优化方案的 P0/P3（提速等于提分）。

### W6.3 错题按失败模式归档
- `curriculum.capture_online_hard_case` 和对抗挖题：写入 `hard_cases` 时新增 `failure_mode` 字段，判定规则写在 `backend/solver_v2/rsi/failure_modes.py`（新建，≤200 行）：
  - `RIGID_STARVED`：刚性件没装完；
  - `ZERO_PLACE`：放置数为 0；
  - `WEIGHT_BOUND`：载重达到 ≥95% 但体积 <80%；
  - `DOOR_SEAL_FAIL`：有封门需求但门区未封；
  - `LONG_ITEM`：超长件未放；
  - `LOW_UTIL`：gap 超过同场景 P90；
- admin 后台新增按 `failure_mode` 的统计；
- 后续引擎改进以"消灭某类失败模式"立项，用北极星对应子集验收。

---

## W7：真实订单采集（持续进行，非代码阻塞）
- 目标：脱敏真实订单从 17 张扩到 ≥300 张，各场景/画像不少于 20 张；
- 把真实订单单独做成 `real_holdout` 子集，加入北极星报告，**永远不参与训练和门禁**（单独存放在 `data/rsi/real_holdout/`，`load_cases_for_niche` 不读这个目录）。

---

## 8. 与性能优化方案（RSI_PERFORMANCE_OPTIMIZATION_PLAN.md）的衔接
- 性能方案 P0（缓存 + 两阶段筛选）中的"两阶段"由本方案 W3.4 取代（用 dev_select / dev_confirm 拆分，不再用"12 题初筛子集"）；缓存部分保留，缓存键需加入 `prod_equiv_steps` 和新套件名；
- 性能方案 P1 中 `RSI_EVAL_STEP_FLOOR=24000` 的建议由 W4 的标定值取代；
- 性能方案 P2（pv_net_v4）**推迟**，等 W6.1 的样本门槛和 W2 北极星证明策略网络有正贡献后再做；
- 更正：虚拟训练题池是 **6×48=288 道**，性能方案 v2 中"294"的说法有误，以本方案为准。

---

## 9. 执行顺序与验收里程碑

```mermaid
flowchart LR
  W0["W0 冻结晋升"] --> W2["W2 北极星 + stats.py"]
  W1["W1 数据卫生"] --> W2
  W2 --> W3["W3 统计门禁 + v3 套件"]
  W4["W4 预算口径统一"] --> W3
  W3 --> UNFREEZE["解除冻结"]
  W2 --> W5["W5 场景消融"]
  W3 --> W5
  W2 --> W6["W6 算力再分配"]
  UNFREEZE --> RUN["练功房重跑 2 天"]
  W5 --> RUN
  W6 --> RUN
  RUN --> CHECK{"北极星复评"}
```

| 里程碑 | 完成标志 |
|:---|:---|
| M1（第 1 天） | W0、W1 合入；北极星 Day-0 基线报告产出 |
| M2（第 3~4 天） | W3、W4 合入，冻结解除；`test_rsi_gates_v2.py` 全绿 |
| M3（第 5 天） | W5 消融报告、W6.2 gap 分解报告产出，负责人对场景架构和算力方向做出决策 |
| M4（重跑 2 天后） | 北极星固定集上冠军 vs 种子 **Δutil 或 Δrigid 的 95% CI 下界 > 0**，且训练口径和生产口径两档方向一致；轮换集方向一致；0 硬违规 |

**如果 M4 未达标**：不再追加调参算力，按 W6.2 的结论把投入转到引擎结构改进（失败模式驱动）或搜索提速。

---

## 10. 对外汇报口径（在 M4 达标前）
- 可以说：0 硬违规、0 无效解；刚性履约约 +1pp；修复了若干类货单（如封门薄板真实单）完全装不进去的问题；
- 不要说：晋升次数、dev 涨分、"利用率提升 X%"。
