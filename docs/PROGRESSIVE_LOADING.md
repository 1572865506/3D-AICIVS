# 渐进式算柜推演（实验）

> 状态：**实验，不默认暴露**。  
> 开关：`AICIVS_PROGRESSIVE_EXPERIMENT=1`  
> 默认：关闭；原 `/api/v1/loading/jobs` 与“演示装柜”不受影响。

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

## 3. 为什么现在不能默认开

实测问题：

- solver 多 trial/内部重试会调用 `_add_placement`，但部分 placement 会被丢弃；
- 进度流出现重复/重置：50 箱货单曾出现 380 箱；
- 加 generation 重置后又只保留最后 2 箱；
- 最终 `IndependentGlobalValidator`/DeliveryGate 未完成前，进度不是交付结果。

结论：不能把当前 progress 当“真实装柜结果”展示。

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

## 5. 现阶段可用

- 算完后点“演示装柜”：现有 `packingAnimation`，稳定；
- 按装载顺序播放，支持暂停/停止/倍速/镜头跟随；
- 不需要改 solver/API。

## 6. 下一步

1. 在 `_solve_single_trial` 的 trial 边界发 `reset/commit`；
2. 只在最终 best trial 上发 `add`；
3. 前端按 `placement_id` 去重/删除；
4. 通过 14-SKU 30–60s 实测后，再考虑默认开启。
