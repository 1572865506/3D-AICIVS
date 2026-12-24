"""
CPU 自博弈教师采样器（Expert Iteration 的「教师」侧）。

用途：
- 以**大预算 + 温度采样探索**的确定性贪心教师跑题，逐步记录
  「状态特征（v4 默认 74 维 = 68 维基础 + 6 维 Niche One-Hot）× 候选块动作特征 16 维
  × 教师实际选中下标 × 回合终局利用率 × 该题紧上界利用率」；
- 分片写入 `data/rsi/selfplay/gen_XXXX/<case_id>.npz`
  （states / actions / mask / labels / returns / ub_util_pct），
  供 PC 端 PyTorch 训练 Policy-Value 网络（生产 Mac 端不训练、只推理）；
- 多进程并行采样（`spawn`），种子确定、分片幂等覆盖；
- 特征版本可用 `RSI_PV_FEATURE_VERSION=3`（v4，默认）/ `2`（v3 旧口径）切换。

输入/输出：
- 输入：niche、case 列表、当前冠军基因组、阈值/温度/样本上限、代标签
- 输出：采样统计（case 数、样本数、平均利用率、分片路径列表）

被谁调用：
- backend/solver_v2/rsi/selfplay_loop.py、daemon.py、scripts/rsi_offline_cli.py
"""
import concurrent.futures as cf
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import random
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.blocks import gen_blocks
from backend.solver_v2.engine.bounds import compute_bounds
from backend.solver_v2.engine.construct import PlacementState
from backend.solver_v2.engine.router import extract_manifest_features
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.rsi.features_v2 import (
    ACTION_DIM,
    FEATURE_VERSION_V4,
    STATE_DIM,
    extract_action_matrix,
    extract_state_features_v2,
    extract_state_features_v4,
)
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.offline_config import OfflineConfig
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR

_MAX_CANDIDATES = 10


def _feature_version_from_env() -> int:
    try:
        value = int(os.environ.get("RSI_PV_FEATURE_VERSION") or FEATURE_VERSION_V4)
    except (TypeError, ValueError):
        value = FEATURE_VERSION_V4
    return FEATURE_VERSION_V4 if value >= FEATURE_VERSION_V4 else 2


def _softmax(values: Sequence[float], temperature: float) -> List[float]:
    scaled = [float(v) / max(temperature, 1e-6) for v in values]
    peak = max(scaled) if scaled else 0.0
    exps = [math.exp(v - peak) for v in scaled]
    total = sum(exps) or 1.0
    return [v / total for v in exps]


def _sample_order(n: int, prior: Optional[Sequence[float]], temperature: float,
                  rng: random.Random) -> List[int]:
    """按教师先验 + 温度进行无放回采样排序（temperature<=0 退化为确定性贪心序）。"""
    if n <= 1:
        return [0]
    if prior is None or temperature <= 0.0:
        base = list(prior) if prior is not None else [0.0] * n
        return sorted(range(n), key=lambda i: (-float(base[i]), i))
    probs = _softmax(prior, temperature)
    order: List[int] = []
    pool = list(range(n))
    weights = list(probs)
    while pool:
        point = rng.random() * sum(weights)
        acc, picked = 0.0, len(pool) - 1
        for idx, w in enumerate(weights):
            acc += w
            if point <= acc:
                picked = idx
                break
        order.append(pool.pop(picked))
        weights.pop(picked)
    return order


def teacher_rollout(
    state: PlacementState,
    *,
    ems_strategy: str = "xzy",
    rank_mode: str = "volume",
    max_steps: int = 400,
    max_candidates: int = _MAX_CANDIDATES,
    temperature: float = 0.5,
    policy_fn=None,
    rng: Optional[random.Random] = None,
    exec_budget: Optional[ExecutionBudget] = None,
    max_samples: int = 64,
    niche: Optional[str] = None,
    feature_version: int = FEATURE_VERSION_V4,
) -> List[Dict[str, Any]]:
    """执行一次确定性教师回合，返回轨迹样本（状态、候选动作、教师选择）。"""
    rng = rng or random.Random(42)
    records: List[Dict[str, Any]] = []
    dead_ems: set = set()
    el_unlocked = not state.has_rigid_remaining()
    use_v4 = int(feature_version) >= FEATURE_VERSION_V4

    for _ in range(max_steps):
        if exec_budget is not None and exec_budget.exhausted:
            break
        if len(records) >= max_samples:
            break
        allow_el = el_unlocked or (not state.has_rigid_remaining())
        md = state.min_rem_dim(rigid_only=not allow_el)
        if md <= 0.0:
            if not allow_el and state.has_elastic_remaining():
                el_unlocked = True
                dead_ems.clear()
                continue
            break
        placed = False
        for ems in state.ems.candidates(k=len(state.ems), min_dim=md, strategy=ems_strategy):
            if ems in dead_ems:
                continue
            blocks = gen_blocks(
                state.remaining, ems, state.container, state.placements,
                sku_map=state.sku_map, max_blocks=max_candidates, used_weight=state.weight,
                rank_mode=rank_mode, enable_composite=True, allow_elastic=allow_el,
                placed_counts=state.placed_counts, strict_tipping=True,
            )
            if not blocks:
                continue
            blocks = list(blocks[:max_candidates])
            features = extract_action_matrix(state, ems, blocks)
            prior = policy_fn(state, ems, blocks) if policy_fn is not None else None
            if use_v4:
                state_vec = extract_state_features_v4(state, state.container, state.sku_map, niche)
            else:
                state_vec = extract_state_features_v2(state, state.container, state.sku_map)
            chosen = None
            for idx in _sample_order(len(blocks), prior, temperature, rng):
                if state.try_commit_block(ems, blocks[idx], strict_tipping=True):
                    chosen = int(idx)
                    break
            if chosen is None:
                dead_ems.add(ems)
                continue
            records.append({"state": state_vec, "actions": features, "label": chosen})
            placed = True
            break
        if not placed:
            if not allow_el and state.has_elastic_remaining():
                el_unlocked = True
                dead_ems.clear()
                continue
            break
    return records


def _pack(records: Sequence[Dict[str, Any]], final_util: float,
          ub_util_pct: float = 100.0) -> Dict[str, np.ndarray]:
    """把变长候选集填充成定长数组（actions/mask），并写入价值目标与紧上界。"""
    n = len(records)
    kmax = max([len(r["actions"]) for r in records] or [1])
    state_dim = len(records[0]["state"]) if records else STATE_DIM
    states = np.zeros((n, state_dim), dtype=np.float32)
    actions = np.zeros((n, kmax, ACTION_DIM), dtype=np.float32)
    mask = np.zeros((n, kmax), dtype=np.float32)
    labels = np.zeros((n,), dtype=np.int64)
    for i, rec in enumerate(records):
        states[i] = np.asarray(rec["state"], dtype=np.float32)
        for j, feat in enumerate(rec["actions"]):
            actions[i, j] = np.asarray(feat, dtype=np.float32)
            mask[i, j] = 1.0
        labels[i] = int(rec["label"])
    returns = np.full((n,), float(final_util), dtype=np.float32)
    ub = np.full((n,), float(ub_util_pct), dtype=np.float32)
    return {"states": states, "actions": actions, "mask": mask, "labels": labels,
            "returns": returns, "ub_util_pct": ub}


def _worker_task(task: Dict[str, Any]) -> Dict[str, Any]:
    """单 case 采样任务：构造状态 → 教师回合 → 落盘 npz 分片。"""
    case, genome_dict = task["case"], task["genome"]
    try:
        genome = SolverGenome.from_dict(genome_dict)
        niche = task.get("niche") or genome.niche
        container = InputAdapter.parse_container(case["container"])
        skus = InputAdapter.parse_cargo_list(case["manifest"])
        features = extract_manifest_features(container, skus)
        route = genome.to_route_plan(budget_s=float(task["budget_s"]), features=features)
        sku_map = {s.sku_id: s for s in skus}
        init_rem = {s.sku_id: int(s.quantity.required) for s in skus if int(s.quantity.required) > 0}
        state = PlacementState(container, sku_map, init_rem)
        policy_fn = None
        policy_id = task.get("policy_id")
        if policy_id:
            from backend.solver_v2.rsi.nn_infer import load_policy_hook_from_dir

            policy_fn = load_policy_hook_from_dir(
                Path(task["data_dir"]), policy_id, beta=1.5, niche=niche)
        budget = ExecutionBudget(
            max_steps=int(task["max_steps"]) * 4, wall_timeout_s=float(task["budget_s"]) * 2.5,
            deterministic=True, wall_factor=10.0,
        )
        records = teacher_rollout(
            state, ems_strategy=task["ems_strategy"], rank_mode=task["rank_mode"],
            max_steps=int(task["max_steps"]), temperature=float(task["temperature"]),
            policy_fn=policy_fn, rng=random.Random(int(task["seed"])),
            exec_budget=budget, max_samples=int(task["max_samples"]),
            niche=niche,
            feature_version=int(task.get("feature_version") or FEATURE_VERSION_V4),
        )
        util = 100.0 * sum(p.volume for p in state.placements) / max(float(container.volume), 1e-9)
        ub_util = float(compute_bounds(container, skus).ub_util_pct)
        out_path = Path(task["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        arrays = _pack(records, util, ub_util)
        np.savez_compressed(out_path, **arrays)
        return {
            "ok": True, "case_id": case.get("case_id"), "samples": len(records),
            "utilization_pct": round(util, 4), "path": str(out_path),
        }
    except Exception as exc:  # noqa: BLE001 - 单 case 失败不影响其它分片
        return {"ok": False, "case_id": case.get("case_id"), "samples": 0,
                "error": f"{type(exc).__name__}: {exc}"}


class SelfPlaySampler:
    """多进程自博弈教师采样器（分片落盘，供 PyTorch 侧流式训练）。"""

    def __init__(self, config: Optional[OfflineConfig] = None, *, workers: Optional[int] = None) -> None:
        self.config = config or OfflineConfig.from_env()
        self.data_dir = Path(self.config.data_dir)
        self.selfplay_dir = self.data_dir / "selfplay"
        self.workers = int(workers if workers is not None else self.config.resolved_workers())

    def sample(
        self,
        niche: str,
        cases: Sequence[Dict[str, Any]],
        genome: SolverGenome,
        *,
        generation_tag: Optional[int] = None,
        shard_tag: Optional[int] = None,
        max_steps: Optional[int] = None,
        budget_s: Optional[float] = None,
        temperature: float = 0.5,
        max_samples: int = 64,
        ems_strategy: str = "xzy",
        rank_mode: str = "volume",
        seed: int = 42,
        feature_version: Optional[int] = None,
        progress_cb=None,
    ) -> Dict[str, Any]:
        """对一个场景的题目集合并行采样，返回统计与分片列表。"""
        # shard_tag 优先（daemon 传周期号），保证每个周期独立落盘、回放池可累积
        gen_num = int(shard_tag if shard_tag is not None else
                      (generation_tag if generation_tag is not None else genome.generation))
        fv = int(feature_version if feature_version is not None else _feature_version_from_env())
        base_dir = self.selfplay_dir / f"gen_{gen_num:04d}" / niche
        tasks = []
        for i, case in enumerate(cases):
            tasks.append({
                "case": case, "genome": genome.to_dict(), "data_dir": str(self.data_dir),
                "niche": niche, "feature_version": fv,
                "max_steps": int(max_steps if max_steps is not None else self.config.max_steps),
                "budget_s": float(budget_s if budget_s is not None else self.config.budget_s),
                "temperature": float(temperature), "max_samples": int(max_samples),
                "ems_strategy": ems_strategy, "rank_mode": rank_mode,
                "seed": int(seed) + i * 37, "policy_id": getattr(genome.operators, "policy_id", None),
                "out_path": str(base_dir / f"{case.get('case_id', f'case{i}')}.npz"),
            })
        if not tasks:
            return {"niche": niche, "gen": gen_num, "cases": 0, "samples": 0, "shards": [], "avg_utilization_pct": 0.0}
        results = []
        total = len(tasks)
        if self.workers <= 1:
            for idx, task in enumerate(tasks, 1):
                results.append(_worker_task(task))
                if progress_cb is not None:
                    progress_cb(idx / total, f"自博弈采样 {idx}/{total}")
        else:
            with cf.ProcessPoolExecutor(
                max_workers=min(self.workers, len(tasks)), mp_context=mp.get_context("spawn"),
            ) as pool:
                futures = [pool.submit(_worker_task, t) for t in tasks]
                for idx, fut in enumerate(cf.as_completed(futures), 1):
                    results.append(fut.result())
                    if progress_cb is not None:
                        progress_cb(idx / total, f"自博弈采样 {idx}/{total}")
        ok = [r for r in results if r.get("ok")]
        utils = [float(r["utilization_pct"]) for r in ok]
        summary = {
            "niche": niche,
            "gen": gen_num,
            "cases": len(ok),
            "failed": len(results) - len(ok),
            "samples": int(sum(int(r["samples"]) for r in ok)),
            "avg_utilization_pct": round(sum(utils) / len(utils), 4) if utils else 0.0,
            "shards": [r["path"] for r in ok],
            "errors": [r["error"] for r in results if not r.get("ok")],
        }
        manifest = base_dir / "manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary


def default_selfplay_dir(data_dir: Optional[Path] = None) -> Path:
    """返回自博弈分片根目录（默认 data/rsi/selfplay）。"""
    return Path(data_dir or DEFAULT_RSI_DATA_DIR) / "selfplay"
