# 离线 RSI 练功房 · 实施与运维手册（P0–P3）

> 配套：`offline_rsi_plan.md`（设计与验收口径）、`WSL2_DEPLOY.md`（Windows/WSL2 部署步骤）。
> 本手册只写「已经落地了什么、怎么用、怎么验、红线在哪」。

---

## 1. 落地清单（按阶段）

### P0 离线确定性底座与并行评测

| 文件 | 作用 |
|:---|:---|
| `backend/solver_v2/rsi/offline_config.py` | `OfflineConfig`：workers / deterministic / max_rss_gb / data_dir / gpu / 预算，全部支持 `RSI_OFFLINE_*` 环境变量 |
| `backend/solver_v2/rsi/parallel_eval.py` | `ParallelEvaluator`：`spawn` 进程池、worker 预热、按 `case_id` 排序聚合、单 case 崩溃/超时记无效 |
| `backend/solver_v2/engine/step_budget.py` | 新增 `deterministic` / `wall_factor` / `wall_limit_s` / `hard_deadline`：离线模式下挂钟放宽 10×，仅作防死锁保险 |
| `backend/solver_v2/engine/construct.py` | `solve_v2_construct` 在确定性模式下用步数主导，挂钟只兜底；新增 `block_policy_fn` 钩子透传 |
| `backend/solver_v2/rsi/case_synth.py` | 从 `curriculum.py` 拆出的确定性合成考题生成器（腾出行数并复用） |
| `backend/solver_v2/rsi/curriculum.py` | 评测器新增 `deterministic` / `wall_factor` 透传；策略先验 `policy_id` 自动挂载 |

**确定性口径**：`FitnessScore` 全部字段在 `workers=1` 与 `workers=N` 下逐字段一致；
`runtime_s` 在离线模式恒为 `0.0`（真实墙钟另存 `wall_runtime_s` 供诊断），因此聚合结果与进程调度顺序无关。

### P1 多核进化引擎 + 7×24 无人值守

| 文件 | 作用 |
|:---|:---|
| `rsi/genome_codec.py` | 基因组 ↔ `[0,1]^26` 连续向量（11 权重对数尺度 + 4 数值超参 + 3 布尔 + 3 组槽位 one-hot/argmax） |
| `rsi/cmaes.py` | 纯 NumPy `(μ/μ_w, λ)`-CMA-ES：CSA 步长、秩-μ 协方差、边界裁剪、状态可序列化断点续跑 |
| `rsi/gates.py` | 统一门禁口径：`gate_passed()` + `scalarize_fitness()`（与 `sort_key` 严格同序） |
| `rsi/tuner_cmaes.py` | CMA-ES 策略混入：每代 λ 个体并行评 dev，仅当代最优走 val/frozen |
| `rsi/tuner.py` | `tune_niche(..., strategy="random"|"cmaes")`，保留原 (1+λ) 行为 |
| `rsi/gp_blocks.py` | 策略积木 DSL：评分表达式树（6 终端 + 6 算子）+ LNS 原语链（gap_fill/x_slice/z_cut/evict_elastic/dual_sweep），生成 `evolved_score_state` / `evolved_lns_step` |
| `rsi/gp_evolver.py` | 锦标赛选择 + 子树/算子链交叉变异 + 膨胀控制 → AST → 子进程沙盒 → 冠军走 `CodeEvolver.evaluate_and_submit` 三门禁 |
| `rsi/daemon.py` | 7×24 调度：加权轮转（gap×停滞）→ 挖题 → CMA-ES → GP → 自博弈；心跳、断点续跑、SIGINT/SIGTERM、日志轮转、内存/磁盘水位、周期旗舰审计 |
| `scripts/rsi_offline_cli.py` | `cmaes` / `gp-evolve` / `daemon start|status|stop` / `profile` |
| `scripts/rsi_daemon.sh` | systemd 前台包装脚本（固定根目录 + venv + 环境变量） |

### P2 CPU 自博弈 + Policy-Value 网络闭环

| 文件 | 作用 |
|:---|:---|
| `rsi/features_v2.py` | 状态 68 维（10 base + 12×4 高度图 + 6 EMS 直方图 + 4 剩余结构）；动作 16 维/候选块 |
| `rsi/selfplay.py` | 多进程教师：温度采样探索、逐步记录（状态/候选/教师选择/终局利用率）→ `selfplay/gen_*/<niche>/*.npz` 分片 |
| `rsi/nn_infer.py` | 纯 NumPy 推理：npz + SHA-256 校验；`as_policy_hook()` / `as_value_hook()`；单次 < 0.3ms |
| `rsi/pruner_models.py` | `load_pruner_from_dict` 识别 `pv_net_v3`；钩子加载走 NumPy 推理 |
| `rsi/distiller.py` | 门禁绑定对象扩展为 `(value_pruner_id, policy_id)`（`bind_field` 参数，默认向后兼容） |
| `rsi/selfplay_loop.py` | 闭环编排：采样 → （有 GPU）子进程训练 → 导出 → 三门禁 → 晋升；无 torch/CUDA 自动降级 |
| `training/rsi_torch/{model,dataset,train,export}.py` | PyTorch 训练端：AMP、早停、代际回放、npz+json（含 SHA-256）导出 |
| `training/requirements-train.txt` | 训练端依赖（生产端严禁安装） |

**生产路径红线**：`backend/solver_v2/rsi/**`、`backend/solver_v2/engine/**`、`backend/api/**`、`backend/server.py`
一律禁止 `import torch`（`tests/test_production_path_guard.py` 断言）。

### P3a 热路径加速（Rust + PyO3）

| 文件 | 作用 |
|:---|:---|
| `native/aicivs_core/` | PyO3 扩展：`ems_place`（6 面切分 + 增量去包含剪枝 + 上限截断），f64 逐位等价 |
| `backend/solver_v2/engine/_accel/__init__.py` | `AICIVS_ACCEL=auto|off` 选择器；导入失败自动回退纯 Python |
| `backend/solver_v2/engine/ems.py` | `EMSSet.place` 分派加速核，`_place_py` 保留为对照基准 |
| `scripts/rsi_profile.py` | cProfile Top-N + 加速后端自检（先剖析后加速） |
| `native/build.sh` | 一键编译（cargo/maturin 检查 + 加速生效自检） |

**实测剖析结论（i7 级 CPU，14-SKU-1845 旗舰题，86.23% / 0 违规 / 16182 步 / 35.4s）**：

| 热点 | 累计耗时 | 占比 | 是否可动 |
|:---|:---|:---|:---|
| `constraints.validate_plan_hard_constraints`（41 次） | 18.2s | 51% | ❌ 宪法冻结，禁止优化 |
| `construct.greedy_rollout` → `try_commit_block`（19718 次） | 13.9s | 39% | ✅ 进化主干，可加速 |
| `id_beam.run_id_beam_search` | 10.5s | 30% | ✅ 进化主干，可加速 |
| 其中 `builtins.any`（248,379 次邻域扫描） | 10.2s | 29% | ✅ `try_commit_block` 内部 |
| `EMSSet.place` | 未进 Top-12 | <2% | —— 当前 Rust 核覆盖面 |

因此：**Rust `ems_place` 只是第一块地基**，其真实收益以 `test_accel_parity` 通过后的 A/B 剖析为准；
下一步最高性价比是把 `try_commit_block` 的邻域扫描（`_chk`/`_query`）按 `commit_core` 端口化，
但**必须**满足：接口不变 + `frozen_v2`/旗舰 5 题的方案 SHA-256 完全一致（否则视为改变决策，禁止合入）。
宪法层验证器调用次数（每解 41 次）属**冻结区**，不得通过减少调用次数来“加速”。

### P3b 双机签名 Bundle（SSH/rsync）

| 文件 | 作用 |
|:---|:---|
| `rsi/sync_bundle.py` | `export_bundle`（快照+算子+模型+账本增量 → manifest + HMAC-SHA256）、`verify_bundle`（常量时间验签/逐文件哈希/路径穿越/多余文件/宪法/引擎指纹） |
| `rsi/bundle_import.py` | 导入流水线：验签 → 宪法一致 → 引擎指纹不一致只入库 → 算子 AST 复审 → **本地重跑三道门禁** → 快照不覆盖合并 → 原子激活 |
| `rsi/ledger_incremental.py` | 账本增量导出/幂等回灌（`generations` / `hard_cases` → JSONL） |
| `scripts/rsi_sync.py` | `export` / `verify` / `import [--activate]` / `push` / `pull`（rsync over SSH） |

---

## 2. 环境变量

| 变量 | 默认 | 说明 |
|:---|:---|:---|
| `RSI_OFFLINE_WORKERS` | `0`（= CPU-2） | 并行评测进程数，12 线程机默认 10 |
| `RSI_OFFLINE_DETERMINISTIC` | `1` | 离线确定性模式（挂钟放宽 10×，`runtime_s` 归零） |
| `RSI_OFFLINE_MAX_STEPS` | `12000` | 单用例步数预算 |
| `RSI_OFFLINE_BUDGET_S` | `2.5` | 单用例软挂钟预算（确定性模式会再 ×10） |
| `RSI_OFFLINE_MAX_RSS_GB` | `0`（关闭） | daemon 内存水位，超限跳过重活周期 |
| `RSI_OFFLINE_GPU` | `0` | 是否允许 daemon 触发 CUDA 训练 |
| `RSI_DATA_DIR` | `data/rsi` | 快照/算子/模型/账本/心跳根目录 |
| `RSI_SYNC_KEY` / `RSI_SYNC_KEY_FILE` | 无 | Bundle HMAC 密钥（≥16 字符），两端必须一致 |
| `AICIVS_ACCEL` | `auto` | `off` 强制纯 Python（用于对照与排障） |

---

## 3. 常用命令

```bash
# 状态与体检
python scripts/rsi_cli.py status
python scripts/rsi_cli.py flagship-audit

# CMA-ES 参数进化（单场景 / 全场景）
python scripts/rsi_cli.py offline cmaes --niche door_thin_seal --generations 30 --population 10
python scripts/rsi_cli.py offline cmaes --niche all --generations 10

# GP 策略积木进化（scorer / lns）
python scripts/rsi_cli.py offline gp-evolve --niche dense_thin_panel --kind scorer --generations 3 --population 6
python scripts/rsi_cli.py offline gp-evolve --niche multistop_lifo --kind lns

# 7×24 挂机
python scripts/rsi_cli.py offline daemon start --cycles 0 --sleep 30
python scripts/rsi_cli.py offline daemon status
python scripts/rsi_cli.py offline daemon stop
bash scripts/rsi_daemon.sh            # systemd 用这个

# 策略先验 A/B 验收（同预算对比开/关 policy_id 的利用率与步数）
python scripts/rsi_cli.py offline ab-policy --niche dense_thin_panel --model pv_net_v3_gen12 --cases 3

# 热路径剖析
python scripts/rsi_cli.py offline profile --top 25

# 双机同步（PC）
python scripts/rsi_sync.py export --out data/rsi/bundles
python scripts/rsi_sync.py push --remote aicivs-mac:~/3D-AICIVS/data/rsi/bundles/

# 双机同步（Mac 拉取 + 本地门禁 + 激活）
python scripts/rsi_sync.py pull --remote aicivs-pc:~/aicivs/data/rsi/bundles/ --activate
python scripts/rsi_sync.py verify data/rsi/bundles/<bundle_id>
python scripts/rsi_sync.py import data/rsi/bundles/<bundle_id> --activate
```

---

## 4. 验收自检（对应 plan 的每阶段口径）

| 阶段 | 验收口径 | 自检方式 |
|:---|:---|:---|
| P0 | `workers=1` 与 `workers=10` 三套件 `FitnessScore` 逐字段一致；吞吐倍数随物理核数走（实测 6C/12T = **4.7×**，16 任务） | `pytest tests/test_rsi_parallel_determinism.py`；吞吐见 `WSL2_DEPLOY.md §9` |
| P1 | CMA-ES 30 代内 dev 涨分且三门禁通过；GP 至少 1 个算子晋升；daemon ≥12h 可续跑 | `pytest tests/test_rsi_cmaes_gp.py tests/test_rsi_daemon.py`；长跑看 `data/rsi/daemon/state.json` |
| P2 | 至少一代 `pv_net_v3` 通过三门禁；先验开启后同预算利用率不降或步数 −20%；NumPy 与 Torch 误差 < 1e-5 | `pytest tests/test_rsi_selfplay_nn_infer.py tests/test_rsi_torch_parity.py`；晋升看 `daemon`/`selfplay_loop` 战报；A/B 用 `offline ab-policy`（`acceptance_ok` 为真即达标） |
| P3a | 加速开/关方案 SHA-256 完全一致；加速提速以剖析为准 | `pytest tests/test_accel_parity.py`；`pytest -q -k accel` 在装好 Rust 后不再 skip |
| P3b | PC 导出 → Mac 导入全流程通过；篡改/宪法不一致必被拒；导入后偏差 ≤0.3% | `pytest tests/test_rsi_sync_bundle.py` |

---

## 5. 安全红线（与 AGENTS.md 一致，不得绕过）

1. **宪法四件套不可改**：`constraints.py`、`bounds.py`、`independent_validator.py`、`frozen_v2_suite.json(.sha256)`。
   导出/导入/进化前都会 `verify_constitution_integrity()`；Bundle 导入时宪法指纹不一致直接拒收。
2. **跨机导入必须本地复跑门禁**：`import --no-gate` 仅用于排障，且会让 `gates.reason = GATES_SKIPPED(dangerous)`；
   正常流程请用默认（带门禁）。
3. **算子先 AST 后落盘**：Bundle 里的算子先写 `data/rsi/bundles/staging/`，过 AST + 三门禁后才
   `register_operator_code` 到正式算子目录。
4. **未通过门禁不降级**：某场景门禁失败时该场景保持本地冠军，只有通过的场景才并入合并快照。
5. **`data/rsi/**` 不做整目录 rsync**：跨机只传 `bundles/`，否则绕开门禁。
6. **生产端不装 torch**：训练依赖只在 `training/`，由 `test_rsi_production_path_guard` 断言。

---

## 6. 目录一览（运行态）

```
data/rsi/
├── active_champion.json          # 当前激活战队（原子切换）
├── snapshots/                    # 不可变快照
├── operators/{block,scorer,lns}/ # 通过 AST+门禁的进化算子
├── models/                       # value_pruner / pv_net_v3 (.npz + .json)
├── selfplay/gen_XXXX/<niche>/    # 自博弈分片（gitignored）
├── gp/                           # GP 冠军源码与战报（gitignored）
├── bundles/                      # 签名 Bundle / staging / incoming（gitignored）
├── daemon/                       # state.json 心跳 + daemon.log + stop.flag（gitignored）
└── rsi_ledger.db                 # 账本
```

---

## 7. 回归基线状态（2026-12 本次改动验收）

本次改动后全量 `pytest tests -q`：**906 passed, 2 skipped, 33 failed**。
其中新增的 RSI 相关 49 项全部通过（`pytest tests/test_rsi_*.py tests/test_accel_parity.py tests/test_production_path_guard.py`），
2 个 skip 是 Rust 加速核尚未在 Mac 上编译（`test_accel_parity.py`，在 WSL2 编译后自动转绿）。

**33 个 failed 全部为改动前既有红灯**，证据与归属：

1. **与本次改动零交集的路径**：失败用例只依赖 `src/unified_pipeline/*`（已废弃遗留包）、
   冻结老单体 `UnifiedSolver`+`IndependentGlobalValidator`、或直接检查 `index.html`/前端产物；
   经逐文件 import 分析，**没有任何一个失败用例导入** `engine.construct` / `engine.ems` /
   `engine.id_beam` / `engine.step_budget` / `rsi.*`。
2. **HEAD 复现**：用 `git worktree add .head_check HEAD`（提交 `bde1200`，不含任何本次改动）
   复跑代表用例，`test_benchmark_01_standard_14_sku_cleanroom`、`test_door_lockout_violation`
   等**同样失败**，失败信息一致（如 "physics validation failed: 36 violations"）。
3. **EMS 重构逐位等价**：把 HEAD 版 `ems.py` 与当前 `_place_py` 在 60 组随机空间/盒子/阈值上做
   A/B 对照，**0 处不一致**。
4. **行为无关性**：`construct.py` / `id_beam.py` 的新逻辑仅在传入 `exec_budget`（或 `block_policy_fn`）
   时生效；生产路径 `engine/adapter.py`、`solver/*` 均不传入，故对老链路完全惰性。

失败归类（供后续单独修）：

| 类别 | 数量 | 例子 |
|:---|:---|:---|
| 前端 / `index.html` 契约 | 7 | `test_wave_c1_contract`、`test_sprint3_arch`、`test_sprint2_core_modules` |
| 遗留 `src/unified_pipeline` 求解链 | 12 | `test_universal_pipeline_regression`、`test_universal_multicondition_suite`、`test_random_constraint_stress_suite` |
| 冻结老单体 `UnifiedSolver` + 独立校验器 | 10 | `test_production_manifest`、`test_safety_verification`、`test_opt04_*`、`test_validator_agent` |
| 历史原型 / 评分基线快照过期 | 4 | `test_block_slab_prototype`、`test_plan_score_baseline`、`test_residual_quality`、`test_stack_search` |

> 结论：RSI 进化主干（`engine/` 进化区 + `rsi/`）与本次 P0–P3 交付**不引入新红灯**；
> 上述历史红灯与本方案的宪法层（`constraints`/`bounds`/`independent_validator`）状态有关，
> 属于另一条独立的修复任务，未在本方案范围内改动（宪法层禁止随意修改）。

---

## 8. Admin 后台「练功房测试驱动器」（实时可见）

> 解决"测试在 WSL2/Mac 上跑、人在别处看不到过程"的问题：所有测试进度与结果直接进运营后台。

### 8.1 面板位置

`admin.html` → 左侧「算法进化舱」→ 顶部新增 **练功房测试驱动器（实时）** 卡片：

| 区域 | 内容 |
|:---|:---|
| 状态行 | 运行中/空闲 + 当前阶段（如 `cmaes CMA-ES 进化 1/7`）+ 已运行秒数 |
| 进度条 | 阶段级 + 阶段内百分比（CMA-ES 每代、GP 每代都会推进） |
| 实时控制台 | 最近 24 行输出（含 `gen2: dev=87.22% sigma=0.168` 这类关键行），每 2.5 秒自动刷新 |
| 按钮 | 冒烟（约 5 分钟）/ 标准（约 20 分钟）/ 全量（约 1 小时）/ **停止测试** |
| 历史表 | Run ID、profile、PASS/FAIL/SKIP、耗时、**HTML 报告**（新窗口打开）、**详情**（阶段表 + 日志） |

### 8.2 两种运行位置（关键）

| 场景 | 配置 | 说明 |
|:---|:---|:---|
| **测试跑在 WSL2 练功房，Mac 后台看**（推荐） | 启动后台时带 `RSI_TEST_TARGET=ssh` | 后台用 ssh 在 WSL2 执行 driver，实时回显；跑完自动 rsync 把报告拉回 Mac |
| 测试就跑在后台所在机器 | 默认（`RSI_TEST_TARGET=local`） | 无需 ssh，适合直接在练功房机器上开后台 |

相关环境变量：

```bash
RSI_TEST_TARGET=ssh                        # local | ssh
RSI_TEST_SSH_HOST=anthony_wlsuser@192.168.5.13
RSI_TEST_SSH_PORT=2222
RSI_TEST_SSH_DEST=~/aicivs
```

启动示例（Mac 上后台指向 WSL2）：

```bash
cd ~/Desktop/3D-AICIVS/3D-AICIVS
RSI_TEST_TARGET=ssh python3 backend/server.py 8080
# 浏览器打开 http://localhost:8080/admin.html → 算法进化舱
```

### 8.3 后端接口（供二次开发/自动化）

| 方法 | 路径 | 说明 |
|:---|:---|:---|
| GET | `/api/v1/admin/rsi/tests` | 实时状态 `active` + 历史 `runs` |
| POST | `/api/v1/admin/rsi/tests/run` | body `{profile, skip, max_steps, niche}` → 202；重复启动 409 |
| POST | `/api/v1/admin/rsi/tests/stop` | 优雅停止 |
| GET | `/api/v1/admin/rsi/tests/<run_id>` | 单次详情（阶段指标 + 控制台尾部） |
| GET | `/api/v1/admin/rsi/tests/<run_id>/report.html` | 自包含 HTML 报告 |

> 报告同时落盘到 `data/rsi/reports/<run_id>/`（`summary.json` / `report.html` / `console.log` / `events.jsonl`），
> ssh 模式会在跑完后自动 rsync 回后台所在机器，断网也能回看。

---

## 9. Admin 后台「练功房实时性能」（CPU / GPU / 内存 / 磁盘）

### 9.1 面板能力

算法进化舱顶部新增 **「练功房实时性能」** 卡片，**2.5 秒自动刷新**（服务端 2 秒 TTL 缓存 + ssh 复用）：

| 指标 | 说明 |
|:---|:---|
| CPU 总利用率 + **每核小柱状图** | 12 核逐核负载，一眼看出是否有进程在吃满单核 |
| 内存占用 | 已用/总量 GB + 百分比（如 `0.7 / 31.3 GB · 2.3%`） |
| GPU 利用率 + 显存 + 温度 + 功耗 | 走 `/usr/lib/wsl/lib/nvidia-smi`，WSL2 直通显卡 |
| 磁盘水位 | 可用/总量 GB + 已用百分比 |
| load average / 进程数 | 判断是否被压满 |
| 迷你折线图 | 最近 100 秒 CPU / GPU 走势（蓝=CPU，绿=GPU） |
| RSI 运行态 | daemon 周期与状态、快照数、算子数、报告数、最近一次测试结果 |

### 9.2 数据来源与开销

- `RSI_TEST_TARGET=ssh`（默认）：后台 ssh 到练功房执行 `scripts/rsi_perf_probe.py --json`，
  单次约 80–150ms，2 秒缓存 → 对练功房几乎零打扰；
- `RSI_TEST_TARGET=local`：直接在本机采样。
- 也可脱离后台单独观察（NDJSON 流）：

```bash
# 在 Mac 上盯 WSL2
ssh -p 2222 anthony_wlsuser@192.168.5.13 'cd ~/aicivs && .venv/bin/python scripts/rsi_perf_probe.py --watch --interval 2'
# 本机
python scripts/rsi_perf_probe.py --watch
```

### 9.3 接口

| 方法 | 路径 | 说明 |
|:---|:---|:---|
| GET | `/api/v1/admin/rsi/perf` | `{"perf": {ok, source, label, sampled_at, metrics:{cpu,mem,gpu,disk,procs,rsi}}}` |

### 9.4 实测样例（你的机器，2026-12-09）

```json
{"source":"wsl2","label":"WSL2 练功房（anthony_wlsuser@192.168.5.13:2222）",
 "metrics":{"host":"DESKTOP-ASJ71IA",
   "cpu":{"total_pct":0.0,"cores":[0,0,0,0,0,0,0,0,0,0,0,0],"count":12,"load":[0.0,0.0,0.26]},
   "mem":{"total_gb":31.31,"used_gb":0.72,"used_pct":2.3},
   "gpu":{"name":"NVIDIA GeForce RTX 3070 Ti","util_pct":2.0,"mem_used_mb":1445.0,
          "mem_total_mb":8192.0,"temp_c":47.0,"power_w":72.32},
   "disk":{"free_gb":951.6,"total_gb":1006.9,"used_pct":0.4},
   "procs":28,
   "rsi":{"daemon":{"cycle":3,"status":"finished"},"reports":2,"snapshots":3}}}
```

> `mem_used_mb=1445`（约 1.4GB）是 WSL2 为 GPU 直通预留的固定开销，不是训练占用。

---

## 10. 验收补齐记录（2026-12-09 夜，真机复跑）

| plan 验收项 | 本轮结果 | 证据 |
|:---|:---|:---|
| P0：dev/val/frozen_v2 **三套件**在 1 vs 10 进程逐字段一致 | ✅ **identical=True**（10 案例 3 套件，50.87s） | `rsi_test_driver --profile standard --skip cmaes,gp,daemon,throughput` → `determinism-full` 阶段 |
| P2：至少一代 `pv_net_v3` 通过三门禁晋升 | ✅ **`multistop_lifo` PROMOTED**（dev +1.55%、val +0.03%、frozen 0.00%，快照 `snap_gen5_multis_20261209131327`） | `selfplay_loop` 跨 6 场景联合采样 **741 条样本** → CUDA 训练 15 epoch → 导出 → 三门禁 |
| P2：先验开启后同预算利用率不降 / 步数 −20% | ✅ **78.54% → 79.60%（+1.06%）**，步数 −1.23%，0 违规，`acceptance_ok=true` | `rsi_cli.py offline ab-policy --niche multistop_lifo --model pv_net_v3_last --cases 3 --max-steps 12000` |
| P2：NumPy 与 PyTorch 推理误差 < 1e-5 | ✅ | `tests/test_rsi_torch_parity.py`（Mac + lab 均通过） |
| P3b：PC 导出 → Mac 导入全流程 | ✅ **双向**验证：Mac Gen-7→lab（4 场景过门禁、70 代/37 错题回灌、激活 `snap_import_gen4_*`）；lab Gen-4→Mac 临时副本（5 场景过门禁、77 代/42 错题、激活 `snap_import_gen1_*`） | `rsi_sync.py export/pull/import`（端口参数已修正为 2222） |
| P1：CMA-ES **30 代内**涨分 | ⏳ 运行中（`--generations 30 --population 8`，fragile_top_cap） | `/tmp/cmaes30.log` |
| P1：daemon 连续 ≥12h | ⏳ 待启动（systemd 常驻，夜间跑） | 心跳 `data/rsi/daemon/state.json` |
| P3a：单题提速 ≥3× | ❌ 不成立且**不建议**追：实测 A/B **0.984×**（Rust↔Python 结果一致，但 `EMSSet.place` 占比 <2%）；51% 耗时在宪法冻结的 `validate_plan_hard_constraints`，39% 在 `try_commit_block` 邻域扫描 | `rsi_profile.py --accel-ab` |
| P1：evolver 基线 / 挖题并行 | ✅ 已补齐（两处均改走 `ParallelEvaluator`） | `evolver.py::_baseline_suites`、`curriculum.mine_adversarial_cases` |

### 10.1 本轮修掉的 3 个真 bug

1. **AMP fp16 溢出**：`masked_fill(mask<=0, -1e9)` 在 `autocast` 下抛 `value cannot be converted to type at::Half without overflow` → 改用 `torch.finfo(dtype).min`。
2. **策略先验被启发式序淹没**：新网络 logit 极差仅 0.041，而启发式序间距 1.0，`beta=1.0` 下重排恒为 no-op（dev_delta=0.0）→ 改为**批内标准化后再乘 beta**（默认 1.5），先验才真正生效。
3. **`ab-policy` 对照错误**：晋升后 base 基因组已绑定 policy，导致"开 vs 开"（delta 恒 0）→ 改为显式清空 policy 作为 off 组。

### 10.2 环境侧变更

- WSL2 装好 **torch 2.5.1+cu121**，`torch.cuda.is_available()=True`（RTX 3070 Ti）；
- `rsi_sync.py` 新增 `--port`（此前 rsync 走 22 端口导致跨机拉取超时）；
- `scripts/rsi_test_driver.py` 按 ≤350 行铁律拆出 `rsi_test_stages.py`。

---

## 11. 训练工作台（实时遥测，彻底告别黑盒）

### 11.1 面板位置

`admin.html` → 算法进化舱 → **顶部第一张卡片「训练工作台（实时遥测）」**，每 2 秒自动刷新：

| 区域 | 内容 |
|:---|:---|
| 状态徽章 | 运行中 / 空闲 / **遥测延迟 Ns**（心跳超过 20s 未更新会自动变黄提示） |
| 标题行 | `周期 22 · CMA-ES 参数进化 · door_thin_seal` + 阶段内消息（σ、epoch、个体进度） |
| 大进度条 | 整周期百分比（阶段权重：挖题 0–15%、CMA-ES 15–40%、GP 40–62%、自博弈 62–80%、训练 80–93%、门禁 93–98%、审计 98–100%） |
| 阶段胶囊 | 挖题 › CMA-ES › GP › 自博弈 › 训练 › 门禁 › 审计 —— 已完成变绿、当前高亮 |
| 训练进度 | `训练中 3/6 epoch · cuda · 样本 151` / `已完成 …` |
| 验证指标 | `val_loss 390.51 · acc 17.4%` |
| 双折线 | val_loss（橙）与 policy_acc（蓝），按 epoch 更新 |
| 最近晋升 | 最近 8 次晋升的场景 / 变异类型 / Δutil / 时间 |

### 11.2 遥测从哪来（不是查库猜的）

| 写入方 | 心跳文件 | 触发时机 |
|:---|:---|:---|
| `rsi/daemon.py` | `data/rsi/daemon/live.json` | 每个阶段开始；CMA-ES/GP 每代；GP **每个个体**；自博弈**每道题**；周期结束 |
| `rsi/selfplay_loop.py` | 同上 | 训练启动、每个 epoch 轮询进度、门禁开始 |
| `training/rsi_torch/train.py` | `data/rsi/reports/train_progress.json` | 训练开始、每个 epoch、结束（含 history） |

接口：

| 方法 | 路径 | 说明 |
|:---|:---|:---|
| GET | `/api/v1/admin/rsi/live` | `{live, train, recent_promotions, generation_num}` |
| GET | `/api/v1/admin/rsi/dashboard` | 已合并 `live` / `train` / `recent_promotions`，供增量刷新使用 |

### 11.3 实测样例

```
[11:10:35] cycle=22 mine        0.0%
[11:10:43] cycle=22 cmaes      15.0%
[11:11:27] cycle=22 gp         40.0%  (每完成一个个体推进一次)
[11:12:03] cycle=22 train      80.0%  msg=训练启动
[11:12:07] cycle=22 cycle_done 100.0%

train_progress.json: {"status":"done","epoch":3,"epochs":6,"device":"cuda",
                      "samples":151,"val_loss":390.51,"policy_acc":0.174}
```

### 11.4 与「增量渲染」架构的整合

本次改动期间 `rsiView.js` 已被另一处重构为 `buildSections()` + 分段 `update()`（避免整页重绘）。
工作台按该架构接入：新增 `rsi-live-slot` 段 + 独立渲染模块 `frontend/src/admin/rsiLiveSection.js`，
由 `app.js` 的 `liveTick()` 统一轮询 `/rsi/dashboard` 并增量替换，**不再额外开第二个轮询器**，
因此不会出现"两个定时器互相打架"或页面闪烁。

---

## 12. 训练工作台视觉改造（Bento / 弥散极光玻璃拟态）

### 12.1 技术栈说明（重要）

本仓库运营后台是**原生 JS + 手写 CSS（无构建链，`admin.html` 直接 `<script>` 引入）**。
为了让改造**零依赖、刷新即生效**，工作台按同一套设计规范用原生实现，而不是引入
React + TS + Tailwind（那会要求新增 bundler、改写 `admin.html` 的加载方式，风险远大于收益）。

| 设计规范要求 | 本项目落地 |
|:---|:---|
| 弥散极光背景（blur 80px / 18s 呼吸） | `workbench.css` `.rsi-wb__aurora` + `@keyframes wbDrift`，青蓝/薄荷/暖杏三团 |
| 玻璃拟态白卡（blur16 / 1px 白描边 / 4px 弥散阴影） | `.wb-card`，`backdrop-filter: blur(16px)` |
| 高亮渐变主推卡 | `.wb-card--accent` `linear-gradient(135deg,#60A5FA,#2563EB)` |
| 24px 圆角 / 全圆角胶囊 | `.wb-card{border-radius:24px}`、`.wb-pill / .rsi-wb__tab{border-radius:999px}` |
| 双色大标题 | `.rsi-wb__title`（`OptiBox` 600 + `workbench` 300 浅灰） |
| 超大 Hero 数字 + 单位 | `.wb-hero__kpi` 68px + `small` 16px `/100` |
| 右上 28px 实心黑圆箭头 | `.rsi-wb__chipbtn`（accent 卡自动反白） |
| 6 张微图各具特色 | `rsiMicroViz.js`：节点进度线 / 均衡器柱 / 圆点月相 / Optimal 胶囊 / 正弦波 / 拱形脉冲 |
| 半圆刻度盘 | `gauge()`：40 根放射刻度 + 渐变进度弧 + 圆点轴心指针 |
| 悬浮短横线区间图 | `dashRange()`：等距虚线网格 + 深色短横线 + 白色气泡（含环比） |
| 4 张 3:4 视觉卡 | `.wb-sol` + 4 套沉浸渐变（翠绿/洋红/深海/琥珀）与点阵/面积/等高线微图 |
| 悬停上浮 + 箭头位移 | `.wb-card:hover{translateY(-2px)}` + `.rsi-wb__chipbtn:hover svg{translate(2px,-2px)}` |
| 数值平滑变化 | 变更检测 + `.is-changed` 脉冲动画（避免整块重绘的硬跳变） |
| 详情抽屉 | 毛玻璃右侧抽屉（`data-wb-open` 任意卡片 / More 触发） |
| Tab / 胶囊 / 时间范围联动 | 纯前端状态（`state.tab/pill/range`），切换即时重算，不等轮询 |

三个新文件：`frontend/src/admin/workbench.css`（设计系统）、`rsiMicroViz.js`（微图 SVG）、
`rsiWorkbench.js`（Bento 布局 + 交互 + 抽屉），由 `admin.html` 直接引入。

### 12.2 指标映射（全部来自真实遥测，非模拟数据）

| 位置 | 展示项 | 数据来源 |
|:---|:---|:---|
| Hero 大数 + 刻度盘 | 综合装载指数（战队平均装载率） | `dashboard.avg_utilization_pct` |
| Hero 状态行 | `+N% vs 历史守门员` | `elites[].delta_vs_legacy` 均值 |
| Hero 胶囊 | 全部 / 高性能组 ≥90% / 待提升组 <85% | 按 `elites[].avg_utilization_pct` 过滤重算 |
| Bento 1（蓝卡） | 平均装载率 + 节点进度 | 同上 |
| Bento 2 | 距紧上界差距 + 均衡器柱 | `avg_gap_to_ub_pct` / 各场景 gap |
| Bento 3 | 已评测特种兵 N/6 + 圆点 | `elites[]` 中有 fitness 的数量 |
| Bento 4 | 刚性履行 + Optimal 胶囊 | `elites[].avg_rigid_pct` 均值（≥99% 显示 Optimal） |
| Bento 5 | 本周期训练 epoch + 波形 | `train.epoch/epochs/device/samples` |
| Bento 6 | 累计晋升 + 拱形脉冲 | `recent_promotions.length` |
| 左下趋势图 | 按代际 dev 利用率（10/25/50 代切换） | `generations[].dev_util` |
| 右下方案库 | Top 4 场景（利用率/代数/算子类型） | `elites[]` 按利用率排序 |
| 顶部实时条 | 周期 / 阶段 / 整周期进度 / 阶段消息 | `live.*`（daemon 心跳） |

### 12.3 已知取舍

1. **Tab 的三个视图**目前共用同一数据源：`实时概览` 看全量，`方案探索` 高亮方案库，`历史分析` 加长趋势窗口；
   没有为它们编造不同的假数据。
2. 原「训练工作台」卡片里的 `val_loss / policy_acc` 折线改为 Bento 5 的波形 + 抽屉内数值，
   折线本身保留在抽屉的「训练」小节中（保持信息密度，不铺满画布）。
3. 未引入图表库：所有可视化都是 20~90 行内联 SVG，首屏零额外请求。

---

## 13. 训练配置锁定（2026-12-10 晚，质量优先）

### 13.1 锁定参数（systemd 单元 `/etc/systemd/system/aicivs-rsi.service`）

| 环境变量 | 值 | 作用 |
|:---|:---|:---|
| `RSI_OFFLINE_WORKERS` | 10 | 评测进程并发（12 逻辑核留 2 核给系统） |
| `RSI_OFFLINE_GPU` | 1 | 开启 GPU 训练 |
| `RSI_OFFLINE_MAX_STEPS` | 6000 | 单次评测步数基准（×4 后与下限取大） |
| `RSI_EVAL_STEP_FLOOR` | 20000 | 评测步数下限（历史 48000；A/B 验证利用率不变） |
| `RSI_DAEMON_MINE_COUNT` | 1 | 每周期对抗挖题数 |
| `RSI_DAEMON_CMAES_POP` | 4 | CMA-ES 每代个体数 |
| `RSI_DAEMON_GP_POP` | 2 | GP 每代个体数（4 会把沙盒冠军复核放大到 180s，已回退） |
| `RSI_DAEMON_SELFPLAY_CASES` | 2 | 每周期每场景自博弈题数 |
| `RSI_TRAIN_EVERY_N_CYCLES` | 1 | 每周期都训练（质量优先） |
| `RSI_TRAIN_REPLAY_GENERATIONS` | 20 | 训练回放最近 20 个周期的分片 |
| `RSI_TRAIN_BATCH` / `RSI_TRAIN_EPOCHS` / `RSI_TRAIN_PATIENCE` | 256 / 20 / 4 | 批量训练超参 |

### 13.2 为什么是这套（实测依据）

- 门禁从串行 14 次评测（98s）改为并行 + dev 前置否决，降到 15–50s；
- GP 筛选只看 dev，冠军才跑三套件；
- 步数下限 48000→20000：同一组 dev 题利用率**完全一致**（86.5773%），只省时间；
- 训练样本 55 → 492/周期（9×），GPU 单次 5s → 20–30s；
- 代价：周期中位 116s → 166s（真训练换来的）。

### 13.3 若想换速度优先

```bash
# 每 2 个周期训练一次（周期中位约回到 140s）
sudo sed -i 's/RSI_TRAIN_EVERY_N_CYCLES=1/RSI_TRAIN_EVERY_N_CYCLES=2/' /etc/systemd/system/aicivs-rsi.service
sudo systemctl daemon-reload && sudo systemctl restart aicivs-rsi
```

### 13.4 12h 长跑基线（锁定时刻快照）

| 指标 | 值 |
|:---|:---|
| 周期 | 86 |
| 档案代数 | Gen-19 |
| 累计晋升 | 29 |
| 自博弈分片 | 58 个周期目录 |
| 当次训练 | 5/20 epoch · 492 样本 · acc 24.3% |
| 单周期中位 | 166s → 12h 约 250 周期 |

> 长跑前必须确认 Windows 不睡眠（WSL2 随 Windows 挂起而暂停）：
> ```powershell
> powercfg /change standby-timeout-ac 0
> powercfg /change hibernate-timeout-ac 0
> powercfg /change monitor-timeout-ac 10
> ```

---

## 14. 局域网访问后台（手机 / 平板 / 另一台电脑）

### 14.1 打开方式

Mac 上的 admin 服务默认只监听 `127.0.0.1`。`start_admin.sh` 现已默认打开局域网监听
（`AICIVS_ALLOW_LAN=1`，对应 `backend/server.py` 的 `run_server(host="0.0.0.0")`）。

同一局域网内任意设备访问：

```
http://192.168.5.5:8080/admin.html
```

> Mac 有两块网卡（`en0=192.168.5.5`、`en1=192.168.5.12`），两个地址都能用；
> 若 IP 变了，用 `ipconfig getifaddr en0` 查当前地址。

### 14.2 安全边界

- **仍然必须登录**：未带 JWT 的 API 请求返回 `401`（已实测）；
- 只建议在**可信内网**开启，不要做端口映射到公网；
- 需要回到仅本机访问：
  ```bash
  AICIVS_ALLOW_LAN=0 bash scripts/start_admin.sh 8080
  ```
- macOS 自带防火墙当前为关闭状态（`socketfilterfw --getglobalstate` = disabled），
  因此无需额外放行；若你之后打开了防火墙，需要允许 `python3` 接受入站连接。

### 14.3 数据新鲜度

- 服务内置镜像线程每 **5 秒**从练功房拉一次（`data/rsi_lab_mirror/`）；
- **Mac 睡眠时镜像会停**（页面停在最后一帧，实时条会显示遥测延迟），但 WSL2 里的训练**不受影响**；
- 想让 Mac 也不睡：`caffeinate -s` 或 `caffeinate -dims` 常驻。

### 14.4 从外网访问（可选）

家庭内网之外需要 Tailscale（推荐，零端口暴露）或反向代理 + HTTPS + 强口令。
不要直接把 8080 暴露到公网：管理后台具备启动/停止训练与快照回滚权限。

---

## 15. distill 账本"全是 0.0"的根因（2026-12-11 修复）

### 15.1 现象

`generations` 表里所有 `mutation_type='distill'` 的行都写着 `dev_util=0.0 /
val_util=0.0 / frozen_util=0.0 / rigid_pct=0.0`，看起来像"策略绑定后评测全崩"。

### 15.2 根因

**字段名不匹配**，与评测无关：

| 写入方（distiller） | 读取方（ledger.record_generation） |
|:---|:---|
| `dev_fitness`（FitnessScore 字典） | `entry.get("dev_util")`（浮点）→ 取不到 → `0.0` |

门禁本身一直是好的（同一行的 `metrics_json` 里 `avg_utilization_pct` 是真实值），
只是**账本把结果记成了 0**，所以后台"最近晋升"里 distill 一律显示 Δ=0.00%。

### 15.3 修复

distiller 改为同时写入扁平字段：`dev_util / val_util / frozen_util / rigid_pct /
gap_to_ub / delta_util`。修复后首个周期即恢复正常：

```
door_thin_seal  dev=79.21%  rigid=78.12%  Δ=+0.31%  → PROMOTED
```

### 15.4 附带产出（保留的工具）

- `generations.writer_pid / writer_argv`：任何一行记录都能追溯到写入进程；
- `rsi_cli.py distill --dry-run`：只跑门禁、不写账本、不产生快照；
- `data/rsi/reports/distill_watch.log`：distill 异常时的诊断日志（守护进程 stdout 被日志系统接管，print 不可见）。

> 历史行仍是 0（当时没有存 metrics），无法回填；新行全部正确。
