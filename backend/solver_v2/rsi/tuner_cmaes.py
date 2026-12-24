"""
CMA-ES 超参数进化策略（HyperParamTuner 的混入实现，避免 tuner.py 超行数）。

用途：
- 以协方差矩阵自适应进化策略在 SolverGenome 潜空间平滑搜索：每代 λ 个体只评
  `dev_select`（W3：48 题，用于排序与 es.tell），按 sort_key 取前 `RSI_CMAES_FINALISTS`
  名逐个跑 `dev_confirm → val_v3 → frozen_v3`，由统计显著性门禁 `gate_decision_v2` 裁决；
- 基线四套件与已晋升冠军成绩接入 `DeterministicEvalCache`（候选门禁判定永不读缓存）；
- 门禁判定完全委托 `gates.gate_decision_v2`（全项目唯一口径），不在这里重设阈值。

输入/输出：
- 输入：niche、代数、种群规模、max_steps、workers、seed、可选复用 evaluator
- 输出：战报（逐代历史、晋升快照 ID 列表、最佳 dev_select 利用率、缓存命中数）

被谁调用：
- backend/solver_v2/rsi/tuner.py（HyperParamTuner 继承本混入）、daemon.py
"""
import os
from typing import Any, Dict, List, Optional
import zlib

from backend.solver_v2.rsi.cmaes import CMAES
from backend.solver_v2.rsi.constitution import verify_constitution_integrity
from backend.solver_v2.rsi.eval_cache import DeterministicEvalCache
from backend.solver_v2.rsi.gates import (
    SuiteStats, confirm_significant, gate_cases_v3, gate_decision_v2,
    scalarize_fitness, select_gain_branch,
)
from backend.solver_v2.rsi.genome_codec import BOUNDS, decode_vector, encode_genome
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.scheduler_stats import should_skip_phase

_SUITES = ("dev_select", "dev_confirm", "val_v3", "frozen_v3")
_DEFAULT_FINALISTS = 2
_STEP_FLOOR_DEFAULT = 48000


def _stats(records, suite: str) -> SuiteStats:
    return SuiteStats.from_records(suite, records)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return int(default)


def _step_floor() -> int:
    from backend.solver_v2.rsi.curriculum import eval_step_floor

    return eval_step_floor()


class CmaesTunerMixin:
    """为 HyperParamTuner 提供 CMA-ES 调优能力（依赖 archive/registry/ledger 属性）。"""

    # ---------------- 基础装配 ----------------
    def _make_evaluator(self, *, workers: Optional[int], max_steps: int) -> ParallelEvaluator:
        return ParallelEvaluator(
            registry=self.registry, workers=workers, deterministic=True,
            max_steps=max_steps, budget_s=2.5, seed=42,
        )

    @staticmethod
    def _cache_for(evaluator: ParallelEvaluator) -> Optional[DeterministicEvalCache]:
        """仅确定性评测启用缓存；任何装配异常都退化为无缓存（不影响主流程）。"""
        if not bool(getattr(evaluator, "deterministic", False)):
            return None
        data_dir = getattr(evaluator, "data_dir", None)
        if data_dir is None:
            return None
        try:
            return DeterministicEvalCache(data_dir)
        except Exception:  # noqa: BLE001 - 缓存故障不得阻断进化
            return None

    def _baseline(self, evaluator, cache, genome, cases, cache_hits: int):
        """读取（或重算）基线四套件；未命中合并成一次批量派发并回写缓存。"""
        keys: Dict[str, str] = {}
        records: Dict[str, List[Dict[str, Any]]] = {}
        if cache is not None:
            for suite in _SUITES:
                keys[suite] = cache.make_key(
                    genome, self.registry, suite, cases[suite],
                    max_steps=evaluator.max_steps, budget_s=evaluator.budget_s,
                    seed=evaluator.seed, deterministic=evaluator.deterministic,
                    wall_factor=evaluator.wall_factor, case_timeout_s=evaluator.case_timeout_s,
                )
                hit = cache.get(keys[suite], role="baseline", deterministic=evaluator.deterministic)
                if hit is not None:
                    records[suite] = hit
                    cache_hits += 1
        missing = [suite for suite in _SUITES if suite not in records]
        if missing:
            batch = evaluator.evaluate_many([(genome, cases[suite]) for suite in missing])
            for suite, (recs, _fit) in zip(missing, batch):
                records[suite] = recs
                if cache is not None:
                    cache.put(keys[suite], recs, role="baseline",
                              deterministic=evaluator.deterministic)
        stats = {suite: _stats(records[suite], suite) for suite in _SUITES}
        return stats, records, cache_hits

    def _record_reject(self, niche: str, cand, base_genome, reason: str, dev_stats: SuiteStats,
                       base_util: float, val_util: float, frozen_util: float,
                       diff_str: str, metrics: Dict[str, Any]) -> None:
        self.ledger.record_generation({
            "gen_uid": cand.genome_id, "niche": niche, "mutation_type": "tune_cmaes",
            "parent_genome_id": base_genome.genome_id, "candidate_genome_id": cand.genome_id,
            "op_type": "params", "op_id": cand.operators.scorer_op_id,
            "promoted": False, "reject_reason": reason,
            "dev_util": dev_stats.util, "val_util": float(val_util),
            "frozen_util": float(frozen_util), "gap_to_ub": dev_stats.gap,
            "rigid_pct": dev_stats.rigid,
            "delta_util": round(dev_stats.util - float(base_util), 4),
            "diff_summary": diff_str, "metrics": metrics,
        })

    def _write_champion_cache(self, cache, genome, records_by_suite, cases, evaluator) -> None:
        if cache is None:
            return
        for suite in _SUITES:
            recs = records_by_suite.get(suite)
            if not recs:
                continue
            key = cache.make_key(
                genome, self.registry, suite, cases[suite],
                max_steps=evaluator.max_steps, budget_s=evaluator.budget_s,
                seed=evaluator.seed, deterministic=evaluator.deterministic,
                wall_factor=evaluator.wall_factor, case_timeout_s=evaluator.case_timeout_s,
            )
            cache.put(key, recs, role="baseline", deterministic=evaluator.deterministic)

    # ---------------- 主流程 ----------------
    def tune_niche_cmaes(
        self,
        niche: str,
        *,
        generations: int = 10,
        population: int = 10,
        seed: int = 42,
        max_steps: int = 12000,
        workers: Optional[int] = None,
        progress_cb=None,
        cancel_check=None,
        evaluator: Optional[ParallelEvaluator] = None,
    ) -> Dict[str, Any]:
        """dev_select 排序 → 决赛逐个 confirm/泛化门禁（每代最多晋升 1 次）。"""
        verify_constitution_integrity()
        if should_skip_phase(self.ledger, niche, "tune_cmaes"):
            return {"niche": niche, "strategy": "cmaes", "skipped": "COOLDOWN",
                    "generations": 0, "promotions": [], "history": []}
        cases = gate_cases_v3(niche, self.ledger)
        best_genome = self.archive.get_genome_for_niche(niche)
        own_evaluator = evaluator is None
        evaluator = evaluator or self._make_evaluator(workers=workers, max_steps=max_steps)
        cache = self._cache_for(evaluator)
        cache_hits = 0
        promotions: List[str] = []
        history: List[Dict[str, Any]] = []
        base_stats: Dict[str, SuiteStats] = {}
        step_floor = _step_floor()
        top_k = max(1, _env_int("RSI_CMAES_FINALISTS", _DEFAULT_FINALISTS))
        try:
            base_stats, base_records, cache_hits = self._baseline(
                evaluator, cache, best_genome, cases, cache_hits)
            best_dev = base_stats["dev_select"].fitness()
            if not self.archive.get_elite_record(niche).get("fitness"):
                self.archive.update_baseline_metrics(niche, best_dev)

            es = CMAES(
                encode_genome(best_genome), sigma=0.18, bounds=BOUNDS,
                popsize=max(4, int(population)),
                seed=int(seed) + zlib.crc32(niche.encode("utf-8")) % 1000,
            )
            for gen in range(1, max(1, int(generations)) + 1):
                if cancel_check is not None and cancel_check():
                    break
                vectors = es.ask()
                candidates = [decode_vector(v, best_genome) for v in vectors]
                if progress_cb is not None:
                    progress_cb((gen - 1) / max(1, int(generations)) * 100.0,
                                f"[{niche}] CMA-ES {gen}/{generations} dev_select "
                                f"{len(candidates)}×{len(cases['dev_select'])} 题")
                results = evaluator.evaluate_many([(c, cases["dev_select"]) for c in candidates])
                fits = [fit for _, fit in results]
                es.tell(vectors, [scalarize_fitness(f) for f in fits])
                ranked = sorted(range(len(fits)), key=lambda i: fits[i].sort_key(), reverse=True)
                finalists = [i for i in ranked if fits[i].is_valid][:top_k]
                promoted_this_gen = False
                finalists_count = 0
                for i in finalists:
                    cand = candidates[i]
                    select_stats = _stats(results[i][0], "dev_select")
                    branch, sel_ci = select_gain_branch(select_stats, base_stats["dev_select"])
                    if branch is None:
                        self._record_reject(
                            niche, cand, best_genome, "NO_SIGNIFICANT_GAIN", select_stats,
                            base_stats["dev_select"].util, 0.0, 0.0,
                            f"CMA-ES gen{gen} 个体{i} dev_select 无显著增益",
                            {"ci": sel_ci, "cache_hits": cache_hits, "step_floor": step_floor,
                             "finalists_count": finalists_count})
                        continue
                    finalists_count += 1
                    conf_batch = evaluator.evaluate_many([(cand, cases["dev_confirm"])])[0]
                    conf_records, _conf_fit = conf_batch
                    conf_stats = _stats(conf_records, "dev_confirm")
                    ok_conf, conf_ci = confirm_significant(
                        branch, conf_stats, base_stats["dev_confirm"])
                    if not ok_conf:
                        self._record_reject(
                            niche, cand, best_genome, "CONFIRM_FAIL", select_stats,
                            base_stats["dev_select"].util, 0.0, 0.0,
                            f"CMA-ES gen{gen} 个体{i} dev_confirm 未复现（赢家诅咒）",
                            {"branch": branch, "ci": conf_ci, "cache_hits": cache_hits,
                             "step_floor": step_floor, "finalists_count": finalists_count})
                        continue
                    gate_batch = evaluator.evaluate_many(
                        [(cand, cases[s]) for s in ("val_v3", "frozen_v3")])
                    cand_stats: Dict[str, SuiteStats] = {
                        "dev_select": select_stats, "dev_confirm": conf_stats}
                    gate_records: Dict[str, List[Dict[str, Any]]] = {}
                    for suite, (recs, _fit) in zip(("val_v3", "frozen_v3"), gate_batch):
                        cand_stats[suite] = _stats(recs, suite)
                        gate_records[suite] = recs
                    decision = gate_decision_v2(cand_stats, base_stats)
                    diff_str = (f"CMA-ES gen{gen} 个体{i} dev_select "
                                f"{base_stats['dev_select'].util:.2f}%->{select_stats.util:.2f}% "
                                f"({decision.dev_gain or decision.reason})")
                    if decision.promoted:
                        snap_id = self.archive.promote_elite(
                            niche, cand, select_stats.fitness(), mutation_type="tune_cmaes",
                            diff_summary=diff_str,
                            val_util=cand_stats["val_v3"].util,
                            frozen_util=cand_stats["frozen_v3"].util,
                            op_id=(cand.operators.scorer_op_id or ""),
                            base_fitness=base_stats["dev_select"].fitness(),
                            extra_metrics={"gate": decision.to_dict(),
                                           "val": cand_stats["val_v3"].fitness().to_dict(),
                                           "frozen": cand_stats["frozen_v3"].fitness().to_dict(),
                                           "cache_hits": cache_hits, "step_floor": step_floor,
                                           "finalists_count": finalists_count},
                        )
                        if snap_id is None:
                            # W0 冻结期：账本已记 PROMOTION_FROZEN，不更新冠军/基线/缓存
                            break
                        promotions.append(snap_id)
                        self._write_champion_cache(
                            cache, cand,
                            {"dev_select": results[i][0], "dev_confirm": conf_records,
                             **gate_records}, cases, evaluator)
                        best_genome = cand
                        base_stats = cand_stats
                        promoted_this_gen = True
                        break
                    self._record_reject(
                        niche, cand, best_genome, decision.reason, select_stats,
                        base_stats["dev_select"].util, cand_stats["val_v3"].util,
                        cand_stats["frozen_v3"].util, diff_str,
                        {**decision.to_dict(), "cache_hits": cache_hits,
                         "step_floor": step_floor, "finalists_count": finalists_count})
                history.append({
                    "generation": gen,
                    "sigma": round(es.sigma, 6),
                    "best_dev_util_pct": round(max(f.avg_utilization_pct for f in fits), 4),
                    "promoted": promoted_this_gen,
                })
                if progress_cb is not None:
                    progress_cb(gen / max(1, int(generations)) * 100.0,
                                f"[{niche}] CMA-ES {gen}/{generations} σ={es.sigma:.4f} "
                                f"晋升 {len(promotions)}")
        finally:
            if own_evaluator:
                evaluator.close()

        return {
            "niche": niche,
            "strategy": "cmaes",
            "generations": len(history),
            "promotions": promotions,
            "best_genome_id": best_genome.genome_id,
            "best_dev_util_pct": base_stats["dev_select"].util,
            "best_gap_to_ub_pct": base_stats["dev_select"].gap,
            "cache_hits": cache_hits,
            "step_floor": step_floor,
            "history": history,
        }
