# AGENTS.MD — 3D-AICIVS RSI 自进化架构宪章

> 本文档替代历史僵化协作规范（旧版已归档至 `docs/_archive_legacy_rules/AGENTS_v1_legacy.md`），
> 确立 **3D-AICIVS 递归自我提升（RSI）算法架构** 的运行边界、不可变物理裁判与进化安全铁律。

---

## 一、RSI 三大核心铁律（任何 Agent 与自动进化器必须遵守）

### 铁律 1：物理裁判与盲测考卷神圣不可篡改
以下模块属于**不可变宪法层（Immutable Constitution）**，启动进化与提交晋升前由 `backend/solver_v2/rsi/constitution.py` 自动核验 SHA-256 指纹：
- `backend/solver_v2/engine/constraints.py`（统一硬约束复检门禁 `validate_plan_hard_constraints`）
- `backend/solver_v2/validation/independent_validator.py`（10 维独立全局物理验证器）
- `backend/solver_v2/engine/bounds.py`（四维物理松弛紧上界计算器 `compute_bounds`）
- `bench/suites/frozen_v2_suite.json` 及其 `.sha256`（冻结泛化盲测考卷）
- `bench/suites/frozen_v3_suite.json` 及其 `.sha256`（W3 统计门禁盲测考卷，A1 登记）

**绝对禁止**：为了表面涨分而修改验证器阈值、篡改测试货单输入或绕过硬约束门禁。

### 铁律 2：模块化进化沙盒自由演化，老单体冻结守门
- **唯一进化主干**：`backend/solver_v2/engine/` 与 `backend/solver_v2/rsi/`。
- **自由演化区**：`SolverGenome` 超参数、6 大货单场景精英配置（MAP-Elites）、经过 AST 安全沙盒验证的块生成/状态评分/LNS 算子代码（`data/rsi/operators/`），以及慢搜索蒸馏的轻量 `ValuePruner`。
- **历史守门员（冻结）**：`backend/solver_v2/solver/unified_solver.py` 冻结不再做任何特性修改，仅作为历史对照基线与安全兜底。

### 铁律 3：确定性复现、三道盲测门禁与 1 秒快照回滚
- **确定性步数定额**：练功房对决统一采用 `ExecutionBudget(max_steps)` + `seed` 驱动，同输入同参数 100% 可复现。
- **三道晋升门禁**：新变体必须同时满足：
  1. `0 硬违规`（碰撞=0、越界=0、支撑/承重/倾覆/竖放/多站 LIFO/重不压轻 0 违规）且 `0 刚性饥饿`、`0 弹性倒挂`；
  2. 统计显著性门禁：`dev_select` 显著 → `dev_confirm` 复核 → `val_v3/frozen_v3` 非劣效
   （逐题配对 bootstrap CI + 符号检验，见 W3 `gate_decision_v2`）；
  3. 算子源码通过 `verify_operator_ast()` 静态安全审计（`<= 300` 行，禁止危险模块与 I/O 导入）及子进程隔离超时保护。
- **快照可逆**：每次晋升自动生成不可变快照 `data/rsi/snapshots/`，支持命令行与 `admin.html` 1 秒热回滚。

---

## 二、3 大合并路由组与 6 场景训练档案（MAP-Elites Niches）

> W5.2 起生产默认使用**单个全局冠军**（`RSI_ROUTING_MODE=global`，`global_champion`），
> 6 场景档案仅用于训练多样性与回滚；`RSI_ROUTING_MODE=experts` 可一键回退旧路由。

| 合并路由组 | 覆盖训练场景 | 说明 |
|:---|:---|:---|
| `standard_mixed` | `general_standard`, `high_hetero_mixed` | 常规/杂货混装 |
| `fragile_door` | `fragile_top_cap`, `door_thin_seal` | 易碎/封门 |
| `dense_multi` | `dense_thin_panel`, `multistop_lifo` | 薄片/多站 |

### 6 场景训练归档判定特征（用于阈值校准与 MAP-Elites 归档）

| Niche Key | 中文场景 | 路由判定特征 |
|:---|:---|:---|
| `multistop_lifo` | 多站点卸货单 | `has_multistop == True` |
| `door_thin_seal` | 薄板封门单 | `has_door_seal and thin_item_ratio >= 0.15` |
| `fragile_top_cap` | 易碎/压底混装单 | `top_cap_ratio >= 0.50 or floor_only_ratio >= 0.50` |
| `dense_thin_panel` | 高比例薄片单 | `thin_item_ratio >= 0.40` |
| `high_hetero_mixed` | 杂货铺零散混装单 | `sku_count >= 20` |
| `general_standard` | 常规大宗标准单 | 其余标准规整货单 |

---

## 三、工程质量基线
- 所有新建模块严格控制在 **350 行以内**，包含中文 docstring（说明用途、输入/输出、被谁调用）；
- `backend/` 内一律使用 `from backend.solver_v2...` 绝对导入，严禁 `from src.`；
- 单元测试必须使用 `tmp_path` 隔离 `data/rsi/`，严禁测试污染生产账本。
