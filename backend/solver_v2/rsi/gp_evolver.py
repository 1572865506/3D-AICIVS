"""
遗传编程算子进化主循环（GP Evolver）。

用途：
- 在 `gp_blocks.py` 的策略积木 DSL 上做锦标赛选择、子树/算子链交叉、变异与膨胀控制；
- 每个体先生成 Python 源码并过 `verify_operator_ast` 静态审计，再交给**独立子进程沙盒**
  做 dev/val/frozen_v2 评测（与既有 `CodeEvolver` 完全同一套零信任链路）；
- 每代冠军若严格涨分，则调用 `CodeEvolver.evaluate_and_submit` 走三道盲测门禁晋升快照，
  **零新增信任面**；
- 全流程种子确定，可在 7×24 daemon 中反复调用。

输入/输出：
- 输入：niche、算子类型（scorer / lns）、代数、种群规模、max_steps、seed
- 输出：进化战报（每代最优、是否晋升、快照 ID、最佳源码路径）

被谁调用：
- backend/solver_v2/rsi/daemon.py、scripts/rsi_offline_cli.py、tests/test_rsi_cmaes_gp.py
"""
import concurrent.futures as cf
import json
import os
from pathlib import Path
import random
from typing import Any, Dict, List, Optional, Sequence

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import FitnessScore, PROJECT_ROOT, verify_operator_ast
from backend.solver_v2.rsi.evolver import CodeEvolver
from backend.solver_v2.rsi.gp_blocks import (
    build_lns_source,
    build_scorer_source,
    crossover,
    lns_crossover,
    lns_mutate,
    mutate,
    random_lns_program,
    random_tree,
)
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR, OperatorRegistry
from backend.solver_v2.rsi.tuner import scalarize_fitness

_ENTRY = {"scorer": "evolved_score_state", "lns": "evolved_lns_step"}
# 零信号基线算子：仅返回引擎原生评分，代表"未进化"的父代战力
_NULL_SCORER_SOURCE = (
    '"""零信号基线算子（GP 对照用，由 rsi/gp_evolver.py 生成）。"""\n'
    "from backend.solver_v2.engine.objective import score_state\n"
    "\n"
    "\n"
    "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights):\n"
    "    return score_state(container, placements, remaining_counts, sku_map, ems_set, weights)\n"
)


class GPEvolver:
    """策略积木 DSL 遗传编程进化器（冠军自动走沙盒三门禁晋升）。"""

    def __init__(
        self,
        archive: MAPElitesArchive,
        registry: OperatorRegistry,
        ledger: RSILedger,
        *,
        data_dir: Optional[Path] = None,
        evolver: Optional[CodeEvolver] = None,
        workers: int = 4,
    ) -> None:
        self.archive = archive
        self.registry = registry
        self.ledger = ledger
        self.data_dir = Path(data_dir) if data_dir is not None else DEFAULT_RSI_DATA_DIR
        self.gp_dir = self.data_dir / "gp"
        self.gp_dir.mkdir(parents=True, exist_ok=True)
        self.evolver = evolver or CodeEvolver(archive, registry, ledger)
        # workers<=0 解释为自动（与 ParallelEvaluator 口径一致），避免 CLI 默认 0 退化成单线程
        self.workers = max(1, int(workers)) if int(workers) > 0 else max(1, (os.cpu_count() or 2) - 2)

    # ---------------- 个体 ↔ 源码 ----------------
    @staticmethod
    def _to_source(kind: str, individual: Any) -> str:
        return build_scorer_source(individual) if kind == "scorer" else build_lns_source(individual)

    @staticmethod
    def _random_individual(kind: str, rng: random.Random) -> Any:
        return random_tree(rng) if kind == "scorer" else random_lns_program(rng)

    @staticmethod
    def _breed(kind: str, parent_a: Any, parent_b: Any, rng: random.Random) -> Any:
        if kind == "scorer":
            child = crossover(parent_a, parent_b, rng) if rng.random() < 0.7 else parent_a
            return mutate(child, rng) if rng.random() < 0.35 else child
        child_lns = lns_crossover(parent_a, parent_b, rng) if rng.random() < 0.7 else list(parent_a)
        return lns_mutate(child_lns, rng) if rng.random() < 0.5 else child_lns

    # ---------------- 沙盒评测 ----------------
    def _evaluate(self, kind: str, niche: str, genome: SolverGenome, source: str,
                  max_steps: int, timeout_s: float) -> Dict[str, Any]:
        entry = _ENTRY[kind]
        ok, reasons = verify_operator_ast(source, entry)
        if not ok:
            return {"score": float("-inf"), "dev": None, "reject": "AST_REJECT:" + ";".join(reasons)}
        from backend.solver_v2.rsi.gates import SANDBOX_DEV_LIMIT

        sb = self.evolver._run_in_sandbox(  # noqa: SLF001 - 复用既有零信任沙盒链路
            niche, kind, source, genome, max_steps=max_steps, timeout_s=timeout_s,
            suites=("dev",),  # 种群筛选只看 dev；冠军晋升时才跑 val/frozen 三套件
            # dev 池已扩到 40 道，沙盒是单进程串行跑题，初筛用小样本避免单次评测十分钟级
            limits={"dev": SANDBOX_DEV_LIMIT},
        )
        if not sb.get("ok"):
            return {"score": float("-inf"), "dev": None, "reject": str(sb.get("error") or "SANDBOX_FAIL")}
        dev = FitnessScore.from_dict(sb["suites"]["dev"])
        return {"score": scalarize_fitness(dev), "dev": dev.to_dict(), "reject": ""}

    def _fresh_baseline(self, niche: str, genome: SolverGenome, kind: str,
                        rng: random.Random, max_steps: int,
                        sandbox_timeout_s: float) -> Dict[str, Any]:
        """在 GP 候选所用的同一批 dev 题上现测父代，作为可比基线。"""
        from backend.solver_v2.rsi.gates import SANDBOX_DEV_LIMIT, gate_cases
        from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator

        try:
            cases = gate_cases(niche, self.ledger)["dev"][: int(SANDBOX_DEV_LIMIT)]
            with ParallelEvaluator(registry=self.registry, workers=self.workers,
                                   max_steps=max_steps) as ev:
                _recs, fit = ev.evaluate_suite(genome, cases, max_steps=max_steps)
            return {"score": scalarize_fitness(fit),
                    "dev": fit.to_dict(),
                    "case_count": len(cases)}
        except Exception:
            # 现测失败时退回旧逻辑，宁可比口径略差也不要让整代 GP 崩掉
            recorded = self.archive.get_elite_record(niche).get("fitness")
            if recorded:
                return {"score": scalarize_fitness(FitnessScore.from_dict(recorded)), "dev": recorded}
            if kind == "scorer":
                return self._evaluate(kind, niche, genome, _NULL_SCORER_SOURCE,
                                      max_steps, sandbox_timeout_s)
            seed_src = self._to_source(kind, self._random_individual(kind, rng))
            return self._evaluate(kind, niche, genome, seed_src, max_steps, sandbox_timeout_s)

    def _evaluate_population(self, kind: str, niche: str, genome: SolverGenome,
                             individuals: Sequence[Any], max_steps: int, timeout_s: float,
                             on_item=None) -> List[Dict[str, Any]]:
        sources = [self._to_source(kind, ind) for ind in individuals]
        if len(sources) == 1 or self.workers == 1:
            out = []
            for idx, src in enumerate(sources, 1):
                out.append(self._evaluate(kind, niche, genome, src, max_steps, timeout_s))
                if on_item is not None:
                    on_item(idx, len(sources))
            return out
        results: List[Optional[Dict[str, Any]]] = [None] * len(sources)
        with cf.ThreadPoolExecutor(max_workers=min(self.workers, len(sources))) as pool:
            futures = {
                pool.submit(self._evaluate, kind, niche, genome, src, max_steps, timeout_s): idx
                for idx, src in enumerate(sources)
            }
            for done, fut in enumerate(cf.as_completed(futures), 1):
                results[futures[fut]] = fut.result()
                if on_item is not None:
                    on_item(done, len(sources))
        return [r if r is not None else {"score": float("-inf"), "dev": None, "reject": "MISSING"} for r in results]

    @staticmethod
    def _tournament(scores: Sequence[float], rng: random.Random, k: int = 3) -> int:
        picks = [rng.randrange(len(scores)) for _ in range(max(2, min(k, len(scores))))]
        return max(picks, key=lambda i: (scores[i], -i))

    # ---------------- 主循环 ----------------
    def evolve(
        self,
        niche: str,
        *,
        kind: str = "scorer",
        generations: int = 3,
        population: int = 6,
        max_steps: int = 8000,
        seed: int = 42,
        sandbox_timeout_s: float = 120.0,
        progress_cb=None,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """执行若干代 GP 进化；每代冠军严格涨分时提交三道门禁晋升。"""
        if kind not in _ENTRY:
            raise ValueError(f"GP 仅支持 scorer / lns，收到 {kind!r}")
        rng = random.Random(int(seed))
        genome = self.archive.get_genome_for_niche(niche)
        # 基线必须与候选**在同一批题、同一套件规模**上现测。
        #
        # 曾经的坑：直接读 archive 里存档的冠军 fitness（那是 40 题 dev 的均值），
        # 而 GP 候选只在 SANDBOX_DEV_LIMIT(12) 道题上评测。标量化里
        # `rigid*1e5` 比 `gap*1e3` 权重高 100 倍，不同题集的刚性均值根本不可比，
        # 结果每个 GP 种群都被判成 degenerate_population，代码进化 8 小时零提交。
        baseline = self._fresh_baseline(niche, genome, kind, rng, max_steps, sandbox_timeout_s)
        pop = [self._random_individual(kind, rng) for _ in range(max(2, int(population)))]
        history: List[Dict[str, Any]] = []
        best_source: Optional[str] = None
        best_score = float("-inf")
        best_dev: Optional[Dict[str, Any]] = None
        promotion: Optional[Dict[str, Any]] = None

        for gen in range(1, max(1, int(generations)) + 1):
            if cancel_check is not None and cancel_check():
                break
            results = self._evaluate_population(
                kind, niche, genome, pop, max_steps, sandbox_timeout_s,
                on_item=(lambda done, total: progress_cb(
                    ((gen - 1) + done / max(1, total)) / max(1, int(generations)) * 100.0,
                    f"GP gen{gen} 个体 {done}/{total}")) if progress_cb is not None else None,
            )
            scores = [float(r["score"]) for r in results]
            order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
            gen_best = order[0]
            history.append({
                "generation": gen,
                "best_score": round(scores[gen_best], 4),
                "median_score": round(sorted(scores)[len(scores) // 2], 4),
                "invalid_ratio": round(sum(1 for r in results if r["dev"] is None) / max(1, len(results)), 4),
            })
            if scores[gen_best] > best_score:
                best_score = scores[gen_best]
                best_source = self._to_source(kind, pop[gen_best])
                best_dev = results[gen_best]["dev"]

            # 精英保留 1 个 + 锦标赛选择繁育其余
            elite = pop[gen_best]
            new_pop: List[Any] = [elite]
            while len(new_pop) < len(pop):
                parent_a = pop[self._tournament(scores, rng)]
                parent_b = pop[self._tournament(scores, rng)]
                new_pop.append(self._breed(kind, parent_a, parent_b, rng))
            pop = new_pop
            if progress_cb is not None:
                progress_cb(gen / max(1, int(generations)) * 100.0,
                            f"[{niche}] GP-{kind} {gen}/{generations} best={scores[gen_best]:.1f}")

        if best_source is not None and baseline["dev"] is not None and best_score > float(baseline["score"]):
            promotion = self.evolver.evaluate_and_submit(
                niche, kind, best_source,
                notes=f"GP-DSL {kind} 进化冠军 (gen{len(history)}, score={best_score:.1f})",
                max_steps=max_steps, sandbox_timeout_s=sandbox_timeout_s,
            )

        artifact = {
            "niche": niche,
            "kind": kind,
            "seed": int(seed),
            "generations": len(history),
            "best_score": None if best_score == float("-inf") else round(best_score, 4),
            "baseline_score": None if baseline["dev"] is None else round(float(baseline["score"]), 4),
            "degenerate_population": bool(best_score <= float(baseline["score"])),
            "best_dev": best_dev,
            "history": history,
            "promotion": promotion,
            "source": best_source or "",
            "parent_genome_id": genome.genome_id,
        }
        out_path = self.gp_dir / f"gp_{niche}_{kind}_g{len(history)}.json"
        out_path.write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
        artifact["artifact_path"] = str(out_path)
        return artifact


def relative_project_path(path: Path) -> str:
    """把绝对路径转为相对仓库根的 POSIX 形式，便于写日志与跨机同步。"""
    try:
        return str(Path(path).resolve().relative_to(PROJECT_ROOT)).replace("\\", "/")
    except Exception:
        return str(path)
