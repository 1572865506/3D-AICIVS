"""
离线多进程并行评测内核（ParallelEvaluator）。

用途：
- 用 `ProcessPoolExecutor`（`spawn` 上下文，兼容 Windows/WSL2/macOS）并行评测
  「基因组 × 用例」矩阵，把 12 核 i7 的吞吐从单进程 1× 拉到 6× 以上；
- worker 进程初始化时预热算子注册表与剪枝模型缓存，避免每任务重复编译；
- 聚合前按 `case_id` 排序，使 `FitnessScore` 与进程调度顺序、并发度完全无关；
- 单 case 抛异常 / 超时 / 进程崩溃时记为该 case **无效**（`is_valid=False`），
  绝不静默丢弃，保证三道门禁不会因缺题被“刷过”。

输入/输出：
- 输入：`SolverGenome`、case_dict 列表、步数/挂钟预算
- 输出：按 case_id 排序的单用例记录列表 + 聚合 `FitnessScore`

被谁调用：
- backend/solver_v2/rsi/tuner.py、cmaes.py、daemon.py、selfplay.py、sync_bundle.py、
  scripts/rsi_offline_cli.py、tests/test_rsi_parallel_determinism.py
"""
import concurrent.futures as cf
import math
import multiprocessing as mp
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.rsi.constitution import FitnessScore, compute_suite_fitness
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.offline_config import OfflineConfig
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR, OperatorRegistry

_WORKER_REGISTRY: Optional[OperatorRegistry] = None
_WORKER_DATA_DIR: Optional[str] = None


def _worker_init(data_dir: str) -> None:
    """worker 进程初始化：构建注册表并预热内置算子/剪枝模型加载路径。"""
    global _WORKER_REGISTRY, _WORKER_DATA_DIR
    _WORKER_DATA_DIR = str(data_dir)
    registry = OperatorRegistry(data_dir=Path(data_dir))
    for op_type, op_id in (
        ("block", "seed_blocks_v1"),
        ("scorer", "seed_scorer_v1"),
        ("lns", "seed_lns_v1"),
    ):
        registry.load_callable(op_type, op_id)
    _WORKER_REGISTRY = registry


def _ensure_worker(data_dir: str) -> OperatorRegistry:
    """惰性初始化当前进程的注册表（串行模式与 spawn worker 共用同一入口）。"""
    global _WORKER_REGISTRY, _WORKER_DATA_DIR
    if _WORKER_REGISTRY is None or _WORKER_DATA_DIR != str(data_dir):
        _worker_init(str(data_dir))
    assert _WORKER_REGISTRY is not None
    return _WORKER_REGISTRY


def _invalid_record(case: Dict[str, Any], reason: str) -> Dict[str, Any]:
    """构造一条「无效」评测记录（字段与正常记录同构，聚合口径完全一致）。"""
    return {
        "case_id": str(case.get("case_id", "unknown")),
        "niche": str(case.get("family") or "unknown"),
        "container": str((case.get("container") or {}).get("code") or "unknown"),
        "sku_count": int(len(case.get("manifest") or [])),
        "placed_count": 0,
        "utilization_pct": 0.0,
        "ub_util_pct": 0.0,
        "gap_to_ub_pct": 100.0,
        "binding": "unknown",
        "rigid_fulfillment_pct": 0.0,
        "starved_rigid_count": 1,
        "priority_inversion": False,
        "hard_violations": 0,
        "is_valid": False,
        "reasons": [reason],
        "steps_used": 0,
        "runtime_s": 0.0,
        "placements": [],
    }


def _worker_task(task: Dict[str, Any]) -> Dict[str, Any]:
    """worker 侧单任务：反序列化基因组后运行确定性评测，异常一律转为无效记录。"""
    data_dir = str(task["data_dir"])
    registry = _ensure_worker(data_dir)
    case = task["case"]
    try:
        genome = SolverGenome.from_dict(task["genome"])
        t0 = time.perf_counter()
        rec = evaluate_case_with_genome(
            case,
            genome,
            registry,
            max_steps=int(task["max_steps"]),
            budget_s=float(task["budget_s"]),
            seed=int(task["seed"]),
            deterministic=bool(task["deterministic"]),
            wall_factor=float(task["wall_factor"]),
        )
        wall = round(time.perf_counter() - t0, 4)
        rec["wall_runtime_s"] = wall
        # 确定性模式下 runtime_s 置零，保证 FitnessScore 逐字段可复现
        rec["runtime_s"] = 0.0 if bool(task["deterministic"]) else wall
        return rec
    except Exception as exc:  # noqa: BLE001 - 任何异常都必须落成无效记录
        return _invalid_record(case, f"WORKER_ERROR:{type(exc).__name__}:{str(exc)[:160]}")


def stable_sort_records(records: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 case_id 稳定升序排序，消除并发完成顺序带来的非确定性。"""
    return sorted(records, key=lambda r: str(r.get("case_id", "")))


class ParallelEvaluator:
    """确定性多进程评测器（同输入同参数 100% 可复现）。"""

    def __init__(
        self,
        config: Optional[OfflineConfig] = None,
        registry: Optional[OperatorRegistry] = None,
        *,
        workers: Optional[int] = None,
        deterministic: Optional[bool] = None,
        max_steps: Optional[int] = None,
        budget_s: Optional[float] = None,
        seed: Optional[int] = None,
        case_timeout_s: Optional[float] = None,
    ) -> None:
        self.config = config or OfflineConfig.from_env()
        self.registry = registry or OperatorRegistry(data_dir=self.config.data_dir)
        self.data_dir = Path(self.registry.data_dir)
        # workers<=0 一律解释为「自动」= cpu_count-2；此前 0 会被当成 1 而静默退化为串行
        requested = workers if workers is not None else self.config.resolved_workers()
        self.workers = int(requested) if int(requested) > 0 else self.config.resolved_workers()
        self.deterministic = bool(
            self.config.deterministic if deterministic is None else deterministic
        )
        self.max_steps = int(max_steps if max_steps is not None else self.config.max_steps)
        self.budget_s = float(budget_s if budget_s is not None else self.config.budget_s)
        self.seed = int(seed if seed is not None else self.config.seed)
        self.case_timeout_s = float(
            case_timeout_s if case_timeout_s is not None else self.config.case_timeout_s
        )
        self.wall_factor = float(self.config.wall_factor)
        self._pool: Optional[cf.ProcessPoolExecutor] = None
        self._closed = False

    # ---------------- 进程池生命周期 ----------------
    def _ensure_pool(self) -> cf.ProcessPoolExecutor:
        if self._pool is None:
            self._pool = cf.ProcessPoolExecutor(
                max_workers=max(1, self.workers),
                mp_context=mp.get_context("spawn"),
                initializer=_worker_init,
                initargs=(str(self.data_dir),),
            )
        return self._pool

    def close(self) -> None:
        """关闭进程池（幂等）。"""
        self._closed = True
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None

    def __enter__(self) -> "ParallelEvaluator":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - 解释器退出兜底
        try:
            self.close()
        except Exception:
            pass

    # ---------------- 任务构造与派发 ----------------
    def _build_tasks(
        self,
        pairs: Sequence[Tuple[SolverGenome, Sequence[Dict[str, Any]]]],
        *,
        max_steps: Optional[int],
        budget_s: Optional[float],
        seed: Optional[int],
    ) -> List[Dict[str, Any]]:
        tasks: List[Dict[str, Any]] = []
        for genome, cases in pairs:
            g_dict = genome.to_dict()
            for case in cases:
                tasks.append({
                    "genome": g_dict,
                    "case": case,
                    "max_steps": int(max_steps if max_steps is not None else self.max_steps),
                    "budget_s": float(budget_s if budget_s is not None else self.budget_s),
                    "seed": int(seed if seed is not None else self.seed),
                    "deterministic": self.deterministic,
                    "wall_factor": self.wall_factor,
                    "data_dir": str(self.data_dir),
                })
        return tasks

    def _dispatch(self, tasks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """并行执行任务；未完成/超时任务按 case 记为无效，保证结果张量与任务数等长。"""
        if not tasks:
            return []
        if self.workers <= 1:
            _worker_init(str(self.data_dir))
            return [_worker_task(t) for t in tasks]

        pool = self._ensure_pool()
        futures = [pool.submit(_worker_task, t) for t in tasks]
        batches = max(1, math.ceil(len(tasks) / max(1, self.workers)))
        timeout_s = max(1.0, self.case_timeout_s) * batches + 30.0
        done, not_done = cf.wait(futures, timeout=timeout_s)
        records: List[Dict[str, Any]] = []
        for fut, task in zip(futures, tasks):
            if fut in not_done:
                fut.cancel()
                records.append(_invalid_record(task["case"], "TIMEOUT"))
                continue
            try:
                records.append(fut.result())
            except Exception as exc:  # noqa: BLE001 - 崩溃的 worker 也必须有记录
                records.append(
                    _invalid_record(task["case"], f"POOL_ERROR:{type(exc).__name__}:{str(exc)[:160]}")
                )
        return records

    # ---------------- 对外评测接口 ----------------
    def evaluate_suite(
        self,
        genome: SolverGenome,
        cases: Sequence[Dict[str, Any]],
        *,
        max_steps: Optional[int] = None,
        budget_s: Optional[float] = None,
        seed: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], FitnessScore]:
        """评测「单个基因组 × 一组用例」，返回 (按 case_id 排序的记录, 聚合适应度)。"""
        records, _ = self.evaluate_many(
            [(genome, cases)], max_steps=max_steps, budget_s=budget_s, seed=seed
        )[0]
        return records, compute_suite_fitness(records)

    def evaluate_many(
        self,
        pairs: Sequence[Tuple[SolverGenome, Sequence[Dict[str, Any]]]],
        *,
        max_steps: Optional[int] = None,
        budget_s: Optional[float] = None,
        seed: Optional[int] = None,
    ) -> List[Tuple[List[Dict[str, Any]], FitnessScore]]:
        """批量扁平派发「多基因组 × 多用例」矩阵，按输入顺序返回各自聚合结果。"""
        tasks = self._build_tasks(pairs, max_steps=max_steps, budget_s=budget_s, seed=seed)
        flat = self._dispatch(tasks)
        out: List[Tuple[List[Dict[str, Any]], FitnessScore]] = []
        cursor = 0
        for _, cases in pairs:
            n = len(cases)
            chunk = stable_sort_records(flat[cursor:cursor + n])
            cursor += n
            out.append((chunk, compute_suite_fitness(chunk)))
        return out

    def evaluate_vectors(
        self,
        genomes: Sequence[SolverGenome],
        cases: Sequence[Dict[str, Any]],
        *,
        max_steps: Optional[int] = None,
        budget_s: Optional[float] = None,
        seed: Optional[int] = None,
    ) -> List[FitnessScore]:
        """评测「多基因组 × 同一组用例」，返回与 genomes 对齐的适应度列表（CMA-ES 专用）。"""
        results = self.evaluate_many(
            [(g, cases) for g in genomes], max_steps=max_steps, budget_s=budget_s, seed=seed
        )
        return [fit for _, fit in results]
