"""
遗传编程「策略积木 DSL」：LNS 原语程序 + 选块/状态评分表达式树。

用途：
- 用可枚举、可交叉、可变异的小型 DSL 表示搜索策略，避免 LLM 幻觉与任意 Python 代码；
- 两个原语族：
  1. **状态评分表达式树**：终端（fill / remain_frac / min_dim_ratio / avg_unit_vol /
     top_cap_frac / ems_gap）+ 算子（+ × max min − >），生成 `evolved_score_state`；
  2. **LNS 程序**：`gap_fill(n)` / `x_slice(frac,n)` / `z_cut(frac,n)` /
     `evict_elastic(n)` / `dual_sweep(n)` 组成的有序算子链，生成 `evolved_lns_step`；
- 生成源码只使用 AST 白名单内模块，因此可零信任地交给 `verify_operator_ast` + 子进程沙盒。

输入/输出：
- 输入：随机数发生器（种子确定）、深度/规模上限
- 输出：DSL 树/程序对象、完整 Python 算子源码字符串

被谁调用：
- backend/solver_v2/rsi/gp_evolver.py、tests/test_rsi_cmaes_gp.py
"""
import random
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAX_DEPTH = 4
MAX_NODES = 31

TERMINALS: Tuple[str, ...] = (
    "fill", "remain_frac", "min_dim_ratio", "avg_unit_vol", "top_cap_frac", "ems_gap",
)
BINARY_OPS: Tuple[str, ...] = ("add", "mul", "sub", "max", "min", "gt")

TERMINAL_SOURCE: Dict[str, str] = {
    "fill": "(sum(p.volume for p in placements) / max(container.volume, 1e-9))",
    "remain_frac": (
        "(sum(q for q in remaining_counts.values() if q > 0) / "
        "max(1.0, sum(q for q in remaining_counts.values() if q > 0) + len(placements)))"
    ),
    "min_dim_ratio": (
        "(min([min(sku_map[s].box.x, sku_map[s].box.y, sku_map[s].box.z) "
        "for s, q in remaining_counts.items() if q > 0 and s in sku_map] or [0.0]) / "
        "max(min(container.Lx, container.Ly, container.Lz), 1e-9))"
    ),
    "avg_unit_vol": (
        "(sum(sku_map[s].box.volume for s, q in remaining_counts.items() "
        "if q > 0 and s in sku_map) / max(container.volume, 1e-9))"
    ),
    "top_cap_frac": (
        "(sum(sku_map[s].box.volume * q for s, q in remaining_counts.items() "
        "if q > 0 and s in sku_map and is_top_cap_sku(sku_map[s])) / max(container.volume, 1e-9))"
    ),
    "ems_gap": "(max([e.volume for e in ems_set.spaces] or [0.0]) / max(container.volume, 1e-9))",
}

LNS_OPS: Tuple[str, ...] = ("gap_fill", "x_slice", "z_cut", "evict_elastic", "dual_sweep")
LNS_MAX_OPS = 3
LNS_STEP_RANGE = (60, 200)

_SCORER_HEADER = (
    '"""GP 进化生成的候选状态评分算子（由 rsi/gp_blocks.py 自动生成，勿手改）。"""\n'
    "from backend.solver_v2.engine.objective import score_state\n"
    "from backend.solver_v2.engine.router import is_top_cap_sku\n"
    "\n"
    "\n"
    "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n"
    "    base = score_state(container, placements, remaining_counts, sku_map, ems_set, weights)\n"
)
_LNS_HEADER = (
    '"""GP 进化生成的候选 LNS 算子（由 rsi/gp_blocks.py 自动生成，勿手改）。"""\n'
    "from backend.solver_v2.engine.construct import greedy_rollout\n"
    "from backend.solver_v2.engine.lns import gap_fill_state, rebuild_state_from_placements\n"
    "\n"
    "\n"
    "def evolved_lns_step(placements, container, sku_map, init_rem, rng, weights):\n"
    "    state = rebuild_state_from_placements(container, sku_map, init_rem, placements)\n"
)


# ---------------------------------------------------------------- 表达式树
def tree_depth(node: Any) -> int:
    """计算表达式树深度（终端深度为 1）。"""
    if isinstance(node, str):
        return 1
    if node[0] == "const":
        return 1
    return 1 + max(tree_depth(child) for child in node[1:])


def tree_size(node: Any) -> int:
    """计算表达式树节点数（用于膨胀控制）。"""
    if isinstance(node, str) or node[0] == "const":
        return 1
    return 1 + sum(tree_size(child) for child in node[1:])


def to_source(node: Any) -> str:
    """把表达式树递归渲染为只含白名单名字的 Python 表达式字符串。"""
    if isinstance(node, str):
        return TERMINAL_SOURCE[node]
    if node[0] == "const":
        return f"({float(node[1]):.4f})"
    op = node[0]
    left, right = to_source(node[1]), to_source(node[2])
    if op == "add":
        return f"({left} + {right})"
    if op == "mul":
        return f"({left} * {right})"
    if op == "sub":
        return f"({left} - {right})"
    if op == "max":
        return f"max({left}, {right})"
    if op == "min":
        return f"min({left}, {right})"
    if op == "gt":
        return f"(1.0 if {left} > {right} else 0.0)"
    raise ValueError(f"未知表达式算子: {op!r}")


ANCHOR_TERMINALS: Tuple[str, ...] = ("fill", "remain_frac", "ems_gap")


def _random_subtree(rng: random.Random, depth: int) -> Any:
    """深度受限随机子树（终端概率随深度递增，抑制膨胀）。"""
    if depth >= MAX_DEPTH or (depth > 1 and rng.random() < 0.35):
        return rng.choice(TERMINALS)
    if depth > 1 and rng.random() < 0.10:
        return ("const", round(rng.uniform(-1.0, 1.0), 3))
    op = rng.choice(BINARY_OPS)
    return (op, _random_subtree(rng, depth + 1), _random_subtree(rng, depth + 1))


def random_tree(rng: random.Random, depth: int = 0) -> Any:
    """生成表达式树；根节点强制「锚点终端 + 随机子树」。

    原因：纯随机树极易恒等于 0（例如乘上该场景恒为 0 的 `top_cap_frac`，
    或 `gt` 阈值恒假），导致整个种群评分打平、进化完全失效。
    锚点仅取恒正且随状态变化的终端（fill / remain_frac / ems_gap），
    既保证信号非零，又不限制内部算子的多样性。
    """
    if depth > 0:
        return _random_subtree(rng, depth)
    return ("add", rng.choice(ANCHOR_TERMINALS), _random_subtree(rng, 2))


def _all_nodes(node: Any, out: Optional[List[Any]] = None) -> List[Any]:
    out = out if out is not None else []
    out.append(node)
    if not isinstance(node, str) and node[0] != "const":
        for child in node[1:]:
            _all_nodes(child, out)
    return out


def _rebuild(node: Any, target_id: int, replacement: Any) -> Any:
    """按「节点对象身份」把 target 子树替换为 replacement（不可变树结构）。"""
    if id(node) == target_id:
        return replacement
    if isinstance(node, str) or node[0] == "const":
        return node
    return (node[0],) + tuple(_rebuild(c, target_id, replacement) for c in node[1:])


def crossover(parent_a: Any, parent_b: Any, rng: random.Random) -> Any:
    """单点子树交叉，并做深度/节点膨胀控制（超限则回退父本）。"""
    nodes_a = _all_nodes(parent_a)
    nodes_b = _all_nodes(parent_b)
    target = rng.choice(nodes_a)
    donor = rng.choice(nodes_b)
    child = _rebuild(parent_a, id(target), donor)
    if tree_depth(child) > MAX_DEPTH or tree_size(child) > MAX_NODES:
        return parent_a
    return child


def mutate(node: Any, rng: random.Random) -> Any:
    """随机子树替换式变异，同样受深度/节点上限约束。"""
    nodes = _all_nodes(node)
    target = rng.choice(nodes)
    donor = random_tree(rng, depth=0) if rng.random() < 0.5 else rng.choice(TERMINALS)
    child = _rebuild(node, id(target), donor)
    if tree_depth(child) > MAX_DEPTH or tree_size(child) > MAX_NODES:
        return node
    return child


def build_scorer_source(tree: Any, alpha: float = 200.0) -> str:
    """由表达式树生成完整 `evolved_score_state` 算子源码（AST 白名单可过）。"""
    body = (
        f"    signal = {to_source(tree)}\n"
        f"    return base + {float(alpha):.4f} * signal\n"
    )
    return _SCORER_HEADER + body


# ---------------------------------------------------------------- LNS 程序
LnsOp = Tuple[Any, ...]


def random_lns_program(rng: random.Random, max_ops: int = LNS_MAX_OPS) -> List[LnsOp]:
    """随机生成 LNS 原语链（1..max_ops 步）。"""
    ops: List[LnsOp] = []
    for _ in range(rng.randint(1, max(1, int(max_ops)))):
        kind = rng.choice(LNS_OPS)
        steps = rng.randint(*LNS_STEP_RANGE)
        if kind in ("x_slice", "z_cut"):
            ops.append((kind, round(rng.uniform(0.35, 0.85), 3), steps))
        else:
            ops.append((kind, steps))
    return ops


def lns_crossover(program_a: Sequence[LnsOp], program_b: Sequence[LnsOp], rng: random.Random) -> List[LnsOp]:
    """LNS 程序单点交叉（按算子链切分，保持顺序语义）。"""
    cut_a = rng.randint(0, len(program_a))
    cut_b = rng.randint(0, len(program_b))
    child = list(program_a[:cut_a]) + list(program_b[cut_b:])
    return child[:LNS_MAX_OPS] or list(program_a)


def lns_mutate(program: Sequence[LnsOp], rng: random.Random) -> List[LnsOp]:
    """LNS 程序变异：替换/插入/删除一个原语，长度受限。"""
    ops = list(program)
    action = rng.random()
    if action < 0.4 and ops:
        ops[rng.randrange(len(ops))] = random_lns_program(rng, 1)[0]
    elif action < 0.75 and len(ops) < LNS_MAX_OPS:
        ops.insert(rng.randint(0, len(ops)), random_lns_program(rng, 1)[0])
    elif len(ops) > 1:
        ops.pop(rng.randrange(len(ops)))
    return ops or list(program)


def _render_lns_op(op: Sequence[Any]) -> str:
    kind = op[0]
    if kind == "gap_fill":
        return f"    gap_fill_state(state, max_steps={int(op[1])}, strict_tipping=True)\n"
    if kind == "x_slice":
        frac, steps = float(op[1]), int(op[2])
        return (
            f"    _cut = float(container.Lx) * {frac:.4f}\n"
            "    state = rebuild_state_from_placements(container, sku_map, init_rem, "
            "[p for p in state.placements if p.min_x < _cut - 1e-9])\n"
            f'    greedy_rollout(state, ems_strategy="xzy", rank_mode="wall", strict_tipping=True, max_steps={steps})\n'
        )
    if kind == "z_cut":
        frac, steps = float(op[1]), int(op[2])
        return (
            f"    _cut = float(container.Lz) * {frac:.4f}\n"
            "    state = rebuild_state_from_placements(container, sku_map, init_rem, "
            "[p for p in state.placements if p.min_z < _cut - 1e-9])\n"
            f'    greedy_rollout(state, ems_strategy="xzy", rank_mode="volume", strict_tipping=True, max_steps={steps})\n'
        )
    if kind == "evict_elastic":
        return (
            "    state = rebuild_state_from_placements(container, sku_map, init_rem, "
            "[p for p in state.placements if not sku_map[p.sku_id].quantity.is_elastic])\n"
            f'    greedy_rollout(state, ems_strategy="dbl", rank_mode="volume", strict_tipping=True, max_steps={int(op[1])})\n'
        )
    if kind == "dual_sweep":
        steps = int(op[1])
        return (
            "    _snap = list(state.placements)\n"
            f'    greedy_rollout(state, ems_strategy="xzy", rank_mode="volume", strict_tipping=True, max_steps={steps})\n'
            "    _alt = rebuild_state_from_placements(container, sku_map, init_rem, _snap)\n"
            f'    greedy_rollout(_alt, ems_strategy="dbl", rank_mode="wall", strict_tipping=True, max_steps={steps})\n'
            "    if sum(p.volume for p in _alt.placements) > sum(p.volume for p in state.placements):\n"
            "        state = _alt\n"
        )
    raise ValueError(f"未知 LNS 原语: {kind!r}")


def build_lns_source(program: Sequence[LnsOp]) -> str:
    """由 LNS 原语链生成完整 `evolved_lns_step` 算子源码。"""
    body = "".join(_render_lns_op(op) for op in program)
    return _LNS_HEADER + body + "    return list(state.placements)\n"
