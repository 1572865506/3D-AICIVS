"""
Anytime 迭代加宽束搜索（R2：Iterative-Doubling Beam Search + Rollout 前瞻估值）。

用途：
- 实现宽度序列 1 → 2 → 4 的迭代加宽束搜索，彻底根治低利用率实例早停问题；
- 评估部分解时，对每个候选分支运行极速贪心 Rollout 前瞻估值，用终局综合评分
  （而非短视的局部体积）引导束扩展，同时将所有完整 Rollout 解收入候选池；
- 禁止因局部停滞而早停：除非 100% 装完或空间填充 >= 99.2%，否则必须完整执行
  全部迭代加宽轮次；
- 100% 确定性：由固定宽度序列、深度与最大步数主导，显式消费 seed，墙钟仅作极端兜底。

输入/输出：
- 输入：ContainerSpec, sku_map, init_rem, RoutePlan, seed, hard_deadline 等
- 输出：List[Tuple[float, float, PlacementState]]（完整 Rollout 候选解列表）

被谁调用：
- backend/solver_v2/engine/construct.py、tests/test_r2_r3_idbeam_composite.py
"""
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.construct import PlacementState, greedy_rollout
from backend.solver_v2.engine.objective import score_state
from backend.solver_v2.engine.router import RoutePlan
from backend.solver_v2.engine.step_budget import ExecutionBudget

_NEAR_PERFECT_FILL = 0.992


def is_truly_complete(state: PlacementState, container: ContainerSpec) -> bool:
    """判定当前状态是否已达绝对完备（100% 装完或空间填充 >= 99.2%），仅此时允许提前结束。"""
    if not state.has_rigid_remaining() and not state.has_elastic_remaining():
        return True
    c_vol = max(float(container.volume), 1e-9)
    placed_vol = sum(p.volume for p in state.placements)
    return (placed_vol / c_vol) >= _NEAR_PERFECT_FILL


def _state_signature(state: PlacementState) -> Tuple[int, float, Tuple[Tuple[str, int], ...]]:
    """计算部分装柜状态的轻量去重签名，防止束宽退化为重复分支。"""
    vol = round(sum(p.volume for p in state.placements), 3)
    counts = tuple(sorted((sid, c) for sid, c in state.placed_counts.items() if c > 0))
    return (len(state.placements), vol, counts)


def _run_single_beam_round(
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    init_rem: Dict[str, int],
    *,
    width: int,
    depth: int,
    branch_k: int,
    ems_strategy: str,
    rank_mode: str,
    enable_composite: bool,
    rollout_steps: int,
    route: RoutePlan,
    rng: random.Random,
    hard_deadline: Optional[float],
    candidates: List[Tuple[float, float, PlacementState]],
    best_vol_ratio: List[float],
    block_generator_fn: Optional[Callable[..., Any]] = None,
    state_scorer_fn: Optional[Callable[..., float]] = None,
    value_pruner_fn: Optional[Callable[..., float]] = None,
    trajectory_recorder: Optional[Callable[..., None]] = None,
    exec_budget: Optional[ExecutionBudget] = None,
    block_policy_fn: Optional[Callable[..., List[float]]] = None,
) -> bool:
    """执行单轮固定宽度束搜索，返回是否已触发完备停止条件。"""
    gen_fn = block_generator_fn or gen_blocks
    score_fn = state_scorer_fn or score_state
    beam: List[PlacementState] = [PlacementState(container, sku_map, init_rem)]
    c_vol = max(float(container.volume), 1e-9)

    for _d in range(depth):
        if exec_budget is not None and exec_budget.exhausted:
            break
        if hard_deadline is not None and time.perf_counter() >= hard_deadline:
            break
        if not beam:
            break

        next_pool: List[Tuple[float, float, PlacementState]] = []
        seen_sigs = set()

        for node in beam:
            if exec_budget is not None and exec_budget.exhausted:
                break
            allow_el = not node.has_rigid_remaining()
            md = node.min_rem_dim(rigid_only=not allow_el)
            if md <= 0.0:
                if not allow_el and node.has_elastic_remaining():
                    allow_el = True
                    md = node.min_rem_dim(rigid_only=False)
                if md <= 0.0:
                    continue

            expanded = 0
            k_ems = 3 if width <= 2 else 2
            ems_list = node.ems.candidates(k=k_ems, min_dim=md, strategy=ems_strategy)
            for ems in ems_list:
                if exec_budget is not None and exec_budget.exhausted:
                    break
                blocks = gen_fn(
                    node.remaining,
                    ems,
                    container,
                    node.placements,
                    sku_map=sku_map,
                    max_blocks=max(6, branch_k * 2),
                    used_weight=node.weight,
                    rank_mode=rank_mode,
                    enable_composite=enable_composite,
                    allow_elastic=allow_el,
                    placed_counts=node.placed_counts,
                    diverse=True,
                    strict_tipping=True,
                )
                if block_policy_fn is not None and blocks:
                    try:
                        _lg = block_policy_fn(node, ems, blocks)
                        blocks = [blocks[i] for i in sorted(range(len(blocks)), key=lambda i: (-float(_lg[i]), i))]
                    except Exception:
                        pass
                for blk in blocks:
                    if exec_budget is not None and not exec_budget.consume(1):
                        break
                    if hard_deadline is not None and time.perf_counter() >= hard_deadline:
                        break
                    child = node.clone()
                    if not child.try_commit_block(ems, blk, strict_tipping=True):
                        continue
                    sig = _state_signature(child)
                    if sig in seen_sigs:
                        continue
                    seen_sigs.add(sig)

                    # 极速贪心 Rollout 前瞻估值：评估剩余空间可装体积与终局综合质量
                    roll = child.clone()
                    greedy_rollout(
                        roll,
                        ems_strategy=ems_strategy,
                        rank_mode=rank_mode,
                        strict_tipping=True,
                        max_steps=rollout_steps,
                        hard_deadline=hard_deadline,
                        max_ems_try=4,
                        max_blocks=8,
                        enable_composite=False,
                        block_generator_fn=gen_fn,
                        exec_budget=exec_budget,
                    )
                    sc = score_fn(container, roll.placements, roll.remaining, sku_map, roll.ems, route.weights)
                    if trajectory_recorder is not None:
                        trajectory_recorder(child, roll, sc)
                    beam_rank = sc
                    if value_pruner_fn is not None:
                        beam_rank = sc + float(value_pruner_fn(child, container, sku_map))
                    tie = rng.random()
                    candidates.append((sc, tie, roll))
                    next_pool.append((beam_rank, rng.random(), child))

                    vol_ratio = sum(p.volume for p in roll.placements) / c_vol
                    if vol_ratio > best_vol_ratio[0]:
                        best_vol_ratio[0] = vol_ratio
                    if is_truly_complete(roll, container):
                        return True

                    expanded += 1
                    if expanded >= branch_k:
                        break
                if expanded >= branch_k:
                    break

        if not next_pool:
            break
        next_pool.sort(key=lambda item: (item[0], item[1]), reverse=True)
        beam = [st for _, _, st in next_pool[:width]]

    return False


def run_id_beam_search(
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    init_rem: Dict[str, int],
    route: RoutePlan,
    *,
    seed: int = 42,
    hard_deadline: Optional[float] = None,
    initial_candidates: Optional[Sequence[Tuple[float, float, PlacementState]]] = None,
    block_generator_fn: Optional[Callable[..., Any]] = None,
    state_scorer_fn: Optional[Callable[..., float]] = None,
    value_pruner_fn: Optional[Callable[..., float]] = None,
    trajectory_recorder: Optional[Callable[..., None]] = None,
    exec_budget: Optional[ExecutionBudget] = None,
    block_policy_fn: Optional[Callable[..., List[float]]] = None,
) -> List[Tuple[float, float, PlacementState]]:
    """
    执行 Anytime 迭代加宽束搜索（宽度序列默认 1 → 2 → 4）。

    特性：
    - 除非已有初始解或新解达成完备条件（100% 装完或利用率 >= 99.2%），绝不因停滞早停；
    - 每轮加宽自动切换互补的 (EMS 排序, 块评分模式)，充分覆盖墙体/深底左/体积/复合构型；
    - 同 (instance, seed, budget) 100% 逐字节确定。
    """
    candidates: List[Tuple[float, float, PlacementState]] = list(initial_candidates) if initial_candidates else []
    c_vol = max(float(container.volume), 1e-9)

    best_vol_ratio = [0.0]
    for _, _, st in candidates:
        vr = sum(p.volume for p in st.placements) / c_vol
        if vr > best_vol_ratio[0]:
            best_vol_ratio[0] = vr
        if is_truly_complete(st, container):
            return candidates

    rng = random.Random(int(seed) ^ 0x1D8E)
    widths: Tuple[int, ...] = getattr(route, "beam_widths", (1, 2, 4))
    mode_cycle = (
        (route.primary_ems_strategy, route.primary_rank_mode, route.enable_composite),
        ("dbl", "volume", False),
        ("xzy", "volume", route.enable_composite),
        ("dbl", "wall", False),
    )

    for round_idx, width in enumerate(widths):
        if exec_budget is not None and exec_budget.exhausted:
            break
        if hard_deadline is not None and time.perf_counter() >= hard_deadline:
            break
        ems_strat, rmode, use_comp = mode_cycle[round_idx % len(mode_cycle)]
        # 宽度越小深度略深、宽度越大保持受控深度，确保固定步数确定性且不超预算
        depth = max(2, route.beam_depth if width <= 2 else max(2, route.beam_depth - 1))
        branch_k = max(2, route.branch_k if width <= 2 else max(2, route.branch_k - 1))
        roll_steps = max(70, int(route.rollout_max_steps * (0.65 if width <= 2 else 0.55)))

        done = _run_single_beam_round(
            container,
            sku_map,
            init_rem,
            width=int(width),
            depth=depth,
            branch_k=branch_k,
            ems_strategy=ems_strat,
            rank_mode=rmode,
            enable_composite=use_comp,
            rollout_steps=roll_steps,
            route=route,
            rng=rng,
            hard_deadline=hard_deadline,
            candidates=candidates,
            best_vol_ratio=best_vol_ratio,
            block_generator_fn=block_generator_fn,
            state_scorer_fn=state_scorer_fn,
            value_pruner_fn=value_pruner_fn,
            trajectory_recorder=trajectory_recorder,
            exec_budget=exec_budget,
            block_policy_fn=block_policy_fn,
        )
        if done:
            break

    return candidates
