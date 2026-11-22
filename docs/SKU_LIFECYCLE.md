# 单 SKU 生命周期：manifest → 求解器 → 门禁 → 校验 → API

> 配套图：[sku-lifecycle.png](assets/sku-lifecycle.png)
> 生成脚本：`scripts/render_sku_lifecycle.py`
>
> 先说明：系统**没有“每个 SKU 单独调一次 API”**。一次 job 里所有 SKU 并行进入同一个 `UnifiedSolver`；
> 但对每个 SKU 实例，都会经过下面 7 个阶段。任何一个阶段都可能让它变成 `unplaced`。

![单 SKU 生命周期](assets/sku-lifecycle.png)

## 1. 阶段一：Manifest 原始行（RAW INPUT）

前端提交的 manifest 中，一个 SKU 大致是：

```json
{
  "sku": "SKU-14",
  "name": "19寸 显示器 BG (DA)",
  "w": 0.488,
  "d": 0.08,
  "h": 0.336,
  "weight": 2.15,
  "quantity": 674,
  "requirement": "封柜门; 可以减少点"
}
```

也可能带：

- `cargoProfileRef` / `cargoProfile`；
- `placement_rules`；
- `isElastic` / `minQuantity` / `maxQuantity`；
- `topStackPermission` / `allowStackingOnTop` / `stackOnSelf`；
- `maxStackLayers` / `maxBearingKg` / `maxPressureKgM2`；
- `unloadStop`（多站）。

这一阶段只有“业务输入”，没有统一坐标、没有约束对象。

## 2. 阶段二：InputAdapter → CargoSKU（PARSE / NORMALIZE）

代码：`backend/solver_v2/api/adapter.py::InputAdapter.parse_cargo_list()`

关键转换：

| 原始字段 | 进入 CargoSKU 后 |
|:---|:---|
| `sku` / `name` | `sku_id` / `name` |
| `w,d,h` | `BoxDim(x=length, y=width, z=height)` |
| `weight` | `weight_kg`（含异常/总重归一化） |
| `quantity` | `QuantityPlan.required` |
| `isElastic` / 文本“可以减少” | `QuantityPlan.is_elastic` |
| `minQuantity` | `QuantityPlan.min_quantity` |
| `requirement` | `source_requirement_text` |
| 区域文本 | `target_zone` |
| 角色文本 | `packing_roles` |
| 朝向文本 | `OrientationPolicy` |
| 堆叠字段 | `StackingPolicy` |
| `cargoProfile` | `cargo_profile` |
| `unloadStop` | `unload_stop` |

### 关键语义点

1. **重量归一化**
   - 缺失/非正数 → 按体积密度估算；
   - 如果 `weight` 看起来是整批总重，会转成单箱重；
   - 这会影响 `payload`、`bearing`、`CoG`。

2. **弹性/可减少**
   - 文本“可以减少/可少放/按需”或 `isElastic` → `QuantityPlan.is_elastic=True`；
   - 弹性件允许少装，但不能挤占刚性件。

3. **门封/区域**
   - 旧 adapter 仍用 `parse_zone_and_roles()` 做文本解析；
   - `"门"` 会误伤 `门锁配件`，这是后续语义层要接管的原因；
   - 当前新语义层：`backend/solver_v2/constraints/semantic.py`，尚未接入主链路。

4. **朝向**
   - `不可倒置/仅竖放/向上` → `UPRIGHT_ONLY`；
   - `allow_flat` / `allow_side` 由 profile 或显式字段决定；
   - 不是所有 SKU 都能平放/侧放。

5. **堆叠**
   - `mustBeOnFloor`、`maxStackLayers`、`allowStackingOnTop`、
     `maxBearingKg`、`maxPressureKgM2` 都会进入 `StackingPolicy`；
   - 名称含“玻璃/易碎”不会自动等价于“不可上压”，必须有显式业务声明。

## 3. 阶段三：Tensor + 队列（SOLVER STATE）

代码：`UnifiedSolver._convert_cargo_skus_to_tensors()`  
模型：`backend/solver_v2/domain/models.py::UniversalCargoTensor`

一个 SKU 在 solver 内部变成：

```text
UniversalCargoTensor
  sku_id
  length / width / height
  weight_kg
  quantity_required
  zone_preference       # DOOR / MIDDLE / REAR / FLEXIBLE
  allow_flat / allow_side
  max_stack_layers
  must_be_on_floor
  category
  raw_requirement
  is_elastic
  orientations[]        # UPRIGHT / FLAT / SIDE 的 dx/dy/dz
  priority_score
```

同时 solver 维护：

```python
remaining_qty[sku_id] = quantity_required
sku_map[sku_id] = tensor
```

- 每接受一个 box：`remaining_qty[sku_id] -= 1`；
- 到 0：该 SKU 不再产生 candidate；
- 候选组按区域/角色/弹性分：
  - 主区：`INNER / MIDDLE / FLEXIBLE`
  - 门区：`DOOR`
  - 弹性：`PASS4.6 / elastic sweep`

## 4. 阶段四：Candidate（逐箱）

一个 candidate 是 solver 内部 dict：

```python
{
  "sku_id": "SKU-14",
  "x": 8.5, "y": 0.4, "z": 0.0,
  "dx": 0.488, "dy": 0.08, "dz": 0.336,
  "weight_kg": 2.15,
  "orientation": "UPRIGHT_NORMAL",
  "context": "DOOR_SEAL",
  "step": 1234
}
```

候选来源：

- 主墙 / 列 / 层 / 锚点；
- gap fill / 顶部填充；
- 门区 pattern；
- 弹性自由空间扫描；
- LNS 重放。

**每个 required 实例都会尝试若干 candidate；不是整个 SKU 一次性放。**

## 5. 阶段五：统一前置门禁（PRE-CHECK GATE）

代码：`UnifiedSolver._check_candidate_validity_with_reason(cand, placements)`

检查顺序（代码实际顺序）：

```text
1. OUT_OF_CONTAINER
   边界 x/y/z 是否在柜内

2. COLLISION
   AABB/空间索引是否与已放置箱相交

3. INSUFFICIENT_SUPPORT
   支撑面积/支撑拓扑是否满足
   （_has_sufficient_support；地面层永远通过）

4. CONSTRAINT_VIOLATION
   - PAYLOAD_LIMIT_EXCEEDED
   - MUST_BE_ON_FLOOR_VIOLATION
   - DOOR_ZONE_VIOLATION
   - DOOR_SEAL_OUTSIDE_DOOR
   - NO_TOP_STACK_VIOLATION
   - BEARING_CAPACITY_EXCEEDED
   - MAX_STACKING_LAYERS_EXCEEDED
   - 其他业务约束

5. TIPPING / 稳定性（按上下文）
```

拒绝时：

```python
_record_rejection(reason)
# rejection_counts[reason] += 1
# 继续尝试下一个 candidate
```

通过时：

```python
_add_placement(cand, placements)
# 1) placements.append(cand)
# 2) 累加载荷
# 3) 更新 bearing/pressure
# 4) 更新空间索引
```

**这就是“门禁”在单 SKU 上的位置：不是最后才校验，而是每个 candidate 放置前都要过。**

## 6. 阶段六：Placement / 最终校验 / 门禁（VALIDATE / OUTPUT）

### 6.1 dict → Placement

代码：`UnifiedSolver._dicts_to_placements()`

```python
Placement(
  placement_id = f"plc_{step}_{sku_id}",
  instance_id  = f"inst_{sku_id}_{step}",
  sku_id,
  position = Point3D(x,y,z),
  orientation = Orientation3D(dx,dy,dz,name,...),
  weight_kg,
  context = PlacementContext,
  step_index
)
```

### 6.2 SolverSolution

```python
SolverSolution(
  status,
  container,
  placements: List[Placement],
  placed_count,
  unplaced_count,
  volume_utilization_pct,
  total_weight_kg,
  validation_result,
  telemetry
)
```

注意：

- `unplaced_count` 是**总数**；
- 每个 SKU 的缺口要自己按 `placed_by_sku` / 诊断脚本反查；
- `telemetry.rejection_counts` 是 candidate 拒绝原因分布。

### 6.3 独立验证器

代码：`backend/solver_v2/validation/independent_validator.py`

它不采信 solver 自述，重新检查：

- 碰撞；
- 支撑；
- 层数；
- 朝向；
- 载重/承重；
- 越界；
- 门区/多站等业务约束。

### 6.4 DeliveryGate

代码：`backend/solver_v2/validation/delivery_gate.py`

输出：

```text
PASS / WARN / REJECT
checks[] / blocked_by[] / warnings[]
```

- **Validator valid ≠ Gate PASS**；
- 例如：几何合法但刚性缺口、空腔、重心偏载，门禁仍可能 WARN/REJECT；
- 这是“可交付性”与“几何合法性”的区别。

### 6.5 API 映射

代码：

- `OutputAdapter.to_legacy_response()`
- `backend/api/service.py::register_solver_output()`
- `backend/api/adapters/layout_adapter.py::LayoutAdapter.cargo()`

一个 Placement 变成：

```json
{
  "id": "plc_1234_SKU-14",
  "sku": "SKU-14",
  "name": "19寸 显示器 BG (DA)",
  "x": 8.5, "y": 0.0, "z": 0.4,
  "w": 0.488, "h": 0.336, "d": 0.08,
  "stepIndex": 1234,
  "context": "DOOR_SEAL",
  "canonical": {"x":8.5,"y":0.4,"z":0.0,"dx":0.488,"dy":0.08,"dz":0.336}
}
```

前端通过：

```text
GET /api/v1/loading/{solutionId}
```

拿到 `placedBoxes / cargo / metrics / delivery_gate / cavities`。

## 7. 三类 SKU 的分支

| SKU 类型 | 队列 | 关键约束 | 未装语义 |
|:---|:---|:---|:---|
| 主区刚性 | main / wall / column / gap | 支撑、层数、承重、碰撞、payload | 刚性缺口，必须显式报告 |
| 门封刚性 | door group，最后阶段 | 门区、最后装、支撑、朝向 | 门区容量不足，**不得移到主区** |
| 门封弹性 / 可减少 | elastic fill，刚性≥99% 后 | 门区、支撑、不得挤占刚性 | 允许少装，但必须标记 optional |
| 普通弹性 | PASS4.6 / sweep | 不得倒挂、支撑 | 允许少装，但不等于满足 required |

14-SKU 对应的例子：

```text
SKU-02 / SKU-03 / SKU-04：门封刚性
SKU-14：门封弹性（可减少）
SKU-05 / SKU-07：主区刚性
```


## 7.1 14-SKU 货单逐 SKU 解析结果

> 这是 `InputAdapter` 解析后的字段，不是求解结果；每个 SKU 都按上面的 7 阶段继续流转。

| SKU | 数量 | 尺寸（x×y×z, m） | 区域 | 角色 | 弹性 | 原始要求 |
|:---|:---:|:---|:---|:---|:---:|:---|
| SKU-01 | 1 | 0.5×0.5×0.5 | REAR | FOUNDATION | 否 | 放柜子最里面 |
| SKU-02 | 500 | 0.553×0.08×0.355 | DOOR | DOOR_SEAL | 否 | 封柜门 |
| SKU-03 | 90 | 0.978×0.188×0.488 | DOOR | DOOR_SEAL | 否 | 封柜门 |
| SKU-04 | 100 | 0.68×0.122×0.44 | DOOR | DOOR_SEAL | 否 | 封柜门 |
| SKU-05 | 100 | 0.833×0.53×0.23 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-06 | 95 | 0.575×0.46×0.465 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-07 | 125 | 0.431×0.422×0.281 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-08 | 53 | 0.56×0.145×0.41 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-09 | 24 | 0.495×0.145×0.41 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-10 | 22 | 0.49×0.28×0.35 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-11 | 10 | 0.48×0.31×0.34 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-12 | 1 | 0.18×0.18×0.34 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-13 | 50 | 0.43×0.41×0.19 | MIDDLE | MAIN_WALL | 否 | 放中间 |
| SKU-14 | 674 | 0.488×0.08×0.336 | DOOR | DOOR_SEAL | 是 | 封柜门; 可以减少点 |
| SKU-15 | 300 | 0.595×0.38×0.15 | REAR | FOUNDATION | 否 | 放柜子最里面 |

注意：

- `SKU-01` / `SKU-15` 是 `REAR/FOUNDATION`，先装；
- `SKU-02/03/04` 是门封刚性，最后装；
- `SKU-14` 是门封弹性/可减少，允许少装，但不得挤占刚性；
- `SKU-05..13` 是主区刚性，未装就是刚性缺口。

## 7.2 per-SKU 门禁诊断（新增）

`SolverTelemetry` 现在输出：

```python
telemetry.attempts_by_sku[sku_id]        # 该 SKU 的 candidate 尝试次数
telemetry.rejections_by_sku[sku_id]      # {reason: count}
```

14-SKU 严格 A 实测（60s，一次运行）：

| SKU | 已放 | attempts | 主要拒绝 |
|:---|:---:|:---:|:---|
| SKU-05 | 96/100 | 50,010 | COLLISION 49,787 / SUPPORT 223 |
| SKU-06 | 95/95 | 24 | — |
| SKU-07 | 124/125 | 58,262 | COLLISION 57,168 / SUPPORT 949 |
| SKU-14 | 122/674 | 321,998 | COLLISION 316,494 / SUPPORT 904 / CONSTRAINT 4,368 |

局部交换实验：针对 SKU-05 未装 4 件，扫描有支撑候选、仅移除弹性占位箱（≤4 个），再完整验证；结果 **0 件可修复**。
说明当前布局下这 4 件是结构性缺口，不是“少试了几次”。

这证明：

- 未装不是“拒绝一次就丢弃”；
- SKU-05/07 已经被大量重试；
- 最终缺口是空间/支撑/碰撞结构问题，不是重试次数不足。

## 8. 为什么某个 SKU “没装”或“变少”了

按顺序查：

1. **解析层**
   - `quantity.required` 是否为 0；
   - `is_elastic` 是否误判；
   - `weight` 是否被总重归一化错；
   - `target_zone` / `packing_roles` 是否被 requirement 文本解析错；
   - `BoxDim` 是否把产品 L/W/H 映射错。

2. **队列层**
   - `remaining_qty[sku]` 是否一开始就是 0；
   - SKU 是否进入 group（door/main/elastic）；
   - 门封件是否被允许提前进入 main；
   - 弹性件是否被刚性 99% 门槛挡住。

3. **候选层**
   - 是否有 pattern/column/anchor candidate；
   - 只生成了不可行朝向；
   - 门区预留段长度是否足够。

4. **门禁层**
   - `rejection_counts` 是否集中在：
     - `OUT_OF_CONTAINER`
     - `COLLISION`
     - `INSUFFICIENT_SUPPORT`
     - `CONSTRAINT_VIOLATION`
   - 具体子原因（门区/层数/承重/朝向）。

5. **最终层**
   - `IndependentGlobalValidator.violations`；
   - `DeliveryGate.blocked_by` / `warnings`；
   - `unplaced_count` 是否只统计总数，需按 SKU 反查。

6. **API 层**
   - `cargo[]` 目录是否有该 SKU；
   - `placedBoxes[]` 是否映射了 `sku_id`；
   - `canonical` 与 legacy `x/y/z` 是否被前端混用。

## 9. 关键文件索引

| 阶段 | 文件 |
|:---|:---|
| 原始 manifest | 请求 JSON / 前端 `manifestWorkflow.js` |
| 解析 | `backend/solver_v2/api/adapter.py` |
| 域模型 | `backend/solver_v2/domain/models.py` |
| 语义规则（规划中） | `backend/solver_v2/constraints/semantic.py` |
| 队列/候选/门禁 | `backend/solver_v2/solver/unified_solver.py` |
| 独立验证器 | `backend/solver_v2/validation/independent_validator.py` |
| 交付门禁 | `backend/solver_v2/validation/delivery_gate.py` |
| 输出适配 | `backend/solver_v2/api/adapter.py::OutputAdapter` |
| API 结果 | `backend/api/service.py`、`backend/api/adapters/layout_adapter.py` |
| 前端消费 | `frontend/src/visualizationCore.js`、`sceneManager.js`、`packingAnimation.js` |

## 10. 一句话总结

> 一个 SKU 不是“进入求解器后直接变成 3D 箱子”；
> 它先被解析成约束对象，再变成 tensor/剩余数量，然后逐个实例生成 candidate，经过前置门禁成为 placement，最后经过独立验证器和交付门禁，才被 API 映射成 `placedBoxes` 与 `cargo`。
> 任何一步失败，都会留下 `remaining_qty`、`rejection_counts`、`unplaced_count` 或 `gate` 痕迹。
