# DODO.MD — 3D-AICIVS RSI 自进化路线图与战力追踪

> 旧版待办清单已归档至 `docs/_archive_legacy_rules/DODO_v1_legacy.md`。
> 本文档追踪 3D-AICIVS 递归自我提升（RSI）架构的演进阶段与 6 大特种兵战力状态。

---

## 演进里程碑

- [x] **M0**：废除旧 `AGENTS.md` / `DODO.md` 角色枷锁，确立 RSI 架构蓝图
- [x] **M1**：不可变宪法锁、确定性 `ExecutionBudget`、`engine/` 算子热插拔、6 大特种兵 MAP-Elites 底座与快照时间机
- [x] **M2**：对抗找茬出题 + 实战难单脱敏错题本 + 内层 `(1+λ)` 参数自调优 + 外层双模（Carbon CLI / 后台 API）代码进化 + 单多柜全链路接入
- [x] **M3**：慢搜索轨迹总线（含 `feedback.db` 人工样本桥接）与纯 CPU 轻量 `ValuePruner` 蒸馏剪枝闭环
- [x] **M4**：运营后台 `admin.html`「算法进化舱」全功能可视化监控与遥控指挥中心
- [x] **M6**：纯本地算力离线 RSI 化（不再依赖大模型 API）：确定性并行评测内核、纯 NumPy CMA-ES、策略积木 GP、7×24 daemon、CPU 自博弈 + `pv_net_v3` Policy-Value 网络（PyTorch 训练 / NumPy 推理）、Rust(PyO3) EMS 加速核、SSH/rsync 签名 Bundle 双机同步（详见 `docs/offline_lab/README.md` 与 `WSL2_DEPLOY.md`）
- [x] **M5**：内核物理对齐（1mm 支撑容差 + 易碎合法自叠 + 大货量步数自适应）、双层残差 `MLPValuePruner` 三道盲测自动晋升、5 大旗舰实测货单 100% 纯 RSI 超越冻结老单体（`14-SKU` `80.54%` vs `77.91%`，默认关闭 `legacy_guard`），6 大特种兵进化至 `Gen-7`

---

## 常用进化指令

```bash
# 查看 6 大场景特种兵当前战力、较历史守门员净胜分与快照列表
python3 scripts/rsi_cli.py status

# 运行 5 大旗舰基准对决审计（Pure RSI vs 冻结老单体 UnifiedSolver）
python3 scripts/rsi_cli.py flagship-audit

# 自动找茬出题：挖掘高难度合法错题入错题本
python3 scripts/rsi_cli.py mine --count 12

# 内层分钟级超参数自进化
python3 scripts/rsi_cli.py tune --niche all --iters 10

# 外层代码进化（Carbon Agent 原生模式：导出错题包 -> 提交候选算子沙盒闯关）
python3 scripts/rsi_cli.py propose --niche door_thin_seal --op scorer
python3 scripts/rsi_cli.py submit --niche door_thin_seal --op scorer --file path/to/op.py

# 外层代码进化（外部 API 挂机模式，需配置 RSI_LLM_API_KEY）
python3 scripts/rsi_cli.py evolve-api --niche all --op scorer --rounds 3

# 离线慢搜索轨迹采集 + MLP 非线性蒸馏 + 三道盲测自动绑定晋升
python3 scripts/rsi_cli.py distill --cases 1

# 1 秒回滚线上激活特种兵快照
python3 scripts/rsi_cli.py rollback --snapshot <snapshot_id>

# ===== 离线练功房（P0-P3，不依赖任何大模型 API）=====
# 纯 NumPy CMA-ES 参数进化（每代并行评 dev，仅当代最优走 val/frozen 门禁）
python3 scripts/rsi_cli.py offline cmaes --niche door_thin_seal --generations 30

# 策略积木遗传编程（生成算子 -> AST -> 子进程沙盒 -> 三门禁晋升）
python3 scripts/rsi_cli.py offline gp-evolve --niche dense_thin_panel --kind scorer

# 7×24 无人值守挂机（心跳/断点续跑/水位保护，见 WSL2_DEPLOY.md）
python3 scripts/rsi_cli.py offline daemon start --cycles 0
python3 scripts/rsi_cli.py offline daemon status

# 热路径剖析（先剖析后加速）
python3 scripts/rsi_cli.py offline profile --top 25

# 双机签名 Bundle：PC 导出/推送，Mac 拉取 + 本地重跑门禁后激活
python3 scripts/rsi_sync.py export --out data/rsi/bundles
python3 scripts/rsi_sync.py pull --remote aicivs-pc:~/aicivs/data/rsi/bundles/ --activate
```
