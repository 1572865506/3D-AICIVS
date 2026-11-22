# 货物装载语义模型

> 目标：先把货单自由文本编译成显式约束，再让算柜模型按阶段、区域、顺序执行。
> 不允许在求解器里用 `"门" in requirement` 这类词法匹配直接推断业务规则。

## 1. 为什么需要语义层

旧实现的问题：

```python
elif "门" in req:
    zone = DOOR
```

这会把以下完全不同的语义混成一个：

- `封柜门`：门封闭合件，必须门区、最后装；
- `门区`：区域要求，但不一定是闭合件；
- `门锁配件`：名称含“门”，与装柜顺序无关；
- `最后装`：顺序要求，不一定只在门区；
- `最里面`：柜尾，先装。

词法匹配无法表达“区域 + 顺序 + 闭合组 + 可减少 + 朝向 + 堆叠”的组合，导致门封件被拿去填主区缝隙。

## 2. 语义规则字段

`backend/solver_v2/constraints/semantic.py` 定义：

| 字段 | 含义 |
|:---|:---|
| `phase` | `FIRST`（柜尾/最里面）、`MAIN`（主区）、`DOOR_LAST`（门封最后） |
| `zone` | `REAR` / `MIDDLE` / `DOOR` / `ANY` |
| `door_closure` | 是否属于门封闭合组 |
| `stack` | `NORMAL` / `NO_TOP` / `FLOOR_ONLY` / `SELF_ONLY` |
| `orientation` | `ANY` / `UPRIGHT_ONLY` |
| `optionality` | `REQUIRED` / `OPTIONAL`（可减少） |
| `fragile` | 易碎提示，不自动等价于“不可压” |
| `priority` | 重货/普通 |
| `diagnostics` | 冲突与来源解释 |

编译示例：

| 原文 | phase | zone | door_closure | 其他 |
|:---|:---|:---|:---:|:---|
| 封柜门；可以减少点 | DOOR_LAST | DOOR | ✅ | OPTIONAL |
| 最里面 | FIRST | REAR | ❌ | — |
| 放中间 | MAIN | MIDDLE | ❌ | — |
| 门锁配件 | MAIN | ANY | ❌ | 不误判 |
| 不可倒置 | MAIN | ANY | ❌ | UPRIGHT_ONLY |
| 不可上压 | MAIN | ANY | ❌ | NO_TOP |

## 3. 算柜模型必须遵守的不变量

1. **门闭组连续**
   同一次装柜中，门封闭合组必须形成一个连续的门端段，最后装。

2. **非门货优先**
   主区/缝隙先由非门货填充；门封件不参与主区缝隙填充。

3. **门封件不得提前**
   门闭组不能被放到主区或柜尾；不能因为“体积小”被当 gap filler。

4. **容量不足显式报告**
   门封组容量不足时，未装门封件进入 `unplaced` + 原因，**不得搬到主区**。

5. **可选件可少装，必需件不可静默丢**
   `OPTIONAL`（可减少）可以少装；`REQUIRED` 必须报告缺口。

6. **朝向/堆叠独立**
   `UPRIGHT_ONLY`、`NO_TOP`、`FLOOR_ONLY` 是独立约束，不能由名称“玻璃/易碎”自动推导“不可压”。

7. **验证器最终裁决**
   任何阶段/块装配结果都必须过独立验证器 + 交付门禁。

## 4. 分阶段模型

```text
阶段 0：语义编译
  原文 → SemanticRule[] + 冲突诊断

阶段 1：容量规划
  门闭组体积/尺寸 → 门端段长度
  非门货体积 → 主区容量
  若门闭组容量不足：记录 unplaced，不移动

阶段 2：装柜
  FIRST：柜尾先装
  MAIN：非门货填主区（优先非门货）
  DOOR_LAST：门闭组连续段，最后装

阶段 3：校验
  独立验证器 + 交付门禁
```

关键区别：

- **不是**“门封件不能早于门区”这么简单；
- 是“**非门货先用，门闭组最后连续装**”；
- 门闭组内部可以刚性+弹性混合，但必须整体在门端段。

## 5. 14-SKU 语义结果

```text
门闭组：SKU-02 / SKU-03 / SKU-04 / SKU-14
  phase=DOOR_LAST
  zone=DOOR
  door_closure=True
  SKU-14 optional=True
```

严格 A 下 14-SKU：

```text
门封越界 0
非门货入门区 0
门封最后装 成立
利用率 80.31%
SKU-14 0/674
```

当前瓶颈不是语义判断，而是门区**混合堆叠装配**：刚性门封下层顶面碎片化，SKU-14 顶层无连续支撑。

## 6. 与现有求解器的关系

- 本语义层是原型，尚未接入 `UnifiedSolver`；
- 现有 `UnifiedSolver` 仍使用 adapter 的 `target_zone/packing_roles` 和门区硬门禁；
- 下一步接入方式：
  1. API 返回 `semanticRules`（可审计）；
  2. solver 接收 `SemanticRule` 的阶段/区域，不再从文本推断；
  3. 门闭组交给独立门区块装配器；
  4. 验证器/门禁不变。

## 7. 测试

```bash
python -m pytest tests/test_loading_semantics.py -q
```

覆盖：

- 14-SKU 门封件识别；
- 最里面/放中间；
- 可减少；
- 不可倒置/不可上压；
- 裸“门”不误判；
- 区域冲突报告；
- 阶段分组门闭组最后。
