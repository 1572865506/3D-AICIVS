# RSI 训练第 495 周期复盘 · 修整方案（交付执行 Agent）

> 数据来源：`data/rsi_lab_mirror/rsi_ledger.db`（实验室镜像，913 条 generations / 81 个快照 / 478 道错题，截至 2026-12-11T14:45Z）。
> 主仓 `data/rsi/` 只同步到 gen75，**不要**以它为准。镜像目录是只读副本（`sync_lab_data` 每 5 s 覆盖），任何数据清理都必须在实验室机器的真实 `data/rsi/` 上执行。

---

## 0. 执行前必读（硬约束）

1. **宪法层禁止修改**：`engine/constraints.py`、`validation/independent_validator.py`、`engine/bounds.py`、`bench/suites/frozen_v2_suite.json(.sha256)`。本方案所有改动都只在 `backend/solver_v2/rsi/` 与 `tests/` 内。
2. 不得放宽任何硬约束口径来"涨分"；本方案的方向全部是**收紧门禁、消除噪声**。
3. 新建模块 ≤ 350 行，带中文 docstring；使用 `from backend.solver_v2...` 绝对导入。
   注意 `daemon.py` 已 351 行、`curriculum.py` 337 行，新增逻辑请拆到新模块，不要继续往里堆。
4. 单元测试全部使用 `tmp_path` 隔离 `data/rsi/`。
5. 守护进程正在运行（pid 209457，cycle≈495）。代码改完后需要**停守护 → 部署 → 重启**，并在重启前做一次 §T3 的"冠军统一重测"，否则新门禁会拿旧口径的基线做比较。

---

## 1. 现状结论（问题证据）

| # | 问题 | 证据 |
|---|---|---|
| P1 | 各算子门禁用的题数不同，冠军在两种解之间来回切换 | CMA-ES / evolver / sandbox 用 dev4·val3·frozen3；distiller / selfplay / sync_bundle 用 dev3·val2·frozen2。fragile 场景 18 次晋升里，distill 解（刚性约 93%、frozen 约 68%）和 CMA-ES 解（刚性约 80%、frozen 约 72%）交替上位 |
| P2 | 冠军存的 fitness 是用不同题集算出来的，快照总分不可比 | 快照 avg_util 从 91.5 降到 85.4，并不代表能力下降 |
| P3 | 晋升没有最小涨幅要求 | 31 次晋升 `delta_util < 0`，8 次 `|delta| < 0.05` |
| P4 | 每次蒸馏晋升写两行账本记录 | `archive.promote_elite` 写一行，`distiller.py:243` 又写一行；32 对重复，另有 30 行指标为 0 的历史脏数据 |
| P5 | 蒸馏空跑浪费算力 | 最近 15 h，dense 跑了 31 次、general 跑了 39 次，晋升都是 0；dense 的 delta 每次恰好是 0.000（策略对它没有任何影响） |
| P6 | 策略网络偏弱 | 样本 773 条，policy_acc 0.28，val_loss 70 明显高于 train_loss 53 |
| P7 | 错题本严重偏向 multistop | 478 道里 437 道是 multistop，door 只有 5 道；配额上限是后来才加的，之前超出的没有清理 |
| P8 | **door 的 val 指标被一道"装不满"的题锁死** | val 题 `adv_door_thin_seal_45hq_s7367`：UB=28.32%、实际 28.32%，刚性 100%。这道题装多少已经被物理上限定死，val 平均值 =(68.64+28.32)/2≈48.5，永远不会动。而且这道题在评测记录里被判为 `fragile_top_cap`，挑题时却被归到 door，**两处场景判定结果不一致** |
| P9 | general 的 val 里也有同类题 | `underfilled_rigid_40hq_s2061`：UB=77.0%，实际 77.0%，gap=0 |
| P10 | val/frozen 门禁比较的是绝对利用率，不是 gap | 对 UB 很低的题，利用率几乎不会变，门禁等于形同虚设，或者被噪声左右 |
| P11 | 用于门禁的 frozen 题太少 | frozen_v2 一共 60 题，每个场景只取前 3 题（dense 只匹配到 2 题），统计噪声大 |
| P12 | models 目录膨胀 | 镜像 `models/` 有 892 份 pv_net 文件（19 MB）。`_prune_old_models(keep=20)` 保留的是 `keep*3` 份，而且最近 300 条账本里出现过的 op_id 都受保护，导致实际几乎删不掉 |

---

## 2. 任务清单（按执行顺序）

### T1. 统一门禁题集与门禁函数（解决 P1、P10、P11）· 优先级 P0

**目标**：全项目只有一份门禁题集配置、一个门禁函数，所有晋升路径都走它。

**改动**：
1. 在 `backend/solver_v2/rsi/gates.py` 新增：
   ```python
   GATE_SUITE_LIMITS: Tuple[Tuple[str, int], ...] = (("dev", 4), ("val", 3), ("frozen_v2", 6))
   def gate_cases(niche, ledger) -> Dict[str, List[dict]]  # 统一按上表调用 load_cases_for_niche
   def gate_decision(cand: Dict[str, FitnessScore], base: Dict[str, FitnessScore]) -> GateResult
   ```
   `GateResult` 至少包含 `promoted: bool`、`reason: str`（`PROMOTED / INVALID_HARD_RULE / NO_DEV_IMPROVEMENT / BELOW_MIN_GAIN / GENERALIZATION_GUARD_FAIL`）以及各套件的 delta。
   frozen 上限从 3 提到 6 只是多读几道考卷，**不改考卷文件**。`load_cases_for_niche` 在匹配题不足时会补合成题，这是现有行为。
2. **val/frozen 不退化的判定改成"按题比较 gap"**：
   - 对每道题计算 `gap_to_ub_pct`，比较候选和基线在该套件上的平均 gap：`cand_gap_avg <= base_gap_avg + GATE_VAL_TOLERANCE`；
   - 同时保留刚性不退化：`cand.avg_rigid >= base.avg_rigid - GATE_RIGID_TOLERANCE`；
   - 已经贴着 UB 的题（基线 gap < 0.05 且候选 gap < 0.05）视为中性，不参与判定。这样 P8、P9 里那种装不满的题就不会锁死门禁。
3. 下面这些地方的门禁判断全部删掉，改为调用 `gate_cases` + `gate_decision`：
   - `tuner_cmaes.py:44-46, 85-90`
   - `tuner.py:125-127` 以及对应的判定段
   - `evolver.py:71`（`_baseline_suites`）、`evolver.py:166-176`
   - `sandbox_worker.py:55`（`limit = 4 if sname == "dev" else 3`）→ 改为从 `GATE_SUITE_LIMITS` 读取
   - `distiller.py:143, 180, 194-224`（`suite_limits` 参数保留，但默认值改成 `GATE_SUITE_LIMITS`）
   - `selfplay_loop.py:241`（删掉写死的 `suite_limits`）
   - `sync_bundle.py:54`（`GATE_LIMITS` 改为引用 `GATE_SUITE_LIMITS`）、`bundle_import.py` 中的门禁段
4. distiller 现在的"dev 否决后跳过 val/frozen"优化保留，但跳过时 reason 必须由 `gate_decision` 给出。

**验收**：
- `grep -rn '0\.15\|("dev", [0-9])\|limit=4\|limit=3' backend/solver_v2/rsi/` 只在 `gates.py` 中命中；
- 新增测试 `tests/test_rsi_gates_unified.py`：
  a) 构造基线和候选 FitnessScore，验证 5 种 reason 各自的判定；
  b) 验证"贴 UB 的中性题"不会导致 GENERALIZATION_GUARD_FAIL；
  c) monkeypatch `load_cases_for_niche`，断言 tuner_cmaes / distiller / evolver 拿到的 limit 完全相同。

---

### T2. 最小涨幅门槛（解决 P3）· P0

**改动**（在 `gates.gate_decision` 内实现）：dev 必须满足 `sort_key` 严格更大，**而且**至少满足下面一条：
- `rigid_tier` 上升；或
- 刚性值提高 ≥ `MIN_RIGID_GAIN = 0.3`；或
- 刚性不降（≥ 基线 − 0.05），同时 `avg_gap_to_ub_pct` 下降 ≥ `MIN_GAP_GAIN = 0.10`；或
- 刚性与 gap 都不降，同时 `p10_utilization_pct` 提高 ≥ 0.2。

否则判为 `BELOW_MIN_GAIN`（单独设一个 reason，方便统计）。阈值通过环境变量 `RSI_MIN_GAP_GAIN`、`RSI_MIN_RIGID_GAIN` 配置。

CMA-ES 的 `ranked` 循环（`tuner_cmaes.py:79-81`）里预筛条件 `cand_dev.sort_key() <= best_dev.sort_key()` 也要改成调用同一个"dev 是否显著更好"的函数，避免白跑 val/frozen。

**验收**：测试覆盖：仅 +0.01 gap 被拒；刚性档位提升但 util 下降被接受；刚性 −1 但 gap −2 被拒（刚性优先）。

---

### T3. 统一用同一套题重测全部冠军（解决 P2）· P0

**新建** `backend/solver_v2/rsi/champion_rebaseline.py`（≤ 200 行）：
- `rebaseline_all(archive, registry, ledger, *, max_steps, workers) -> Dict`：对 6 个场景的当前冠军，用 `gate_cases` 题集跑 dev/val/frozen，把结果写回 `elites[niche]["fitness"]`（dev），并新增 `elites[niche]["gate_fitness"] = {"dev":..., "val":..., "frozen_v2":...}`；
- 写一份 `snap_rebaseline_<ts>.json` 快照，`mutation_type="rebaseline"`。这一步**不算晋升**，账本 `promoted=0`、`reject_reason="REBASELINE"`；
- 生成 `reports/champion_board.json`：每个场景一行，记录三套件的 util、gap、rigid，以及当前用的 genome、算子、policy。

**接入**：
- `daemon.py` 每 `RSI_REBASELINE_EVERY`（默认 50）个周期调用一次。抽成 `_maybe_rebaseline`，放进新模块，`daemon.py` 只加一两行调用，控制行数；
- 所有门禁比较的基线一律在当场重新评测得到，**不要**直接读 `elites[...].fitness`。目前 tuner_cmaes 和 distiller 已经是当场评测，要确认 evolver 和 bundle_import 也是。

**验收**：运行一次后，`snapshots` 表里每个场景的 avg_util 都用同一套题计算；连续调用两次，结果逐位一致（确定性要求）。

---

### T4. 修复账本重复与脏数据（解决 P4）· P1

1. `distiller.py:243` 的 `record_generation` 只在 **未晋升** 时写；晋升的记录交给 `archive.promote_elite` 写。同时 `promote_elite` 需要新增可选参数 `op_id`、`extra_metrics`，把 `model_id`、`cases`、`base`、`errors` 这些信息带进去（目前 promote_elite 写的 op_id 取的是 `scorer_op_id`，对 distill 来说是错的，应该是 model_id）。
2. `archive.promote_elite` 的 `delta_util` 改为基于当场重测的基线 `base_dev` 计算（新增参数 `base_fitness`），不再用 `prev_entry.fitness`（那是另一套口径）。另外新增 `delta_gap`、`delta_rigid` 字段，写进 `metrics_json`。
3. 新建一次性脚本 `backend/solver_v2/rsi/tools/ledger_cleanup.py`（必须支持 `--dry-run`，默认 dry-run）：
   - 把同一 `niche` + 同一 `created_at`、且 `promoted=1`、`dev_util=0`、`metrics_json='{}'` 的重复行标记为 `reject_reason='DUP_RECORD'`，`promoted=0`。**不要物理删除**，账本只允许追加，便于审计；
   - 输出清理前后的统计。
4. 增加 ledger 查询 `count_true_promotions()`，排除 DUP_RECORD 和 REBASELINE。admin 面板的统计改用它。

**验收**：在 tmp_path 账本上模拟一次 distill 晋升，`generations` 表只新增 1 行，op_id 等于 model_id；清理脚本 dry-run 不写库。

---

### T5. 蒸馏 / 场景调度降频（解决 P5）· P1

**新建** `backend/solver_v2/rsi/scheduler_stats.py`：
- `niche_phase_stats(ledger, niche, mutation_type, window=20) -> {"attempts", "promotions", "zero_delta_streak"}`；
- `should_skip_phase(...)`：如果最近 `window` 次尝试晋升为 0，或者 `zero_delta_streak >= 8`（delta 恰好为 0，说明策略没有任何作用），就返回 True，并带上冷却周期数（默认 30 个周期，每次重启后重新计算）。

**接入**：
- `daemon.run_cycle` 在 selfplay、cmaes、gp 三个阶段开始前分别检查，被跳过的阶段在 report 里写 `"skipped": "COOLDOWN"`；
- `pick_niche` 的权重改为 `(gap+1) × min(stall,50) × (0.3 if 最近 30 次该场景所有阶段晋升都为 0 else 1)`，把算力让给还有进展空间的场景。

**验收**：测试伪造 20 条 distill 零晋升记录，`should_skip_phase` 返回 True；伪造一条新的晋升后返回 False。

---

### T6. 错题本重平衡 + 场景判定一致性（解决 P7、P8）· P1

1. **场景判定不一致（P8，先修）**：`load_cases_for_niche`（`curriculum.py:196`）挑题时把 `adv_door_thin_seal_45hq_s7367` 判为 door_thin_seal，评测记录（`curriculum.py:159`）却判为 fragile_top_cap。两处都调用 `classify_manifest_niche(extract_manifest_features(...))`，请排查参数差异（container/sku 解析、features 的入参、是否叠加了 `extra_options`），统一成一个 helper：`niche_of_case(case_dict) -> str`，两处都改用它。
   新增测试：遍历 dev/val/frozen_v2 全部题，断言挑题判定的场景 == 评测记录里的 niche。
2. **错题本重平衡**：`tools/ledger_cleanup.py` 增加 `--rebalance-hard-cases`：每个场景按 `gap_to_ub_pct` 降序保留前 `RSI_MINE_CAP_PER_NICHE`（60）道，其余移到新表 `hard_cases_archive`，不删除。
3. **定向补题**：`mine_adversarial_cases` 目前按 `idx % 6` 平均轮转出题。改为按"该场景错题数缺口"加权出题（缺口越大出题越多），door_thin_seal / dense_thin_panel 优先。
4. `load_cases_for_niche` 从错题本取 dev 题时，当前是按 gap 降序取前 N 道，会一直拿同几道最难的题。改为确定性地轮换：`seed = cycle // RSI_REBASELINE_EVERY`，在 top-3N 里抽 N 道。**val/frozen 不受影响，继续保持固定。**

**验收**：重平衡 dry-run 后 multistop ≤ 60 道；判定一致性测试通过。

---

### T7. val 套件里"贴 UB 题"的处理（解决 P8、P9）· P1

不修改 `val_suite.json` 的内容（它虽然不在宪法层，但改它会让历史数据失去可比性）。处理方式：
- 由 T1 的"按题比较 gap + 中性题排除"在门禁层面解决；
- 在 `champion_board.json` 里额外报告 `val_informative_cases`：去掉中性题后剩下的题数。如果某场景这个数 < 2，打一条 WARN，提示需要人工补充 val 题（向人类负责人报告，Agent 不要自行改套件）。

---

### T8. 策略网络训练质量（解决 P6）· P2

1. `selfplay_loop` 每周期默认只采 2 题（`RSI_DAEMON_SELFPLAY_CASES=2`）。改为**累积训练**：训练集 = 最近 K 个分片（`RSI_PV_REPLAY_SHARDS`，默认 200），而不是只用 40 个分片；
2. 训练早停：val_loss 连续 3 个 epoch 不降就停止，导出 best epoch 的权重（目前导出的是最后一个 epoch）；
3. `train_progress.json` 增加 `train_val_gap = val_loss - train_loss`。如果超过阈值（默认 15），本次模型**不进入门禁**，直接 `reason="OVERFIT_SKIP"`，节省门禁评测的算力；
4. 只有 `policy_acc` 提升或 `value_mae` 下降的模型才送去门禁（和上一个被门禁评测过的模型比较）。

**验收**：在 tmp_path 用假分片跑 3 个 epoch，确认早停和 OVERFIT_SKIP 两条路径都能触发。

---

### T9. 模型文件清理（解决 P12）· P2

`selfplay_loop._prune_old_models`：
- 保留数量修正为 `files[keep:]`（现在是 `keep*3`），keep 默认 20；
- 受保护集合改为：当前激活冠军 + 最近 10 个快照引用的 policy_id / value_pruner_id。不再把"最近 300 条账本出现过的 op_id"都列为受保护（这正是删不掉的原因）；
- 被清理的文件先移到 `models/_trash/`，保留 3 天后再删，方便回滚。

**验收**：tmp_path 里放 100 个假模型，其中 3 个被快照引用；清理后剩 20 个加这 3 个，其余进了 `_trash`。

---

## 3. 部署顺序

1. 完成 T1、T2、T4 的代码和测试 → `pytest tests/test_rsi_*.py -q` 全部通过。
2. 完成 T6.1（场景判定一致性），这一项会影响 T3 的结果。
3. 完成 T3 → **停守护** → 在实验室机器上执行：
   ```bash
   python -m backend.solver_v2.rsi.tools.ledger_cleanup --dry-run        # 先看统计
   python -m backend.solver_v2.rsi.tools.ledger_cleanup --apply --rebalance-hard-cases
   python -c "from backend.solver_v2.rsi.champion_rebaseline import main; main()"
   ```
4. 重启守护。观察 50 个周期，对照 §4 的验收指标。
5. 再依次上线 T5、T7、T8、T9（这些可以在守护运行期间分批完成，每批都要停机重启）。

回滚方案：每一步之前用 `admin.html` 或命令行把当前快照 id 记下来；出问题时 1 秒回滚，代码用 `git revert`。

---

## 4. 观察期验收指标（重启后 50 周期）

| 指标 | 目标 |
|---|---|
| 同一场景冠军在两个 genome 之间来回切换（A→B→A） | 0 次 |
| 晋升中 `delta_gap ≤ 0` 且 `delta_rigid ≤ 0` 的比例 | 0% |
| 每次晋升的账本行数 | 1 |
| 被 COOLDOWN 跳过的 distill 阶段占比 | ≥ 30%（说明算力被让出来了） |
| `champion_board.json` 中 6 个场景都基于同一题集 | 是 |
| frozen_v2（统一 6 题口径）总体 avg gap | 不高于 rebaseline 时的数值 |
| 宪法 SHA-256 校验 | 每周期通过 |

---

## 5. 明确不做的事

- 不修改 `bounds.py` 的 UB 计算方式。general 刚性约 70% 的问题请先用 `champion_board.json` 人工确认是否属于超订（`rigid_overbooked`），再决定是否需要人类介入调整评测题。
- 不修改 `frozen_v2_suite.json` 和 `val_suite.json`。
- 不修改 `unified_solver.py`。
- 不放宽 `GATE_VAL_TOLERANCE`、`GATE_RIGID_TOLERANCE`。

---

## 6. 执行记录（2026-12-11 晚，第一批：T1/T2/T3/T4/T6.1）

| 任务 | 状态 | 落点 |
|:---|:---|:---|
| T1 统一门禁题集与判定 | ✅ | `backend/solver_v2/rsi/gates.py`（`GATE_SUITE_LIMITS` / `gate_cases` / `SuiteStats` / `gate_decision`），调用方全部迁移 |
| T2 最小涨幅门槛 | ✅ | `dev_gain_ok` + `BELOW_MIN_GAIN`；已在实盘账本观察到该判定 |
| T3 冠军统一重测 | ✅ | `champion_rebaseline.py` + daemon 每 50 周期钩子；`reports/champion_board.json` |
| T4 账本去重 | ✅ | distiller 只在未晋升时记账；`promote_elite` 支持 `op_id/base_fitness/extra_metrics`；`tools/ledger_cleanup.py`（默认 dry-run）；`ledger.count_true_promotions()` |
| T6.1 场景判定一致性 | ✅ | `curriculum.niche_of_case()` 同时用于挑题与评测记录 |
| T5/T7/T8/T9 | ⏳ 下一批 | 冷却调度 / 训练质量 / 模型清理 |

### 6.1 实盘执行结果

- 账本 dry-run：严格重复组 **0**（distiller 双写此前已修）；仍存在 30 行历史零指标记录，因不满足"同 niche+同时间"条件未标记；
- 错题重平衡：multistop **437 → 60**，归档 **377** 道到 `hard_cases_archive`；
- 统一重测快照：`snap_rebaseline_20261211151637`；`door_thin_seal` 报 WARN（val 有效题仅 1 道，即 P8 里那道贴 UB 的题）；
- 重启后首个周期：`BELOW_MIN_GAIN` 生效（fragile distill Δ=-1.00% 被拒）。

### 6.2 观察期注意

- 统一重测把各场景 fitness 重置为**同一题集口径**，短期内晋升会明显变少（旧基线偏高）；
- 预期 50 周期后按 §4 指标验收：切换 0 次、晋升 delta 全为正、每晋升 1 行账本。
