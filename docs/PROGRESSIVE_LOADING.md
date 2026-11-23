# 渐进式算柜推演（实验）

> 状态：**实验，默认关闭**。  
> 开关：`AICIVS_PROGRESSIVE_EXPERIMENT=1`  
> 前端：HUD 勾选“实时推演”；接口未开启时自动回退同步算柜。  
> 原 `/api/v1/loading/jobs` 与“演示装柜”不受影响。

## 1. 目标

算柜过程中增量展示已通过前置门禁的 placement，而不是等最终结果一次性渲染。

## 2. 已实现原型

```text
POST /api/v1/loading/jobs/progressive
  -> 后台线程 UnifiedSolver.solve
  -> _add_placement progress_callback
  -> LoadingAPIService progress buffer
GET /api/v1/loading/{id}/progress?cursor=N
  -> status / placed / cursor / generation / items
GET /api/v1/loading/{id}
  -> 最终完整结果
```

## 3. 已改为快照协议

不再每个 `_add_placement` 累加一条，而是：

```text
trial 开始 -> reset（清空/generation+1）
每 0.25s 或 trial 结束 -> snapshot（当前完整 placement 列表）
GET progress -> 返回当前快照（items 覆盖）
完成 -> 最终 /loading/{id}
```

已验证：

```text
50 箱小货单：最终 placed=50（不再 380）
14-SKU 10s：405 → 485 → 801 → ... → 1431，单调增加，无重复
```

仍然不能默认开的原因：

- 快照是当前 trial 的中间态，最终 `/loading/{id}` 可能与之不同；
- 前端必须用 generation 覆盖，并在最终结果到达时对账；
- 只有单 trial 渐进模式（`progress_single_trial`），不是完整多 trial 语义；
- 最终交付仍以 `IndependentGlobalValidator`/DeliveryGate 为准。

结论：可以用于“推演演示”，不能把中间快照当交付结果。

## 4. 正确做法

需要新增 **commit-aware 事件**，而不是复用 `_add_placement`：

```text
trial 开始 -> reset 事件
placement 真正进入当前 trial 的候选解 -> add 事件
trial 被选中为 best -> commit 事件
LNS/compaction 修改 -> update/remove 事件
完成 -> final 事件
```

前端按事件做增量更新，最终用 `/loading/{id}` 对账。

## 5. 使用方式

```bash
AICIVS_PROGRESSIVE_EXPERIMENT=1 python3 backend/server.py 18080 127.0.0.1
```

前端 HUD 勾选“实时推演”。

## 6. 现阶段可用

- 算完后点“演示装柜”：现有 `packingAnimation`，稳定；
- 按装载顺序播放，支持暂停/停止/倍速/镜头跟随；
- 不需要改 solver/API。

## 7. 下一步

1. 在 `_solve_single_trial` 的 trial 边界发 `reset/commit`；
2. 只在最终 best trial 上发 `add`；
3. 前端按 `placement_id` 去重/删除；
4. 通过 14-SKU 30–60s 实测后，再考虑默认开启。
