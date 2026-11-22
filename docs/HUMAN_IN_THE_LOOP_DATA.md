# 人机协同数据飞轮（P0–P3）

> 目标：求解器保证可行性与下限，人工调整提供偏好，数据回流训练小型模型，逐步把加权综合利用率从当前约 92% 推向 95%+；模型只做排序/建议，所有放置必须通过统一门禁与独立验证器。

## 1. 分层

| 层 | 内容 | 当前状态 |
|:---|:---|:---|
| P0 | 候选方案对比、专家选择、候选/货单特征采集 | ✅ |
| P1 | 小型候选方案排序模型（影子模式） | ✅ |
| P2 | 箱子级人工编辑、编辑事件采集、回放导出 | ✅ 平移/旋转/锁定/交换 |
| P3 | 编辑建议、编辑动作排序模型 | ✅ 规则基线 + 可选模型 |
| P4 | 真实数据训练、A/B、生产接入 | ⏳ |

## 2. 数据链路

```
求解器候选 plans
   │
   ├─ 专家候选选择（P0）──→ annotations.jsonl
   │                              │
   │                              └─ build_plan_ranking_dataset.py
   │                                      └─ plan_ranking_dataset.jsonl
   │                                              └─ train_plan_ranker.py
   │                                                      └─ plan_ranker.json
   │
   └─ 人工编辑（P2）──→ feedback.db(edit_events)
                          ├─ build_edit_dataset.py → edit_dataset.jsonl
                          └─ train_edit_ranker.py → edit_ranker.json
```

## 3. 数据字典

### 3.1 候选方案采用反馈（plan_feedback）

方案对比面板中的“采用当前方案”会记录：

- `chosen_plan_key`、`recommended_plan_key`；
- 候选特征（利用率、刚性率、gate、评分等）；
- 货单特征（SKU 数、总 CBM）。

`build_plan_ranking_dataset.py` 会自动合并这些采用记录，与专家标注一起构成候选排序训练集。

### 3.1.1 专家候选反馈（annotations）

关键字段：

- `solutionId`：一次求解；
- `chosenPlanKey`：专家选中的候选；
- `recommendedPlanKey`：系统推荐；
- `plans[]`：候选特征（利用率、刚性率、gate、评分、是否推荐等）；
- `manifestFeatures`：SKU 数、总 CBM、薄板占比、易碎件数量、柜型。

注意：专家选择的是**方案级偏好**，不是箱子级修正。

### 3.2 编辑会话（edit_sessions）

“完成编辑并记录”会保存一次会话的：

- 初始自动方案利用率/gate；
- 人工最终布局的利用率/gate（服务端重新校验）；
- 编辑次数/接受次数；
- 初始/最终总空腔与 abandoned 空腔（服务端重新计算）。

这是“自动 vs 人工”A/B 的直接数据源；评估器会输出利用率提升与 gate 迁移矩阵。

### 3.2.1 编辑事件（edit_events）

- `plan_id`、`action`（move/rotate/lock/swap/delete/add）；
- `sku_id`、`box_id`；
- `before_json` / `after_json`；
- `context_json`：货单特征、柜型、交换对象等；
- `validation_json`：独立验证器结果 + 交付门禁 verdict（PASS/WARN/REJECT）；
- `accepted`：是否通过验证并保留；
- `operator`、`created_at`。

编辑事件是“人类纠正贪心算法”的核心数据；被拒绝的事件同样有价值（负样本）。

## 4. 命令

```bash
# P0：候选排序数据集
python scripts/build_plan_ranking_dataset.py

# P1：训练候选排序模型
python scripts/train_plan_ranker.py

# P2：编辑回放数据集
python scripts/build_edit_dataset.py

# P3：训练编辑动作排序模型
python scripts/train_edit_ranker.py

# 反馈效果评估
python scripts/evaluate_feedback.py

# 运营后台 → 反馈数据（查看采用/编辑/会话/gate 分布）

# 端到端飞轮 smoke（临时库）
python scripts/run_flywheel_smoke.py
```

## 5. 模型接入原则

1. **默认关闭**：
   - `AICIVS_PLAN_RANKER=1` 启用候选排序影子输出；
   - `AICIVS_EDIT_RANKER=1` 启用编辑建议重排；
2. **只做排序/建议**：模型不生成放置、不修改物理规则；
3. **硬门禁**：编辑/建议必须经过 `IndependentGlobalValidator`；
4. **可回退**：删除模型文件或去掉环境变量即恢复原行为；
5. **影子优先**：先记录模型推荐与系统推荐是否一致，不直接改变交付方案。

## 6. 评估指标

- 候选选择：
  - 专家选择 vs 系统推荐的利用率差；
  - gate 分布（PASS/WARN/REJECT）；
  - 专家与系统一致率。
- 编辑：
  - 接受率、动作分布；
  - 自动方案 → 人工最终方案的利用率/刚性率/gate 变化；
  - 编辑事件的 gate 分布（PASS/WARN/REJECT）；
  - 平均编辑次数/耗时。
- 最终目标：
  - 加权综合利用率 ≥95%（按体积/货值/客户权重）；
  - 刚性完成率 ≥99%；
  - gate PASS 率提升；
  - 人工干预率下降。

## 7. 当前限制

- 真实候选/编辑数据尚未积累；现有模型为合成数据 smoke；
- 人工编辑尚不支持删除/新增；
- 95% 综合目标尚未达成；
- 生产接入评审未开始。

## 8. 生产接入检查清单

- [ ] 真实数据量达到训练门槛（候选组 ≥200，编辑事件 ≥500）；
- [ ] 离线评估：模型排序优于系统推荐，且无 gate 退化；
- [ ] 影子 A/B 至少一轮真实货单；
- [ ] 模型文件版本化、可回滚；
- [ ] 数据脱敏/租户隔离/审计；
- [ ] 文档、回放、监控、告警；
- [ ] 生产接入评审通过。
