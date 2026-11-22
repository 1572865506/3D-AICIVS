# 严格 A 生产验收与 A/B 报告

> 决策：接受严格 A 作为当前生产单柜基线。  
> 范围：14-SKU 40HQ 单柜；不是 95% 目标达成声明。  
> 关联：`PRODUCTION_INTEGRATION_REVIEW.md`、`DOOR_SEAL_SEQUENCE.md`、`strict_a_ab_report.json`

## 1. 接受的基线

```text
solverProfile = STRICT_A
门封：只在门区、最后装（f5d180d）
门区预留填充率：0.82（dba4b58）
```

14-SKU 实测：

| 指标 | 值 |
|:---|:---:|
| 放置 | 1588 / 2145 |
| 利用率 | 85.09% |
| 刚性 | 1466 / 1471（99.66%） |
| SKU-14（弹性门封） | 122 / 674 |
| 门封越界 | 0 |
| 非门货入门区 | 0 |
| 门封最后装 | 成立 |
| 碰撞/违规 | 0 |
| Gate | WARN |
| 总空腔 | 8.117m³ |
| abandoned | 4.379m³ |

未装刚性：SKU-05 4 件、SKU-07 1 件。已通过 per-SKU 诊断确认：SKU-05 尝试 50,010 次、SKU-07 58,262 次；局部弹性置换 0/4 成功，属结构性缺口。

## 2. 受控 A/B（真实 14-SKU 货单）

| 变体 | 放置 | 利用率 | 刚性 | SKU-14 | Gate | 耗时 |
|:---|:---:|:---:|:---:|:---:|:---:|:---:|
| A 严格 A 60s | 1588 | 85.09% | 99.66% | 122 | WARN | 63.8s |
| B 严格 A + LNS 60s | 1591 | 85.14% | 99.66% | 125 | WARN | 123.9s |

结论：

- LNS 仅 +0.05pp，刚性不变，耗时约 2 倍；
- **不启用 LNS 作为默认**；
- 默认保持严格 A 60s。

报告：`docs/strict_a_ab_report.json`

## 3. 真实用户 A/B 状态

```text
真实流量 A/B：未开始
原因：当前没有真实用户流量/反馈数据
```

已经具备：

- API 结果 `solverProfile=STRICT_A`；
- `metrics.sku_diagnostics`（per-SKU attempts/rejections/unplaced）；
- P0 方案采用、P2 编辑、编辑会话、评估器、运营反馈看板；
- `feedback.db` 持久化。

要做真实用户 A/B，需要：

1. 线上/内部试用流量；
2. 变体分配（A=严格 A，B=候选变体）；
3. 记录 variant + 采用/编辑/会话；
4. 用评估器比较利用率、刚性、gate、人工干预率。

当前不能伪造这组数据。

## 4. 门禁与安全

- 所有 placement 前置门禁：`_check_candidate_validity_with_reason`；
- 最终：`IndependentGlobalValidator`；
- 交付：`DeliveryGate`；
- 门封顺序测试：`tests/test_door_sequence.py`；
- 模型/编辑/建议不得绕过门禁。

## 5. 已知限制

1. 4+1 件刚性缺口（SKU-05/07），局部修复 0 成功；
2. SKU-14 仅 122/674，门区支撑不足；
3. Gate WARN（DG-014/016/020/021 等）；
4. 空腔 8.117m³ / abandoned 4.379m³；
5. 真实用户 A/B、租户隔离、监控、回滚演练未完成；
6. 旧 88.51% 含门封越界，不可作为基线。

## 6. 回退

- 代码回退点：`f5d180d`（门封顺序）、`dba4b58`（门区 0.82）；
- `solverProfile=STRICT_A` 仅标记，不改变行为；
- 去掉标记/恢复旧提交即可回退；
- 生产默认仍走 `UnifiedSolver`，WSLS 未接入。

## 7. 验收结论

```text
技术基线：接受严格 A（85.09% / 99.66% 刚性）
生产模型 A/B：不启用 LNS
真实用户 A/B：未开始（缺流量）
95% 目标：未达成
```

这不是“生产全量 Go”声明；它是**当前单柜基线的生产验收**。
