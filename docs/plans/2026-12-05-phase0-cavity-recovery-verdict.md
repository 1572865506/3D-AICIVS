# Phase 0 结论与移交：空腔回收路线（14-SKU）

> 上游契约：`docs/plans/2026-12-05-cavity-recovery-architecture.md`（外部 Claude Opus 5.5）
> 执行：Neon（诊断脚本）/ 排障：Neon-Probe（只读）/ 验收：Carbon（独立复核，v1 REJECT → v2 修正）
> 日期：2026-12-05　分支：`feat/order-planning-m1m3`

## 1. 结论摘要

| 口径 | 含义 | V_legal | 判定 |
|:---|:---|:---:|:---|
| **U1** | 当前部署语义（全链路不传 `cargoProfiles`，实际 DEFAULT 策略） | **0.0000 m³** | **No-Go**：按契约 §6.3 关闭本路线 |
| **U2** | 业务夹具语义（传入 case 内 `cargoProfiles`） | **0.2361 m³**（18 个可回收件量级） | Conditional Go：达标但依赖 3 项前置，**不建议直接进 Phase 1** |

**建议：关闭「空腔回收」路线，转立 G1/G2 两个更高优先级问题。**

理由：U1 是真实生产语义，收益为 0；U2 的 0.2361 m³ 折合约 **+0.31 pp** 利用率，
却要求同时满足「输入注入 profiles + D1 改门区顶面语义 + 修复 SKU 饥饿 + 重定基线锚点」，
投入产出比明显劣于先修 G2（弹性整组饥饿）本身。

## 2. 实测证据（同一台机、双宇宙各一次求解）

| 指标 | U1（部署语义） | U2（业务夹具语义） |
|:---|:---|:---|
| util | 86.43% | 78.94% |
| placed | 1636 | 1353 |
| 刚性履行 | 100.0% | 92.0% |
| SKU-14 placed / attempts | 165 / — | **0 / 0（键不存在）** |
| violations / 碰撞 | 0 / 0 | 0 / 0 |
| DG verdict | WARN `[DG-010, DG-016, DG-021]` | WARN `[DG-016, DG-021]` |
| open 空腔 | 19 个 / 6.204 m³（薄层 <0.336 占 25.7%） | 19 个 / 9.766 m³ |
| placement hash | `0ab726baf359` | —（同输入两次 placed 1345/1353，见 G4） |

U2 下唯一有合法朝向的空腔：`DOOR_ZONE / 0.08–0.336 m / FLAT_XZ / (8.21,2.50)→(9.19,2.70)`，
合法体积 0.2361 m³（空腔本身 0.469 m³）。其余空腔：主区被 `DOOR_SEAL_OUTSIDE_DOOR` 封死，
或宽度仅 0.12 m（直立可进但 `SF=0.476`、无前向支撑 → `TIPPING_RISK`）。

## 3. SKU-14 零尝试根因（Neon-Probe，只读）

**一句话**：SKU-14 是「弹性 + 门封」件，其唯一两条入场路径（门区 PASS2 / PASS4.6 弹性回填）
被同一个「刚性履行率 ≥ 99%」硬闸门在**候选集构造阶段整组剔除**；U2 下刚性只有 90.9~92.0%
（缺 134 件），故 SKU-14 从未生成候选 → 从未进统一门禁 → `attempts=0`。

链路（`backend/solver_v2/solver/unified_solver.py`）：

1. `:3425-3431` 门区候选池：`is_door` 且刚性未满 99% → `sku_group/companion_pool` 只保留非弹性，SKU-14 被删出；
2. `:3802-3806` pattern pool、`:4569-4570` pool→lead 再各滤一次弹性；
3. `:5238-5244` PASS4 锚点：`has_unplaced_rigid` 为真 → 直接 `continue`；
4. `:5787-5810` → `_elastic_fill_allowed`（`:1558-1564`，阈值 `:1564`）返回 False → `unplaced_elastic=[]`；
5. `:7285` attempts 只在统一门禁内自增 → 全程未调用。

判据共 6 处重复：`:1877`、`:2127`、`:2337`、`:3425-3431`、`:5243`、`:5787-5810`——**只改一处仍为 0 件**。

反事实实测（仅内存强制 `_elastic_fill_allowed→True`，不改代码）：SKU-14 attempts 179/179/328、
placed 43、final 1421 箱 / 81.07% → 闸门是「0 次尝试」的必要充分条件，但不是「装不满」的充分条件。

**影响面**：生产 API 同样命中。`server.py:1304/1456/1621`、`api/orders.py:109` 虽不传 profiles，
但 `parse_cargo_list` 会从文本（"可以减少"）推出弹性，zone/roles 同样落 `DOOR`/`DOOR_SEAL`。

## 4. 本次暴露的四个 Gap（均已文件:行号定位，非本路线内可修）

| 编号 | 问题 | 证据 | 归属 |
|:---|:---|:---|:---|
| **G1** | 业务 `cargoProfiles` 全链路未生效（夹具带、生产不传、基准丢字段）；若接入，刚性履行 100%→92%（134 件装不下），需先补能力 | `benchmark_suite.py:84-96`；`server.py:1304/1456/1621`；`api/orders.py:109` | 角色 D/OP-2 + A，需评审 |
| **G2** | 弹性件被「刚性 ≥99%」硬闸门在候选集阶段整组剔除，6 处重复判据、无单点；刚性只要差 1 件，所有弹性件归零（触碰 AGENTS「SKU 饥饿」红线） | 见 §3 链路 | 角色 A（收敛判据）+ 角色 B/评审（阈值语义） |
| **G3** | 文档/守卫失真：AGENTS 称门禁 11 站点，实际 11 个放置方法 / 26 处调用；`unified_solver.py` 已 7619 行 | `unified_solver.py`；`tests/test_production_path_guard.py:37`（断言 ≥10） | 角色 E + C，需评审 |
| **G4** | 求解器不确定性：同一输入两次 placed 1345 vs 1353（wall-clock 预算截断），`INV-10 哈希逐位一致`类断言需固定 seed + time_budget | U2 两次实测；`unified_solver.py:370-381` | 角色 C/A |

## 5. 待决事项

- **D1**：门区上方顶面算 `TOP_FILL`（SKU-14 可单层平放）还是 `DOOR_ZONE`（只能直立）？现主流程在门区顶面标 `DOOR_SEAL`（`unified_solver.py:1434-1435`），验证器按标签判定（`independent_validator.py:496`）。
- **D2**：`cargoProfiles` 是否接入求解链路？接 → 先修 G1/G2 并重定基线（锚点评审）；不接 → 标注 dead data 并加守卫；待定 → 先出 U1/U2 全指标只读对比报告。
- **D3**：若 U2 要进 Phase 1，是否由角色 E 牵头评审 `domain/models.py` 的上下文语义变更（本方案默认不改）。

## 6. 交接清单（AGENTS 4.3）

- [x] 修改文件列表：仅新增 `scripts/diag_cavity_legal_capacity.py`（295 行，只读）+ 本报告 + 上游架构方案；**生产代码零改动**（`git status` 无 tracked 变更）
- [x] 基准对比数据：见 §2 双宇宙表
- [x] 饥饿 SKU 排查：U1 无；U2 发现 SKU-14 零尝试（G2 根因）
- [x] 约束合规审计：两宇宙 violations=0、碰撞=0、DG `blocked_by=[]`
- [x] 遗留风险：G1–G4
- [x] 未完成：U2 `V_legal` 的上下文推导无法与 11 个放置站点逐位一致（仅作参考，不作关闭依据）
- [x] 后续建议：先立项 G2（弹性饥饿），再议 G1（profile 接入），空腔回收随 G1/G2 完成后重评

## 7. 复现命令

```bash
python -c "from backend.solver_v2 import solve; print('import OK')"   # L1
python scripts/diag_cavity_legal_capacity.py                           # 双宇宙诊断，约 2 min
python scripts/batch_sku_diagnostic.py --case "14-SKU"                 # L2 基线
```
