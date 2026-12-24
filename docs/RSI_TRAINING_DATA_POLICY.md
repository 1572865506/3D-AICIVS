# RSI 训练数据与验收政策

> 本文约束"用什么数据训练"和"凭什么说有效"。围绕一个原则：
> **题库从客户视角来，不从我们的算法能做什么来。**

## 一、数据来源：客户视角虚拟货单

真实脱敏货单不足时，用 [order_factory.py](../backend/solver_v2/rsi/order_factory.py) 生成。
生成单位是**发货方画像**，不是我们的场景分类：

| 画像 | 典型货类 | 混装结构 |
|---|---|---|
| 电商小件 | 小包裹 + 标准纸箱 | 多 SKU、高弹性比例 |
| 快消日化 | 标准纸箱 | 整柜、接近装满 |
| 家电整机 | 竖放易碎电子 + 纸箱 | 中等 SKU、不可压顶 |
| 玻璃板材 | 竖放薄板 | 低 SKU、极薄 |
| 板式家具 | 薄板 + 纸箱 + 托盘 | 中高 SKU |
| 工业设备 | 重型机械 + 超大框 + 纸箱 | 载重受限 |
| 建材型材 | 超长型材 + 重机 | 高密度、超长件 |
| 零售多站补货 | 纸箱 + 托盘 | 多卸货站 |

### 三条硬规矩

1. **不允许按 6 大场景阈值反向定制数据。**
   曾经加过 `NICHE_KNOBS` 定向生成，已删除，并有测试
   `test_no_niche_targeted_generation_api` 守着。
   场景分布是生成结果被分类器判出来的**观测值**，不是生成目标。
2. **物理真实优先于"好装"。**
   - 载重超标时**减数量**，不把货改轻（改轻等于换了货物）；
   - 薄板的薄轴是水平方向（竖放板材的真实形态），不是为了提升利用率而改；
   - 封门缓冲件是小纸箱，不是主货本身。
3. **训练与盲测种子区间互斥且硬校验。**
   训练 `20000~79999`，盲测 `90000~99999`；越界由 `generate_batch(span=...)` 直接抛错。

## 二、题池与训练入口

- 题池落盘：`data/rsi/virtual_orders/train.jsonl` + `manifest.json`（288 道，每场景 48 道）。
  已有池子**一律复用**，不重建——否则题序漂移，历史评测失去可比性。
- 构建/查看：`python scripts/rsi_virtual_pool.py --build` / `--show`
- dev 题池：`GATE_SUITE_LIMITS` 里 dev 从 **4 道扩到 40 道**，来源优先级
  手工套件 → 客户视角虚拟池 → 错题本 → 合成兜底。
- `val` / `frozen_v2` 仍用冻结套件，盲测口径不变。
- 沙盒路径（GP 初筛、代码晋升）是单进程串行跑题，用 `SANDBOX_DEV_LIMIT`（12）控制，
  否则单次评测会被拖到十分钟级。

## 三、场景分类门槛（已校准）

旧门槛下 **47% 的货单落进 `fragile_top_cap`**，MAP-Elites 分档失真。已改为「主导占比」：

| 门槛 | 旧值 | 新值 | 环境变量 |
|---|---|---|---|
| 封门单薄片占比 | 0.12 | 0.20 | `RSI_NICHE_DOOR_THIN` |
| 易碎置顶占比 | 0.10 | 0.30 | `RSI_NICHE_FRAGILE` |
| 落地专用占比 | 0.08 | 0.30 | `RSI_NICHE_FLOOR_ONLY` |
| 高比例薄片 | 0.30 | 0.45 | `RSI_NICHE_DENSE_THIN` |
| 杂货 SKU 数 | 15 | 15 | `RSI_NICHE_HETERO_SKU` |

校准后虚拟池分布：fragile 38% / hetero 32% / dense 9% / door 8% / multistop 7% / general 6%。
全部门槛支持环境变量覆盖，生产可一行回滚。

## 四、冷却逻辑必须感知题池换代

`scheduler_stats.should_skip_phase` 只看"最近 N 次零晋升"。题池换代后，旧题库上得出的
「这个阶段没用」结论必须作废。已实现 **题池 epoch 过滤**：只统计
`virtual_orders/manifest.json` 的 `generated_at` 之后的记录。

> 踩过的坑：题池换成 288 道后没做 epoch 过滤，重启后 CMA-ES 与蒸馏全被 COOLDOWN 跳过，
> 新题池一道题都没被用上。

## 五、验收口径（唯一）

**禁止用"账本晋升数"或"dev 涨分"作为效果表述。**

| 指标 | 用途 | 命令 |
|---|---|---|
| `rsi_virtual_bench.py` 的 `Δutil` / `Δ刚性` | 唯一效果口径 | 见下 |
| 求解成功率、硬违规数 | 底线指标（不得退化） | 同上 |
| 账本晋升数 | 只作过程观测 | — |
| dev 涨分 | 只作过拟合排查 | — |

```bash
# 验收（练功房执行，客户视角考核）
python scripts/rsi_virtual_bench.py --data-dir data/rsi \
  --count 60 --blind --out reports/virtual_bench.json
```

参照基准（2026-12-12 旧训练成果）：Δutil **-0.34（不显著）**，Δ刚性 **+0.96**。
新配置跑满 2 天后，必须在这一口径上出现**显著正增益**才可对外称"有效"。

## 六、工作台

训练工作台「战队与考题」页展示考题目录：总数、场景/画像/瓶颈分布、参数覆盖度、逐题抽样。
数据源与训练实际使用的题池是同一份文件，不允许各显各的。

## 七、发布级 RSI Bundle 与资产解耦规范

### 1. 生产制品与练功房历史资产解耦

离线练功房目录 `data/rsi/` 会持续积累大量中间产物（`snapshots/` 历史快照、`rsi_ledger.db`、`trajectories/`、`virtual_orders/`、`reports/`、未被引用的候选 `models/` 与 `operators/`）。这些资产**严禁直接随镜像或跨机部署打包**。

生产与新机器部署统一使用 [rsi_sync_bundle.py](../scripts/rsi_sync_bundle.py) 生成的「发布级 RSI Bundle」，仅包含当前通过门禁的最小自包含资产集：

| 制品内容 | 说明 |
|---|---|
| `active_champion.json` | 当前通过门禁的激活状态（含 `global_champion` 与 `elites`） |
| `operators/<type>/<id>.py` | 仅打包被 `global_champion` 与 `elites` 精确引用的自定义算子源码 |
| `models/<id>.json` + `.npz` | 仅打包被精确引用的模型元数据与权重；导出时自动清洗跨机绝对路径 `npz_path`，仅保留相对文件名并补齐 `npz_file` 与 `npz_sha256` |
| `budget_calibration.json` | 生产等效步数标定配置（若存在） |
| `routing_overrides.json` | 合并路由组超参数覆盖配置（若存在） |
| `release_manifest.json` | 逐文件 SHA-256、不可变宪法指纹与资产清单 |

> 说明：`scripts/rsi_sync.py` 用于双机练功房与生产机之间的增量 HMAC 签名同步与本地门禁复跑；`scripts/rsi_sync_bundle.py` 用于面向新机器/Docker/制品库的无状态发布级打包与零 `MODEL_NOT_FOUND` 自检。

### 2. 新机器 / Docker 部署一键同步流程

1. **在源机导出发布制品**（推荐 `.tar.gz` 单文件制品）：
   ```bash
   python scripts/rsi_sync_bundle.py export --data-dir data/rsi --out dist/rsi_release.tar.gz --archive
   ```
2. **校验制品完整性**（逐文件 SHA-256、宪法指纹、AST 审计与模型加载预检）：
   ```bash
   python scripts/rsi_sync_bundle.py verify dist/rsi_release.tar.gz
   ```
3. **在新机器 / Docker 构建阶段一键解包导入并自检**（确保零 `MODEL_NOT_FOUND`）：
   ```bash
   python scripts/rsi_sync_bundle.py import dist/rsi_release.tar.gz --data-dir /app/data/rsi
   ```
4. **生产运行时定期或启动前自检**：
   ```bash
   python scripts/rsi_sync_bundle.py check --data-dir /app/data/rsi
   ```
