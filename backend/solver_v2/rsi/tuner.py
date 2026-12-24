"""
RSI 内层超参数自调优引擎（(1+λ) 随机变异 + 纯 NumPy CMA-ES 双策略）。

用途：
- 针对指定场景（或全部 6 大场景）自动变异 ObjectiveWeights 与 SearchHyperParams；
- `strategy="cmaes"` 时改用协方差矩阵自适应进化策略在连续潜空间平滑搜索，
  每代 λ 个体并行评 dev，仅当代最优个体触发 val/frozen_v2 门禁，省算力且更稳；
- 严格执行 dev -> val -> frozen_v2 三道确定性步数定额盲测门禁；
- 只有 0 硬违规、0 刚性饥饿、0 倒挂且 dev 涨分 + val/frozen 不退化时才自动晋升快照。

输入/输出：
- 输入：niche, iterations/generations, seed, max_steps, strategy
- 输出：调优战报字典（含尝试轮次、晋升代数、前后分差、最新快照 ID）

被谁调用：
- scripts/rsi_cli.py、backend/api/rsi_admin_api.py、daemon.py、tests/test_rsi_evolution_loop.py
"""
from dataclasses import asdict
import random
from typing import Any, Dict, List, Optional
import zlib

from backend.solver_v2.engine.objective import ObjectiveWeights
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import FitnessScore, compute_suite_fitness, verify_constitution_integrity
from backend.solver_v2.rsi.gates import (  # 统一门禁（T1/T2/W3）
    GATE_RIGID_TOLERANCE, GATE_SUITE_LIMITS, SuiteStats, confirm_significant,  # noqa: F401
    gate_cases_v3, gate_decision_v2, gate_passed, scalarize_fitness,
    select_gain_branch, stats_from_fitness,
)

GATE_DEV = dict(GATE_SUITE_LIMITS)["dev"]
GATE_VAL = dict(GATE_SUITE_LIMITS)["val"]
GATE_FROZEN = dict(GATE_SUITE_LIMITS)["frozen_v2"]
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome, load_cases_for_niche
from backend.solver_v2.rsi.genome import NICHES, SearchHyperParams, SolverGenome
from backend.solver_v2.rsi.tuner_cmaes import CmaesTunerMixin
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry

class HyperParamTuner(CmaesTunerMixin):
    """确定性 (1+λ) / CMA-ES 双策略超参数调优器。"""

    def __init__(
        self,
        archive: MAPElitesArchive,
        registry: OperatorRegistry,
        ledger: RSILedger,
    ) -> None:
        self.archive = archive
        self.registry = registry
        self.ledger = ledger

    def _eval_cases(
        self,
        cases: List[Dict[str, Any]],
        genome: SolverGenome,
        *,
        max_steps: int,
    ) -> FitnessScore:
        records = [
            evaluate_case_with_genome(c, genome, self.registry, max_steps=max_steps, budget_s=2.5, seed=42)
            for c in cases
        ]
        return compute_suite_fitness(records)

    @staticmethod
    def _mutate_genome(parent: SolverGenome, rng: random.Random, step_idx: int) -> tuple[SolverGenome, str]:
        """对权重与搜索策略生成平滑且可控的确定性变异体。"""
        w_dict = asdict(parent.weights)
        weight_keys = list(w_dict.keys())
        chosen_keys = rng.sample(weight_keys, k=min(3, len(weight_keys)))
        changed_desc: List[str] = []
        for k in chosen_keys:
            old_v = float(w_dict[k])
            if old_v <= 1e-6:
                new_v = round(rng.uniform(2.0, 12.0), 2)
            else:
                factor = rng.uniform(0.75, 1.38)
                new_v = round(max(0.0, old_v * factor), 2)
            w_dict[k] = new_v
            changed_desc.append(f"{k}:{old_v:.1f}->{new_v:.1f}")

        s_dict = asdict(parent.search)
        if step_idx % 2 == 1:
            s_dict["primary_ems_strategy"] = rng.choice(["xzy", "dbl"])
            s_dict["primary_rank_mode"] = rng.choice(["wall", "volume"])
            s_dict["lns_iters"] = max(4, min(10, int(s_dict["lns_iters"]) + rng.choice([-2, 0, 2])))
            changed_desc.append(f"ems={s_dict['primary_ems_strategy']},rank={s_dict['primary_rank_mode']},lns={s_dict['lns_iters']}")
        s_dict["beam_widths"] = tuple(s_dict["beam_widths"])

        cand_id = f"{parent.niche[:8]}_t{parent.generation + 1}_{step_idx}_{rng.randint(100, 999)}"
        cand = SolverGenome(
            genome_id=cand_id,
            niche=parent.niche,
            generation=parent.generation + 1,
            parent_id=parent.genome_id,
            weights=ObjectiveWeights(**w_dict),
            search=SearchHyperParams(**s_dict),
            operators=parent.operators,
            notes="参数自调优: " + ", ".join(changed_desc),
        )
        return cand, ", ".join(changed_desc)

    def tune_niche(
        self,
        niche: str,
        *,
        iterations: int = 6,
        seed: int = 42,
        max_steps: int = 12000,
        strategy: str = "random",
        population: int = 10,
        workers: Optional[int] = None,
        progress_cb=None,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """针对单个场景执行参数进化；strategy="cmaes" 时走协方差自适应策略。"""
        if strategy == "cmaes":
            return self.tune_niche_cmaes(
                niche,
                generations=iterations,
                population=population,
                seed=seed,
                max_steps=max_steps,
                workers=workers,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        if strategy != "random":
            raise ValueError(f"未知调优策略: {strategy!r}")
        verify_constitution_integrity()
        cases = gate_cases_v3(niche, self.ledger)
        suite_names = ("dev_select", "dev_confirm", "val_v3", "frozen_v3")

        def _eval_suite(name: str, genome):
            records_ = [
                evaluate_case_with_genome(c, genome, self.registry,
                                          max_steps=max_steps, budget_s=2.5, seed=42)
                for c in cases[name]
            ]
            return compute_suite_fitness(records_), SuiteStats.from_records(name, records_)

        best_genome = self.archive.get_genome_for_niche(niche)
        base_stats = {}
        base_fits = {}
        for name in suite_names:
            fit, stats = _eval_suite(name, best_genome)
            base_fits[name], base_stats[name] = fit, stats
        cur_rec = self.archive.get_elite_record(niche)
        if not cur_rec.get("fitness"):
            self.archive.update_baseline_metrics(niche, base_fits["dev_select"])

        rng = random.Random(int(seed) + zlib.crc32(niche.encode("utf-8")) % 10000)
        promotions: List[str] = []
        trials_done = 0
        for it in range(1, max(1, int(iterations)) + 1):
            if cancel_check is not None and cancel_check():
                break
            cand, diff_str = self._mutate_genome(best_genome, rng, it)
            trials_done += 1
            sel_fit, sel_stats = _eval_suite("dev_select", cand)
            branch, sel_ci = select_gain_branch(sel_stats, base_stats["dev_select"])
            if branch is None:
                self.ledger.record_generation({
                    "gen_uid": cand.genome_id, "niche": niche, "mutation_type": "tune",
                    "parent_genome_id": best_genome.genome_id, "candidate_genome_id": cand.genome_id,
                    "op_type": "params", "op_id": cand.operators.scorer_op_id,
                    "promoted": False, "reject_reason": "NO_SIGNIFICANT_GAIN",
                    "dev_util": sel_stats.util, "val_util": 0.0, "frozen_util": 0.0,
                    "gap_to_ub": sel_stats.gap, "rigid_pct": sel_stats.rigid,
                    "delta_util": round(sel_stats.util - base_stats["dev_select"].util, 4),
                    "diff_summary": diff_str, "metrics": {"ci": sel_ci},
                })
                if progress_cb is not None:
                    progress_cb(it / max(1, int(iterations)) * 100.0,
                                f"[{niche}] 轮次 {it}/{iterations} | 晋升 {len(promotions)} 次")
                continue
            conf_fit, conf_stats = _eval_suite("dev_confirm", cand)
            ok_conf, conf_ci = confirm_significant(branch, conf_stats, base_stats["dev_confirm"])
            if not ok_conf:
                self.ledger.record_generation({
                    "gen_uid": cand.genome_id, "niche": niche, "mutation_type": "tune",
                    "parent_genome_id": best_genome.genome_id, "candidate_genome_id": cand.genome_id,
                    "op_type": "params", "op_id": cand.operators.scorer_op_id,
                    "promoted": False, "reject_reason": "CONFIRM_FAIL",
                    "dev_util": sel_stats.util, "val_util": 0.0, "frozen_util": 0.0,
                    "gap_to_ub": sel_stats.gap, "rigid_pct": sel_stats.rigid,
                    "delta_util": round(sel_stats.util - base_stats["dev_select"].util, 4),
                    "diff_summary": diff_str, "metrics": {"branch": branch, "ci": conf_ci},
                })
                if progress_cb is not None:
                    progress_cb(it / max(1, int(iterations)) * 100.0,
                                f"[{niche}] 轮次 {it}/{iterations} | 晋升 {len(promotions)} 次")
                continue
            val_fit, val_stats = _eval_suite("val_v3", cand)
            frozen_fit, frozen_stats = _eval_suite("frozen_v3", cand)
            cand_stats = {"dev_select": sel_stats, "dev_confirm": conf_stats,
                          "val_v3": val_stats, "frozen_v3": frozen_stats}
            decision = gate_decision_v2(cand_stats, base_stats)
            if decision.promoted:
                snap_id = self.archive.promote_elite(
                    niche, cand, sel_fit, mutation_type="tune", diff_summary=diff_str,
                    val_util=val_stats.util, frozen_util=frozen_stats.util,
                    base_fitness=base_fits["dev_select"],
                    extra_metrics={"gate": decision.to_dict()},
                )
                if snap_id is None:  # W0 冻结期
                    break
                promotions.append(snap_id)
                best_genome = cand
                base_stats = cand_stats
                base_fits = {"dev_select": sel_fit, "dev_confirm": conf_fit,
                             "val_v3": val_fit, "frozen_v3": frozen_fit}
            else:
                self.ledger.record_generation({
                    "gen_uid": cand.genome_id, "niche": niche, "mutation_type": "tune",
                    "parent_genome_id": best_genome.genome_id, "candidate_genome_id": cand.genome_id,
                    "op_type": "params", "op_id": cand.operators.scorer_op_id,
                    "promoted": False, "reject_reason": decision.reason,
                    "dev_util": sel_stats.util, "val_util": val_stats.util,
                    "frozen_util": frozen_stats.util, "gap_to_ub": sel_stats.gap,
                    "rigid_pct": sel_stats.rigid,
                    "delta_util": round(sel_stats.util - base_stats["dev_select"].util, 4),
                    "diff_summary": diff_str, "metrics": decision.to_dict(),
                })
            if progress_cb is not None:
                progress_cb(it / max(1, int(iterations)) * 100.0, f"[{niche}] 轮次 {it}/{iterations} | 晋升 {len(promotions)} 次")

        return {
            "niche": niche,
            "strategy": "random",
            "trials": trials_done,
            "promotions": promotions,
            "best_genome_id": best_genome.genome_id,
            "best_dev_util_pct": base_fits["dev_select"].avg_utilization_pct,
            "best_gap_to_ub_pct": base_fits["dev_select"].avg_gap_to_ub_pct,
        }

    def tune_all(
        self,
        *,
        iterations_per_niche: int = 4,
        seed: int = 42,
        max_steps: int = 12000,
        strategy: str = "random",
        population: int = 10,
        workers: Optional[int] = None,
        progress_cb=None,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """依次对 6 大场景运行参数自进化并汇总战报。"""
        results: Dict[str, Any] = {}
        total_promo = 0
        for idx, niche in enumerate(NICHES):
            if cancel_check is not None and cancel_check():
                break
            res = self.tune_niche(
                niche,
                iterations=iterations_per_niche,
                seed=seed + idx * 31,
                max_steps=max_steps,
                strategy=strategy,
                population=population,
                workers=workers,
                progress_cb=(
                    (lambda pct, msg, i=idx: progress_cb((i + pct / 100.0) / len(NICHES) * 100.0, msg))
                    if progress_cb is not None else None
                ),
                cancel_check=cancel_check,
            )
            results[niche] = res
            total_promo += len(res["promotions"])
        return {"strategy": strategy, "total_promotions": total_promo, "by_niche": results}
