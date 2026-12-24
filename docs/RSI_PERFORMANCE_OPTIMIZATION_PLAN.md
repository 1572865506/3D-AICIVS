# 3D-AICIVS RSI 练功房性能优化与算力利用率提升实施方案（v2 审评修订版）

> **文档用途**：面向执行开发 Agent 的可落地施工指南（已结合代码复检与交叉评审完成修订）。  
> **目标硬件**：离线练功房 PC（Intel i7-8700K 6 核 12 线程 + NVIDIA RTX 3070 Ti 8GB + 64GB DDR4 + WSL2）；线上生产端（Mac / 纯 CPU，零 PyTorch 依赖）。  
> **当前痛点**：题库扩充后（每场景 `dev=40, val=3, frozen_v2=6`，共 `49 × 6 = 294` 题次；注：dev 池 240 题 + 验证/盲测题），单进化周期耗时从 `< 10 分钟` 飙升至 `30+ 分钟`；CPU 成为唯一瓶颈，RTX 3070 Ti 与 64GB 内存利用率极低；神经网络 `pv_net_v3` 样本偏少（验证集仅 ~133 条），策略准确率仅 ~23%。

---

## 0. 必须遵守的架构红线（AGENTS.md 宪章约束）

任何实现任务在提交前必须满足以下硬约束：
1. **不可变宪法层严禁修改**：
   - `backend/solver_v2/engine/constraints.py`
   - `backend/solver_v2/validation/independent_validator.py`
   - `backend/solver_v2/engine/bounds.py`
   - `bench/suites/frozen_v2_suite.json` 及 `.sha256`
2. **三道盲测晋升门禁不得放宽**：任何晋升到冠军的变体仍必须完整通过 `dev(40) + val(3) + frozen_v2(6)` 的 `gates.gate_decision()` 判定，保持 `0 硬违规 / 0 刚性饥饿 / 0 弹性倒挂`。
3. **老单体保持冻结**：严禁修改 `backend/solver_v2/solver/unified_solver.py`。
4. **缓存信任边界铁律**：**候选个体的正式门禁判定永不吃缓存**；只有现任冠军基线三套件、已晋升冠军的完整成绩与 `rebaseline` 基线评测可以复用缓存，且每条缓存必须带完整性校验和。
5. **代码与测试规范**：
   - 所有新建模块严格控制在 **350 行以内**，包含中文模块 docstring（说明用途、输入/输出、被谁调用）；
   - `backend/` 内一律使用 `from backend.solver_v2...` 绝对导入；
   - 所有单元测试必须使用 `tmp_path` 隔离 `data/rsi/`，严禁污染生产账本与冠军档案；
   - 生产推理端（`backend/solver_v2/rsi/nn_infer.py`、`facade.py`）保持**零 PyTorch 依赖**，仅允许纯 Python + NumPy。

---

## 1. 前置诊断与现状瓶颈量化

### 1.1 发工单前建议先做 1 分钟基线排查（WSL2 练功房）
读取练功房 `data/rsi/daemon/state.json` 中最近 10 轮的 `cycles[].phase_s`（记录了 `mine` / `cmaes` / `gp` / `selfplay_train_gate` / `audit` 各阶段精确耗时），同时确认以下两项关键运行状态：
1. `RSI_EVAL_STEP_FLOOR` 当前是否保持默认 `48000`（见 `backend/solver_v2/rsi/curriculum.py#L80-L81`：`eff_max_steps = max(max_steps*4, total_req_units*160, step_floor)`，默认 `48000` 会导致 `max_steps=12000` 实际单题固定烧 48000 步）；
2. `aicivs_core` Rust 加速核在 WSL2 是否已编译生效（运行 `python -c "from backend.solver_v2.engine._accel import accel_info; print(accel_info())"` 核查）。

### 1.2 现状耗时账本（默认配置下）

| 阶段 | 当前行为 | 单周期求解次数 | 瓶颈说明 |
| :--- | :--- | :---: | :--- |
| 单题步数下限 | `RSI_EVAL_STEP_FLOOR` 默认 `48000` | — | **零代码改动即可调低的关键提速开关** |
| CMA-ES 基线评测 | 每轮重跑现任冠军 `dev(40)+val(3)+frozen(6)` | 49 | 冠军未变时完全属于重复计算 |
| CMA-ES 种群评测 | `pop=8` 个体全员跑满 40 道 dev 题 | 320 | 无初筛淘汰，劣质个体陪跑全部 40 题 |
| GP 算子进化 | `pop=6`（`offline_config.py#L76` 默认已是 6）× 12 初筛 + 冠军复赛 49 | 72 ~ 121 | 已有初筛，但每个体启动独立子进程 |
| 定期 Rebaseline | 每 50 周期全 6 场景重测（`champion_rebaseline.py#L104`） | 294 / 50 周期 | 未接入缓存，重复评测未变更冠军 |
| 自博弈采样 & 训练 | CPU 采样 2 题 → GPU 训 30KB 小模型（20 epochs） | 2 | 3070 Ti 仅工作 1~2 秒，其余 99% 闲置；且与 CPU 串行互斥 |
| 并发与加速核 | 默认 `workers = cpu_count - 2 = 10`；`aicivs_core` 仅覆盖 `ems.py` | — | 6 物理核开 10 进程竞争 L3 缓存；`construct`/`blocks`/碰撞支撑尚未补齐 Rust 核 |

---

## 2. P0 任务：确定性基线缓存 + CMA-ES 两阶段淘汰（最高优先级）

> **预期效果**：叠加合理的 `RSI_EVAL_STEP_FLOOR` 与缓存/两阶段淘汰，可将 CMA-ES 与基线阶段耗时大幅压缩，目标将单周期耗时从 `30+ 分钟` 压回 `8~12 分钟`（具体收益以 WSL2 `phase_s` 占比为准），且门禁严格度 0 妥协。

### 2.1 新建确定性基线评测缓存：`backend/solver_v2/rsi/eval_cache.py`

#### 设计规范
- **职责**：仅为**确定性模式（`deterministic=True`）下的基线/已晋升冠军/rebaseline** 提供逐题评测结果缓存。
- **硬性拒服条件**：
  - `deterministic == False` 时**拒绝读/写缓存**（直接返回 `None`，避免墙钟截断导致不可复现结果混入）；
  - **候选个体的正式门禁判定（`val`/`frozen_v2` 及决赛 `dev` 补考）禁止读缓存**，只能由调用方在明确标记 `role="baseline"` 时查询缓存。
- **缓存键（SHA-256）必须包含全部结果决定性因子**：
  1. `genome` 完整规范化 JSON（含 weights / search / operators）；
  2. 所引用算子源码内容 SHA-256（`block_op_id` / `scorer_op_id` / `lns_op_id`）；
  3. 所引用模型文件 SHA-256（`value_pruner_id` / `policy_id` 对应 `.json` 与 `.npz`）；
  4. `suite` 名称 + 有序 `case_id` 列表 + 题目内容摘要（container/manifest 哈希）；
  5. **完整评测环境快照**：`max_steps`、`step_floor`（即 `int(os.environ.get("RSI_EVAL_STEP_FLOOR") or 48000)`）、`budget_s`、`seed`、`deterministic`、`wall_factor`、`case_timeout_s`、`accel_backend`（来自 `accel_info()["backend"]`）；
  6. **扩展代码指纹**：不仅覆盖 `backend/solver_v2/engine/*.py`，还必须覆盖 `backend/solver_v2/engine/_accel/*.py` 以及 `backend/solver_v2/rsi/{curriculum,genome,nn_infer,pruner_models,features_v2,trajectory}.py` 的文件 SHA-256。
- **防污染与原子持久化**：
  - 默认路径：`<data_dir>/cache/eval_cache.json`（`.tmp` + `os.replace` 原子写）；
  - 每条缓存写入时附带 `payload_sha256`（对 `key + records` 的规范 JSON 计算 SHA-256）；读取时先校验 `payload_sha256`，校验失败或反序列化异常一律视为 cache miss 并自动剔除脏条目；
  - LRU 容量：默认保留最近 `800` 条且单文件上限 `32MB`（足以覆盖每周期基线 3 条 + 每 50 周期 `rebaseline` 全场景 18 条的跨周期复用）；
  - 环境变量开关：`RSI_EVAL_CACHE=1`（默认开启，`0` 关闭）。
- **接入消费方**：
  - `backend/solver_v2/rsi/tuner_cmaes.py`（基线三套件读写 + 晋升后写入新冠军成绩）；
  - `backend/solver_v2/rsi/champion_rebaseline.py`（每 50 周期全场景重测，天然大额缓存命中源）；
  - `backend/solver_v2/rsi/distiller.py` / `selfplay_loop.py`（仅限基线三套件查询）。

### 2.2 CMA-ES 两阶段筛选（Successive Halving）：修改 `backend/solver_v2/rsi/tuner_cmaes.py`

#### 改造流程
1. **基线获取优先查缓存**：
   - 仅当 `evaluator.deterministic` 为 `True` 时，按 `role="baseline"` 查询 `("dev", "val", "frozen_v2")`；
   - 仅将未命中的套件批量派发给 `evaluator.evaluate_many()`，计算完毕后原子写入缓存。
2. **第 1 阶段（锁定子集海选初筛）**：
   - 新增环境变量 `RSI_CMAES_SCREEN_LIMIT`（默认 `12`；若 `<= 0` 或 `>= len(cases["dev"])` 则退化为全量评测）；
   - **子集锁定（防止目标函数漂移）**：从 `cases["dev"]` 中按**确定性固定规则**抽取 `screen_limit` 道题（例如按 `case_id` 排序后均匀等步长抽样，或仅按 `niche + dev_case_ids_hash` 固定抽样，**绝不随冠军变更而漂移**），既保证 CMA-ES 跨代目标函数口径稳定，又提升缓存复用率；
   - 全部 `population` 个候选个体并行评测 `screen_cases`，用初筛得分调用 `es.tell()` 更新 CMA-ES 分布。
3. **第 2 阶段（决赛补考与遍历语义修正）**：
   - 从初筛结果中按 `sort_key()` 降序选出最多 `top_k = int(os.environ.get("RSI_CMAES_FINALISTS") or 2)` 名决赛个体（前提：初筛 `is_valid == True` 且 `screen_rigid >= base_screen_rigid - GATE_RIGID_TOLERANCE`）；
   - **修正原有 `break` 语义**（原 `tuner_cmaes.py#L88-L144` 第一名未过 `dev_gain_ok` 就直接 `break`，会导致第 2 名永远无机会）：
     - 批量并行对这 `top_k` 名决赛个体**补跑剩余的 `dev` 题目**（`remaining_cases = [c for c in dev_cases if c not in screen_cases]`），并将初筛记录与补考记录按原 `dev_cases` 顺序合并，构造出**完整 40 题的 `SuiteStats`**；
     - 顺序遍历这 `top_k` 名决赛个体：
       - 若未通过 `dev_gain_ok(cand_dev_stats, base_stats["dev"])`：记录账本后 **`continue` 检查下一名决赛个体**（不再直接 `break`）；
       - **第一个通过 `dev_gain_ok()` 的个体**进入正式盲测门禁：并行跑 `val(3) + frozen_v2(6)`（**绝不吃缓存**）→ 调用 `gate_decision(cand_stats, base_stats)`；
       - 若 `decision.promoted == True`：调用 `archive.promote_elite()`，将新冠军三套件完整成绩写入基线缓存，并 `break` 结束本代晋升；若未通过泛化门禁，记录账本后可继续检查下一名决赛个体或结束本代（默认每代最多晋升 1 次）。
4. **账本透明记录**：
   - 在 `ledger.record_generation()` 的 `metrics` 中记录 `screen_cases_count`、`finalists_count`、`cache_hits`、`step_floor`。

### 2.3 P0 验收标准
- 新增单元测试 `tests/test_rsi_eval_cache_and_screening.py`（强制使用 `tmp_path`）：
  1. **缓存键完备性测试**：改变 `RSI_EVAL_STEP_FLOOR`、`wall_factor`、`seed`、算子源码、模型权重或 `curriculum.py` 指纹时，必须 cache miss；
  2. **防污染与确定性保护测试**：`deterministic=False` 拒绝缓存；篡改缓存 JSON 内任意记录数值时，`payload_sha256` 校验失败并回退重算；
  3. **两阶段合并等价性与遍历语义测试**：决赛合并后的完整 `SuiteStats` 与直接全量评测一致；构造第 1 名在补考阶段落败、第 2 名通过的场景，验证第 2 名能成功进入门禁并晋升。
- 回归验证：`pytest tests/test_rsi_*.py` 全绿；`scripts/rsi_test_driver.py --profile smoke` 全绿。

---

## 3. P1 任务：WSL2 零代码开关调优与进程池复用

> **预期效果**：零代码调参可立即见效；进程池复用额外减少周期内反复 import 与进程创建开销。

### 3.1 练功房 WSL2 推荐环境变量（立即可测）
```bash
# 1) 单题步数下限（零代码立减单题耗时，建议先用 1~2 周期实测 24000 vs 48000 对装柜率的影响）
export RSI_EVAL_STEP_FLOOR=24000

# 2) i7-8700K（6 物理核 12 线程）：实测 6 vs 8，避免 10 进程竞争 12MB L3 缓存
export RSI_OFFLINE_WORKERS=6
export RSI_DAEMON_GP_WORKERS=6

# 3) CMA-ES 种群从默认 8 降至 6（减少 25% 总评测任务量；注：RSI_DAEMON_GP_POP 默认已是 6）
export RSI_DAEMON_CMAES_POP=6
export RSI_DAEMON_GP_POP=6

# 4) P0 落地后生效的参数
export RSI_CMAES_SCREEN_LIMIT=12
export RSI_CMAES_FINALISTS=2
export RSI_EVAL_CACHE=1
export RSI_OFFLINE_GPU=1
```

### 3.2 `RSIDaemon` 进程池复用
- **改动位置**：`backend/solver_v2/rsi/daemon.py`、`backend/solver_v2/rsi/tuner_cmaes.py`、`backend/solver_v2/rsi/parallel_eval.py`。
- **设计要点**：
  - 允许 `tune_niche_cmaes()` 接收可选 `evaluator: Optional[ParallelEvaluator] = None`；
  - `RSIDaemon` 维护常驻 `self._evaluator`，在 `daemon` 退出、`finally` 或每 50 周期 / RSS 达到 `max_rss_gb` 的 80% 时主动 `close()` 并重建，防止内存碎片长期增长。

---

## 4. P2 任务：喂饱 RTX 3070 Ti（`pv_net_v4` 升级 + 异步 Actor-Learner）

> **预期效果**：将训练样本量从 `< 1,000` 扩充至 `20,000+`，策略准确率目标区间从 ~23% 提升至 `45%~60%`（视样本质量与特征区分度，以实测为准），且 GPU 训练完全不阻塞 CPU 进化周期。

### 4.1 第 0 步（强制）：全库 `pv_net_v3` 硬编码盘点
开工前必须全库 `grep -rn "pv_net_v3" backend/ training/ scripts/`，确保以下已知硬编码点全部统一兼容 `("pv_net_v3", "pv_net_v4")`：
- `backend/solver_v2/rsi/selfplay_loop.py`：`#L94`（过期模型清理 glob）、`#L118-L123`（`_latest_policy_model` glob 与 `model_type` 校验）、`#L204`（新模型 ID 前缀）；
- `backend/solver_v2/rsi/pruner_models.py`：`#L250`、`#L267`（按 `model_type` 分派加载钩子）；
- `backend/solver_v2/rsi/nn_infer.py`（模型结构与权重键兼容加载）；
- `backend/api/rsi_admin_api.py`（模型列表与状态展示）；
- `scripts/rsi_offline_cli.py`（CLI 帮助文本与筛选逻辑）。

### 4.2 特征与网络升级：`pv_net_v4`
- **改动位置**：`features_v2.py`、`training/rsi_torch/{model,train,export}.py`、`nn_infer.py` 及上述盘点文件。
- **具体改动**：
  1. **加入 6 维 Niche One-Hot 场景特征**，消除 6 大差异化场景混训导致的策略冲突；
  2. **适度扩容**：`HIDDEN: 32 -> 64`，`VALUE_HIDDEN: 16 -> 32`（权重约 `90~120KB`，生产端纯 CPU NumPy 单步推理仍 `< 0.6ms`）；
  3. **向后兼容**：`nn_infer.py` 根据 `.json` 中的 `model_type` 动态路由 `pv_net_v3` / `pv_net_v4`，保证旧快照 1 秒热回滚不报错；
  4. **数值对齐单测**：补充 PyTorch vs 纯 NumPy 前向推理误差 `< 1e-5` 的单元测试。

### 4.3 扩大样本池与 Actor-Learner 异步解耦
- **样本与训练配置**（充分利用 64GB 内存 + 8GB 显存）：
  - `RSI_PV_REPLAY_SHARDS` 提升至 `500~1000`；`RSI_DAEMON_SELFPLAY_CASES` 提升至 `4`；
  - `training/rsi_torch/train.py` 增加 `CosineAnnealingLR` 与基于 `gap_to_ub` 的样本质量加权；
  - 串行模式下设 `RSI_TRAIN_EVERY_N_CYCLES=5`。
- **异步解耦（新增 `scripts/rsi_gpu_learner.py`，≤250 行）**：
  - **CPU Actor（`RSIDaemon`）**：配置 `RSI_DAEMON_ASYNC_TRAIN=1` 时，`selfplay` 阶段只采样落盘不阻塞训练；周期末尾扫描 `data/rsi/pending_models/`，对候选模型**完整复用 `gates.gate_decision()` + `archive.promote_elite()`** 走三道盲测门禁与快照晋升链路，保持账本与回滚语义 100% 一致。
  - **GPU Learner（独立常驻进程）**：监听 `data/rsi/selfplay/` 新增分片数，每满 `N` 个新分片（默认 `10`）即在 RTX 3070 Ti 上异步训练并导出 `.npz` + `.json`（原子写），指标优于上一代后写入 `data/rsi/pending_models/<model_id>.json` 通知 CPU Actor 验收。

---

## 5. P3 任务：扩展 `aicivs_core`（Rust + PyO3）原生加速核

> **事实说明**：`backend/solver_v2/engine/_accel/__init__.py` 已具备完整的 Rust/PyO3 后端选择器（`AICIVS_ACCEL=auto|off`、导入回退、冒烟自检），`ems.py` 已接入 `aicivs_core.ems_place`，且已有 `tests/test_accel_parity.py` 与 `scripts/rsi_test_driver.py` 的「加速核一致性」阶段。P3 是在现有基础上**向剩余热点补核**，而非从零搭建。

### 5.1 实施步骤
1. **Profile 定位剩余热点**：在 WSL2（开启 `AICIVS_ACCEL=auto`）运行 `scripts/rsi_profile.py`，统计 `ems_place` 加速后排名前 3 的纯 Python 热点函数（预期位于 `construct.py` 的碰撞/底部支撑面积检测、`blocks.py` 的候选块生成与打分循环）；
2. **向 `aicivs_core` 补齐原生核**：将排名前 2~3 的纯 Python 几何/打分热循环迁入 Rust 扩展，并通过 `engine/_accel/__init__.py` 按接口存在性渐进启用（旧版扩展自动回退纯 Python）；
3. **扩展一致性守护**：在 `tests/test_accel_parity.py` 中补充新核函数的 6 大场景 bit-level 一致性断言（`AICIVS_ACCEL=auto` vs `AICIVS_ACCEL=off` 输出 `placements` 与 `score` 0 差异）。

---

## 6. 建议分批交付顺序

1. **前置检查（5 分钟）**：查 WSL2 `daemon/state.json` 的 `phase_s` 耗时占比 + `accel_info()` 状态 + 试调 `RSI_EVAL_STEP_FLOOR` 与 `RSI_OFFLINE_WORKERS=6`。
2. **工单 1（P0，半天）**：实现 `eval_cache.py`（含完整环境/代码指纹与防污染校验）+ `tuner_cmaes.py` 锁定子集两阶段淘汰与决赛遍历修正 + 接入 `champion_rebaseline.py` + 单元测试。
3. **工单 2（P1，2 小时）**：`RSIDaemon` 进程池复用 + 固化 WSL2 环境变量。
4. **工单 3（P2，1~2 天）**：全库盘点 `pv_net_v3` → 升级 `pv_net_v4`（加 Niche 特征 + `hidden=64` + 兼容 `v3`）→ 实现 `scripts/rsi_gpu_learner.py` 异步解耦（复用 `gate_decision` + `promote_elite`）。
5. **工单 4（P3，2~3 天）**：`rsi_profile.py` 定位剩余热点 → 为 `aicivs_core` 补核 → 扩展 `test_accel_parity.py` 回归验证。
