# W5 决策提案（待负责人批准）

> 生成日期：2026-12-12；对应 `RSI_EVOLUTION_FIX_PLAN_20261212.md` 的 W5.2 / W5.3。
> 本文只给建议，**不修改** `genome.py`、`AGENTS.md` 或任何冻结套件；批准后才执行。

## 1. W5.2 场景划分消融结论

两轮消融（北极星固定集 60 题）结果一致：

| 轮次 | B 组训练量 | A vs B ΔUtil | 95% CI | 决策 |
|:---|:---|:---|:---|:---|
| 第一轮 | 3 代 / 4 个体 / 每场景 4 题 | -0.10pp | [-1.54, +1.14] | MERGE_OR_GLOBAL |
| 第二轮 | 5 代 / 4 个体 / 每场景 4 题 | -0.26pp | [-1.71, +0.97] | MERGE_OR_GLOBAL |

- A（6 专家）vs C（Gen-0 种子）：-0.24pp，CI [-0.72, +0.12]；
- B（全局冠军）vs C：+0.02pp，CI [-1.16, +1.40]；
- 没有任何画像上 A 显著优于 B；`glass_panel` 上 A 反而更低。
- 结论：**没有证据支持 6 专家优于 1 个全局冠军**；按方案 W5.2，建议采用
  "1 全局冠军 + 少量场景覆盖参数（≤3 个关键权重项），场景从 6 合并为 ≤3"。
- 注意：B 组训练受算力限制（最多 5 代），该结论是"未证明专家更好"，不等于"全局冠军已证明更好"。

## 2. W5.3 阈值校准（A2 待批）

### 2.1 现状问题
- 自然货单（2000 题，种子 30000+）在**当前** `NICHE_THRESHOLDS` 下：
  `fragile_top_cap 43%`（>35%）、`dense_thin_panel 5.5%`、`general_standard 6.3%`（<8%）。
- 代码阈值与 `AGENTS.md` 第二章表格不一致：
  door 0.20 vs 0.12、fragile 0.30 vs 0.10/0.08、dense 0.45 vs 0.30。

### 2.2 推荐阈值（`rsi_threshold_search.py` 在 2000 自然题上搜索）

| 参数 | 当前代码 | 推荐值 |
|:---|:---|:---|
| `door_thin_ratio` | 0.20 | **0.15** |
| `fragile_top_cap` | 0.30 | **0.50** |
| `fragile_floor_only` | 0.30 | **0.50** |
| `dense_thin_ratio` | 0.45 | **0.40** |
| `hetero_sku_count` | 15 | **20** |

预期自然分布（2000 题）：

| 场景 | 占比 |
|:---|:---|
| multistop_lifo | 9.85% |
| door_thin_seal | 8.45% |
| fragile_top_cap | 26.90% |
| dense_thin_panel | 16.35% |
| high_hetero_mixed | 25.35% |
| general_standard | 13.10% |

全部落在 8%~35% 内；`door_thin_ratio` 取 0.12 也可（door 9.35%），更接近 AGENTS 原值。

### 2.3 批准后的执行步骤
1. 修改 `genome.py::NICHE_THRESHOLDS`（只改默认值，保留 env 覆盖）；
2. 同步 `AGENTS.md` 第二章表格，并新增
   `test_niche_thresholds_match_agents_md`（解析表格与常量比对）；
3. 重建 v3 套件（同一批种子重新分桶，确保每场景 ≥30）；
4. 更新 `frozen_v3_suite.json` 的 `.sha256` 与 `constitution.py` 指纹（A1 已登记该文件）；
5. 跑 `tests/test_rsi_*.py` 全量 + 练功房 `rsi_test_driver --profile smoke`；
6. 重启 daemon 并观察北极星与晋升率。

### 2.4 风险
- 阈值变化会重新划分现有 `val_v3/frozen_v3` 题集，可能改变门禁难度与历史对比口径；
- 需要一次性完成套件重建 + SHA/宪法更新，否则门禁会因题量不足或指纹不匹配失败。

## 3. 待批准清单
- [ ] W5.2：是否按"1 全局冠军 + ≤3 场景覆盖、场景合并 ≤3"改造？
- [ ] W5.3/A2：是否采用上表阈值并同步 AGENTS.md？
- [ ] 若两项都批准，是否同意重建 v3 套件并更新 frozen_v3 的 SHA/宪法登记？

---

## 4. 批准与实施记录（2026-12-13）

- 负责人已批准 **W5.2 / A2**，实施内容：
  - `NICHE_THRESHOLDS` 更新为 door 0.15、fragile 0.50/0.50、dense 0.40、hetero 20；
  - `AGENTS.md` 第二章表格同步，并新增 `test_niche_thresholds_match_agents_md`；
  - `val_v3/frozen_v3` 按新阈值重建（每场景 30 题），`frozen_v3` 的 `.sha256` 已更新，
    `constitution.py` 的 A1 指纹自动指向新版本；
  - 新增 `routing.py`：默认 `RSI_ROUTING_MODE=global`，生产路由到单个 `global_champion`，
    6 场景档案保留用于训练与回滚；`RSI_ROUTING_MODE=experts` 可一键回退；
  - 3 个合并路由组：`standard_mixed`（general+hetero）、`fragile_door`（fragile+door）、
    `dense_multi`（dense+multistop）；`routing_overrides.json` 可按组覆盖 ≤3 个
    `SearchHyperParams` 关键项；
  - 练功房已执行 `rsi_set_global_champion.py`，当前全局冠军为 `high_het_code_g83`。
- 回滚方式：`RSI_ROUTING_MODE=experts`；或 `rsi_set_global_champion.py --niche ...` 重设全局冠军。
