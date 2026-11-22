# WSLS 原型交付说明

> 状态：**P1/P2 原型完成，未接入生产**。  
> 目标不是宣称已解决 14-SKU，而是把“柱位模板 + 2–3 SKU 前瞻 + 门禁 + 回溯”链路做成可运行、可测试、可继续扩展的代码。

## 1. 交付内容

```text
backend/solver_v2/solver/stack_search/
├── models.py              # StackTemplate / LayerSpec / TemplateLimits
├── orientations.py        # 从 CargoSKU 生成允许朝向
├── window.py              # 2–3 SKU 窗口
├── template_enumerator.py # 多 base 混合堆叠模板枚举
├── evaluator.py           # 模板评分
├── search_driver.py       # SearchState/ColumnAction + beam/DFS + SolverGate + 居中
├── floor_packer.py        # 2D 自由矩形/Guillotine 柱位排布
├── dynamic_floor.py       # 按自由矩形动态选 base/window/模板
├── lns.py                 # 单柱位移除/替换/重建 LNS
└── service.py             # solve_wsls() opt-in 库入口
```

测试：

```bash
python -m pytest tests/test_stack_search.py -q
# 12 passed
```

原型报告：

```bash
python scripts/run_wsls_prototype.py
```

方案/算法图：

- `docs/STACK_LOOKAHEAD_ALGORITHM.md`
- `docs/assets/stack-lookahead-algorithm.png`

## 2. 已证明的能力

### 2.1 混合堆叠模板

14-SKU 覆盖：

| 组 | 模板 | 跨 SKU | 最大层数 | 最大高度 |
|:---|:---:|:---:|:---:|:---:|
| 门封刚性（02/03/04） | 40 | 28 | 6 | 2.628m |
| 主区刚性（05/08/13） | 40 | 38 | 6 | 1.920m |
| 门封弹性（14/02/03） | 40 | 28 | 6 | 2.662m |

关键点：

- 门封混合模板必须以 SKU-03/04 这类大 footprint 为底；
- 多 base 枚举已实现，避免“只用 SKU-02 当底”导致 0 混合模板。

### 2.2 逐层真实门禁

`SolverGate` 将每个模板层转成 candidate，调用：

```python
UnifiedSolver._check_candidate_validity_with_reason
```

任一层被拒，整根柱位不提交。

### 2.3 柱位搜索与 LNS

- `SearchState/ColumnAction`：记录柱位模板与位置；
- `solve_columns`：beam 搜索；
- `solve_columns_dfs`：节点预算 DFS 回溯；
- `lns_improve_columns`：按柱位移除/替换/重建，验证通过且评分提升才接受；
- `solve_wsls`：库级 opt-in 入口；
- 最终过 `IndependentGlobalValidator` + `DeliveryGate + sequence`。

### 2.4 小柜 A/B（仅骨架验证）

同一个小合成货单：

| 方案 | 放置 | 利用率 | Validator | Gate |
|:---|:---:|:---:|:---:|:---:|
| 当前 UnifiedSolver | 12 | 7.81% | valid | WARN |
| WSLS beam | 8 | 7.03% | valid | REJECT |
| WSLS DFS（整柜居中） | 12 | 7.81% | valid | **PASS** |

解释：

- 这是**极小合成货量**，利用率没有意义；
- 它证明的是：WSLS 可以产出与 baseline 同数量、但门禁结果更好的布局；
- 不能据此声称 WSLS 在 14-SKU 更优。

## 2.5 14-SKU 主区 A/B（负结果）

把严格 A 的主区单独取出（L=8.272m，仅主区 SKU），同一门禁/验证器：

| 方案 | 放置 | 利用率 | Validator | Gate |
|:---|:---:|:---:|:---:|:---:|
| 当前 UnifiedSolver | **702** | **71.64%** | valid | REJECT |
| WSLS（K=3，12 柱） | 72 | 16.38% | valid | REJECT |
| WSLS（K=3，100 柱） | 192 | 41.02% | valid | REJECT |
| WSLS（全部主区 SKU，100 柱） | 192 | 41.02% | valid | REJECT |
| WSLS + 2D Guillotine 地面排布 | 192 | 41.02% | valid | REJECT |
| WSLS 动态窗口/动态模板（小件优先） | 430 | 32.60% | valid | REJECT |
| WSLS 动态窗口（大件先占位） | 319 | 52.73% | valid | REJECT |
| WSLS 两阶段分区 5.5m/2.77m | 281 | 42.37% | valid | REJECT |

结论：

- 不是 `max_columns` 截断；
- 2D 自由矩形排布仍只有 32 根柱位/192 箱；
- 小件优先动态模板 430 箱，但把 SKU-05/06 挤出；
- 大件先占位后 319 箱，SKU-05/06 能装，但小件补缝变差；
- 根因是地面碎片化 + 模板覆盖，不是单一排序能解决；
- 两阶段大/小件分区仍只有 281 箱，说明柱位抽象与这批货的混合摆放不匹配；
- **当前 WSLS 原型不具备 14-SKU 竞争力，不能接生产**；
- 下一步必须先重写地面 2D 排布 + 动态窗口，而不是继续调模板参数。

## 2.6 Hybrid 局部断面修复（负结果）

基线：1624 箱 / 84.90% / 刚性 1459；未装 SKU-05 11、SKU-07 1、SKU-14 509。

| 窗口 | 移除 | WSLS 补回 | 合并 | 利用率 | 刚性 | Gate |
|:---|:---:|:---:|:---:|:---:|:---:|:---:|
| 2.0m | 195 | 60 | 1489 | 78.85% | 1324 | REJECT DG-004 |
| 2.8m | 326 | 84 | 1382 | 75.26% | 1217 | REJECT DG-004 |

结论：WSLS 局部重排会把已有刚性/体积丢掉，不能承担局部修复；Hybrid 也 No-Go。

## 2.7 门区局部 WSLS（负结果）

只重排门区 4.24m（门封 02/03/04/14），主区保持严格 A baseline：

| 方案 | 门区放置 | 合并放置 | 利用率 | Validator | Gate |
|:---|:---:|:---:|:---:|:---:|:---:|
| baseline | — | 1588 | 85.09% | valid | WARN |
| 门区 WSLS（floor） | 96 | 872 | 68.21% | valid | REJECT |
| 门区 WSLS（dynamic） | 0 | — | — | — | — |

结论：门区局部 WSLS 也远低于 baseline；不再尝试 WSLS 局部重排。

## 3. 未完成/不能声称

- 14-SKU 主区 A/B 已失败（192 vs 702）；全柜搜索未接入；
- 门区/多站/多阶段未接入 WSLS；
- 柱位地面 2D 排布仍是骨架；
- LNS 修复未接线；
- 未做 14-SKU A/B/L3；
- 默认仍走现有 `UnifiedSolver`，WSLS 不接收生产请求；
- “整柜居中”只用于原型，不适用于门区/多站。

## 4. 下一步

1. 将 WSLS 接入 14-SKU 主区单断面 A/B；
2. 加入门区阶段与 Door Closure 模板；
3. 接 LNS；
4. 通过 L3/生产评审后再 opt-in。

## 5. 接入评审

正式评审：`docs/WSLS_INTEGRATION_REVIEW.md`，结论 **No-Go**，不接生产。

## 6. 结论

> 已交付一个可运行的 WSLS 原型：模板枚举、窗口、逐层门禁、beam/DFS、验证器/gate 都跑通。  
> 但它还不是生产算法，也没有证明 14-SKU 提升；下一步必须用真实 14-SKU A/B 决定是否接入。
