# 方案：窗口式堆叠前瞻搜索（WSLS）

> 文档状态：**方案设计，未接入生产**。  
> 目标：把当前“队列式、墙优先、单箱贪心”的装柜，升级为“柱位堆叠模板 + 有限前瞻 + 回溯/束搜索 + LNS 修复”的搜索式装柜。
>
> 配套图：[stack-lookahead-algorithm.png](assets/stack-lookahead-algorithm.png)

![WSLS 算法流程](assets/stack-lookahead-algorithm.png)

---

## 0. 一句话方案

不再问“当前 SKU 下一个箱子放哪”，而是问：

> **这个柱位，用未来 2–3 个 SKU 的哪种混合堆叠模板，能为整体留下最好的剩余空间？**

---

## 1. 当前算法的问题

当前 `UnifiedSolver` 的强项是：单箱候选生成、统一门禁、独立验证器、交付门禁。

但它的构造层是：

```text
PASS1：断面/墙/列 pattern
PASS2/3：顶部/阶梯填充
PASS4：残余锚点
PASS4.5：刚性恢复
PASS4.6：弹性填充
```

问题：

1. **墙/列优先**
   早期选择先形成 full-height pattern，墙的覆盖率/连续性权重高；
   垂直方向的跨 SKU 组合不是第一等决策。

2. **队列顺序锁定**
   SKU 顺序基本由队列/分组决定；
   当前 SKU 先占空间，后续 SKU 只能补。

3. **没有真正的回退**
   门禁拒绝的是单个 candidate；
   已提交的整列/整墙不会回退重排；
   LNS 可选，但重建仍受同样 pattern 偏好影响。

4. **空腔是“结果”而不是“决策”**
   例如：

   ```text
   当前：SKU1 成墙到某个高度 → 后面的 SKU2 只能填残余
   可能更优：SKU1 × 3 + SKU2 × 2 形成连续柱位，
             后续柱位继续接 SKU2，顶部不产生孤立台阶
   ```

5. **多方案是独立重跑**
   不同 profile 各自构造，不是搜索树；无法在同一解上“换个分支”。

---

## 2. 设计原则

1. **柱位/堆叠模板是第一等对象**
   决策单元不是单箱 candidate，而是 `StackTemplate`。

2. **前瞻只看 2–3 种 SKU 类型**
   不是 2–3 个箱子；用剩余数量和层数组合，避免爆炸。

3. **只在柱位边界展开搜索**
   不对每个箱子做全组合展开。

4. **状态必须可快照/回滚**
   `placements + remaining_qty + payload + bearing + spatial_index`。

5. **门禁/验证器不降级**
   任何模板、任何层都必须过统一前置门禁；最终过独立验证器 + DeliveryGate。

6. **墙是结果，不是目标**
   墙/稳定性作为约束/软评分；不能因为“成墙权重高”强制墙优先。

7. **默认回退**
   搜索超时或无提升，回退当前贪心可行解。

---

## 3. 数据模型

### 3.1 StackTemplate

```python
@dataclass(frozen=True)
class StackLayer:
    sku_id: str
    orientation: str          # UPRIGHT_NORMAL / FLAT_NORMAL / ...
    dx: float
    dy: float
    dz: float
    weight_kg: float
    support_ratio: float      # 该层预计支撑率

@dataclass(frozen=True)
class StackTemplate:
    template_id: str
    base_footprint: tuple     # (dx, dy)
    layers: tuple[StackLayer, ...]
    total_height: float
    total_volume_m3: float
    rigid_count: int
    elastic_count: int
    zone: str                 # MAIN / DOOR / REAR
    phase: str                # MAIN / DOOR_LAST / FIRST
    stability_score: float
    residual_shape: str       # 顶部形状/台阶代理
    provenance: str           # "window:SKU-05,SKU-08,SKU-13"
```

### 3.2 SearchState

```python
@dataclass
class SearchState:
    placements: list[dict]
    remaining_qty: dict[str, int]
    payload_kg: float
    bearing: dict[str, float]
    spatial_index: SpatialIndex
    floor_cursor: tuple
    phase: str
    score: float
    parent: Optional["SearchState"]
    action: Optional[StackTemplate]
    snapshot_id: int
```

### 3.3 窗口

```python
window = select_window(state, k=3)
# 规则：
#   1. 门封/区域优先；
#   2. 刚性优先；
#   3. 稀缺朝向/大件优先；
#   4. 剩余数量足够形成至少一层；
#   5. 与当前柱位 footprint 兼容。
```

### 3.4 目标函数

硬约束（不可违反）：

```text
统一前置门禁
独立验证器
DeliveryGate
门封顺序/区域
不得后处理删箱
```

目标按字典序：

```text
1. 刚性完成率（required）
2. Gate 可交付性（REJECT 最少 / PASS 最多）
3. 加权体积利用率
4. 空腔/异常空洞
5. 稳定性/重心
6. 搜索耗时
```

软评分：

```text
score =
  w_rigid * rigid_completion
+ w_volume * weighted_volume
+ w_gate * gate_pass_score
+ w_stability * stability
- w_cavity * cavity_risk
- w_scarce * scarce_rigid_usage
```

权重可配置，不写死在 solver。

---

## 4. 算法总流程

```text
阶段 0：语义编译
  manifest 文本 → SemanticRule
  （区域/阶段/门闭组/朝向/堆叠/可选性）

阶段 1：容量与阶段规划
  门闭组体积/尺寸 → 门端段
  非门货体积 → 主区
  可选件缺口预判

阶段 2：生成可行种子
  当前 UnifiedSolver 构造一个可行解
  作为下界和回退解

阶段 3：窗口式模板搜索
  for each 柱位:
     window = next 2–3 SKU
     templates = enumerate(window, footprint)
     gate(templates)
     beam/backtracking
     commit 最优模板

阶段 4：LNS 修复
  移除空腔/低利用/未装刚性附近的柱位
  重新枚举模板
  接受/回滚

阶段 5：权威校验
  IndependentGlobalValidator
  DeliveryGate
  API 输出
```

---

## 5. 堆叠模板枚举（核心）

### 5.1 输入

- 当前柱位 footprint：`(dx, dy)`；
- 窗口 SKU：2–3 种；
- 每个 SKU 的可用朝向；
- 每层最大层数/承重/落地要求；
- 柜高；
- 区域/阶段（主区/门区/柜尾）。

### 5.2 枚举方式

用**高度 DP / 有界 DFS**：

```text
state = (current_height, counts_used)
for each candidate SKU/orientation:
    if 层高 + dz <= H
    and 支撑/堆叠/承重合法:
        new_state = add_layer
        keep top-N by volume/stability
```

控制：

- 每个模板最多 6–8 层；
- 每层 footprint 不得大于支持它的下层；
- 每 SKU 最多 2–3 种朝向；
- 只保留每个 `(height, top_sku)` 的最优若干模板；
- 模板数上限 20–50/柱位。

### 5.3 示例

柱位 footprint 来自 SKU-05：

```text
模板 A：
  SKU-05 × 2
  SKU-08 × 3
  SKU-13 × 1
  总高 ≤ H，顶部连续

模板 B：
  SKU-05 × 5（或到柜顶）
  顶部形成单一高度

模板 C：
  SKU-08 × 6
  SKU-13 × 2
  更适合薄件/剩余空间
```

不是“SKU-05 先放完再考虑别人”，而是把 A/B/C 一起评分。

---

## 6. 搜索：束搜索 + 有限回溯

### 6.1 束搜索

```python
beam = [initial_state]
for column_position in floor_positions:
    next_beam = []
    for state in beam:
        window = select_window(state, k=3)
        templates = enumerate_templates(state, column_position, window)
        for tpl in templates:
            if not gate(tpl, state):
                continue
            child = state.commit(tpl)
            score = evaluate(child, window)
            next_beam.append((score, child))
    beam = top_B(next_beam, B=4..8)
    if budget_exceeded:
        break
```

### 6.2 有限回溯

束搜索仍可能全部分支失败；需要 DFS 回退：

```text
push(snapshot)
try branch
  if dead_end:
    rollback(snapshot)
    next branch
```

只在**柱位边界**做快照，不每箱快照。

### 6.3 状态快照

必须能复制/恢复：

```text
placements
remaining_qty
payload_kg
bearing
spatial_index
floor_cursor
phase
```

不在最终解上做“删除已放箱”；回滚只发生在搜索分支内。

---

## 7. LNS 修复

搜索后仍可能有空腔/未装刚性：

```text
1. 选择邻域：
   - 空腔附近柱位
   - 低利用率区域
   - 未装刚性 SKU 的候选区域
2. 移除这些柱位
3. 重新生成模板（可扩大窗口到 4）
4. 重新排布
5. 接受条件：
   - 刚性不降
   - gate 不变差
   - 利用率/空腔改善
```

现有 LNS 可以复用其破坏-重建框架，但接受准则要从“体积优先”改为“刚性/交付/空腔综合”。

---

## 8. 门封与阶段

```text
FIRST：柜尾/最里面，先装
MAIN：非门货优先，主区
DOOR_LAST：门闭组连续段，最后装
```

约束：

- 门闭组只能门区；
- 门闭组内部可以用混合模板；
- 非门货不进入门闭组段；
- 门闭组容量不足 → 显式 unplaced，不搬到主区；
- 前瞻搜索不得把门封件提前。

---

## 9. 接入架构

新增目录（不改冻结的 `search/`）：

```text
backend/solver_v2/solver/stack_search/
├── models.py              # StackTemplate / SearchState / Snapshot
├── template_enumerator.py # 高度 DP / 有界枚举
├── window.py              # 2-3 SKU 窗口选择
├── evaluator.py           # 软评分 / 空腔代理
├── search_driver.py       # beam + DFS + rollback
├── snapshot.py            # 状态复制/恢复
└── __init__.py
```

接入方式：

```python
UnifiedSolver.solve(
    cargo,
    options={
        "stack_lookahead_enabled": True,
        "stack_window_k": 3,
        "stack_beam_width": 8,
        "stack_max_templates": 30,
        "stack_node_budget": 2000,
    }
)
```

默认：

```text
stack_lookahead_enabled = False
```

- 默认仍走当前贪心；
- 只有 A/B 稳定优于基线才考虑生产默认；
- 失败/超时回退当前可行解；
- 门禁/验证器不变。

---

## 10. 复杂度控制

| 参数 | 建议 |
|:---|:---|
| 窗口 SKU 类型 K | 2–3 |
| 每模板层数 | ≤6–8 |
| 每柱位模板数 | 20–50 |
| 束宽 B | 4–8 |
| 搜索节点 | 1000–5000 |
| 时间预算 | 5–30s（按场景） |
| 快照粒度 | 柱位 |
| 空腔精确计算 | 仅最终/候选 top |

剪枝：

- 门禁失败直接丢弃；
- 刚性完成率下降的分支剪掉；
- 同 footprint/同高度模板只保留最优；
- 支撑/承重不合法直接不生成；
- 超时回退贪心。

---

## 11. 评估与验收

### 11.1 基线

当前严格 A：

```text
L2 45s：84.47%
60s + 救援：85.16%
刚性：99.7%
gate：WARN
```

旧 88.51% 包含门封件越界，只能作参考，不能作合规基线。

### 11.2 对比组

```text
A. 当前贪心（UnifiedSolver）
B. 当前 + LNS
C. WSLS（K=2, B=4）
D. WSLS（K=3, B=8）
E. WSLS + LNS
```

### 11.3 指标

- 刚性完成率（优先 100%）；
- 加权体积利用率；
- Gate PASS/WARN/REJECT；
- 空腔（总/abandoned/封闭/隐藏）；
- 稳定性/重心；
- 搜索节点/耗时；
- 固定 seed 可复现。

### 11.4 验收

```text
1. violations = 0, collision = 0
2. 刚性完成不下降（目标 100%）
3. gate 不下降
4. 利用率稳定高于当前基线
5. 空腔不增加
6. L3 全量回归通过
```

不承诺“直接到 95%”；先做到**稳定优于基线**。

---

## 12. 风险与对策

| 风险 | 对策 |
|:---|:---|
| 组合爆炸 | 窗口 K≤3、模板 top-N、束宽≤8、节点预算 |
| 状态回滚不完整 | 快照覆盖 placements/remaining/payload/bearing/index |
| 模板支撑不成立 | 每层过统一门禁；最终独立验证器 |
| 门封顺序破坏 | 阶段硬约束；door 模板独立 |
| 空腔代理不准 | 轻量代理 + 最终 geometry QA |
| 搜索不如贪心 | 默认关闭；A/B 不达标不接入 |
| 模型过拟合 | 模型只排序模板；默认关闭；可回退 |
| 代码再次变乱 | 新目录、单一入口、默认回退、按阶段接入 |

---

## 13. 实施路线

```text
P0：方案与字段契约（本文）
P1：StackTemplate 枚举器 + 单测（不接 solver）
P2：单断面搜索原型，对比当前墙优先
P3：全柜 WSLS（opt-in），固定 seed/预算
P4：A/B：A/B/C/D/E 对照 + L3
P5：生产评审；达标才默认启用
```

每一步的退出条件：

- P1：模板合法率 100%，无门禁违规；
- P2：单断面利用率/空腔优于墙优先；
- P3：全柜不劣于基线，最好刚性 100%；
- P4：L3 通过，gate 不下降；
- P5：可回滚、可解释、可复现。

---

## 14. 关键结论

> 当前算法是“墙/队列驱动的构造式贪心”；  
> WSLS 是“柱位堆叠模板驱动的有限前瞻搜索”。  
> 两者不是加参数的关系，而是**决策单元不同**。

WSLS 不保证全局最优，但它能做到：

- 当前柱位考虑后续 2–3 个 SKU；
- 混合堆叠而不是单 SKU 成墙；
- 失败可回退，而不是一次成型；
- 空腔在决策阶段被估计，而不是最后才发现；
- 门禁/验证器仍然唯一权威。

## 15. 当前落地状态（P1/P2）

> 更新：WSLS 核心库已建立，但**未接入生产 UnifiedSolver**。

### 15.1 已实现

```text
backend/solver_v2/solver/stack_search/
├── models.py              # LayerSpec / StackTemplate / TemplateLimits
├── orientations.py        # 从 CargoSKU 生成允许朝向
├── window.py              # 2–3 SKU 窗口
├── template_enumerator.py # 混合堆叠模板枚举 + all-base
├── evaluator.py           # 模板评分
├── search_driver.py       # SearchState/ColumnAction + beam/DFS + SolverGate
├── lns.py                 # 单柱位 LNS 原型
└── service.py             # solve_wsls() opt-in 入口
```

测试：

```bash
python -m pytest tests/test_stack_search.py -q
# 12 passed
```

覆盖率报告：

```bash
python scripts/run_wsls_prototype.py
```

14-SKU 模板覆盖：

| 组 | 模板 | 跨 SKU | 最大层数 | 最大高度 |
|:---|:---:|:---:|:---:|:---:|
| 门封刚性（02/03/04） | 40 | 28 | 6 | 2.628m |
| 主区刚性（05/08/13） | 40 | 38 | 6 | 1.920m |
| 门封弹性（14/02/03） | 40 | 28 | 6 | 2.662m |

关键发现：

- 门封混合模板必须以 **SKU-03/04 这类大 footprint 作为 base**；
- 只用 SKU-02 作底时无法生成“03 在下、02 在上”的混合模板；
- 因此枚举器必须支持 **多 base SKU**，已实现 `enumerate_all_templates()`。

### 15.2 已验证

- 混合模板可生成，层数/高度/footprint 收敛；
- 小柜柱位搜索骨架能产出 placement，并通过 `IndependentGlobalValidator`；
- 每层 placement 已经接入 `UnifiedSolver._check_candidate_validity_with_reason`（`SolverGate`）；
- `DeliveryGate` 被真实调用（小合成货量会 REJECT，这是正常门禁行为）；
- 柱位 beam 与有限 DFS 回溯都已跑通：同一小柜 beam 8 箱 / REJECT，DFS 12 箱 / PASS；
- 模板数量、分支数、层数有硬上限，未出现组合爆炸。

### 15.3 尚未完成

- 14-SKU 全柜搜索/门区/多站尚未接入；当前小柜 demo 只验证骨架；
- 柱位搜索的候选位置仍较简单（行/柱位推进），未做完整地面 2D 排布；
- LNS 只有单柱位替换原型，未接完整 destroy-rebuild；
- 未做 14-SKU A/B，不能声称优于当前基线；
- 默认仍走现有 `UnifiedSolver`，WSLS 不发生产请求。

> 注意：小柜 demo 利用率只有 7% 左右，是因为合成货量很小且柱位排布是骨架；
> 它只能证明“模板 → 门禁 → 验证器 → gate”链路成立，不能作为 14-SKU 效果指标。
> 当前 A/B：baseline 12/WARN，WSLS beam 8/REJECT，WSLS DFS（整柜居中）12/PASS。
> 同数量但门禁更好，仍不等于 14-SKU 更优。
> 14-SKU 主区 A/B：baseline 702 箱 / 71.64%，WSLS 192 箱 / 41.02%；2D Guillotine 地面排布 192 箱，动态窗口/动态模板 430 箱（小件优先）/319 箱（大件优先），仍低于 baseline 702 箱。
> 当前原型不具备竞争力；根因是模板 base footprint/层数覆盖不足，需重做模板组合 + 动态窗口，而不是继续调排布参数。

### 15.4 下一步（P2/P3）

1. 在 `search_driver` 中接入生产门禁（逐层）；
2. 加入柱位边界快照 + 有限 DFS 回溯；
3. 14-SKU 单断面 A/B；
4. 扩展到全柜，接门封阶段；
5. 接 LNS；
6. 通过 A/B/L3 后再考虑 opt-in。

> 当前结论：**模板层/窗口层已证明可行，搜索层还是原型；不能把 7% 小柜 demo 当生产结果。**
