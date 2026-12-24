"""
RSI 第三层经验蒸馏器与轻量剪枝模型自动晋升控制器（ValueDistiller）。

用途：
- 基于慢搜索（Teacher）采集的状态轨迹与 feedback.db 人工样本，训练轻量纯 CPU
  剪枝模型（默认双层残差 MLPValuePruner，同时保留 LinearValuePruner 基线）；
- 通过宪法级三道盲测门禁（dev 严格涨分、val 与 frozen_v2 不退化且 0 硬违规）
  自动将蒸馏模型绑定至胜出 Niche 的 SolverGenome 并晋升快照。

输入/输出：
- 输入：trajectories JSONL 样本、dev/val/frozen_v2 盲测集
- 输出：data/rsi/models/value_pruner_<id>.json、三道门禁晋升报告

被谁调用：
- backend/solver_v2/rsi/facade.py、scripts/rsi_cli.py、backend/api/rsi_admin_api.py
"""
from datetime import datetime, timezone
from dataclasses import asdict
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import (
    PROJECT_ROOT,
    compute_suite_fitness,
    verify_constitution_integrity,
)
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome, load_cases_for_niche
from backend.solver_v2.rsi.gates import (
    GateResult, SuiteStats, confirm_significant, gate_cases_v3, gate_decision_v2,
    select_gain_branch,
)
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.genome import NICHES, OperatorBindings, SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.pruner_models import (
    LinearValuePruner,
    MLPValuePruner,
    compute_pruner_rmse,
    fit_linear_pruner,
    fit_mlp_pruner,
    load_pruner_hook_from_dir,
)
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR, OperatorRegistry
from backend.solver_v2.rsi.trajectory import TrajectoryBus


class ValueDistiller:
    """第三层慢搜索采集 -> 非线性 MLP 蒸馏 -> 三道盲测晋升闭环控制器。"""

    def __init__(
        self,
        archive: MAPElitesArchive,
        registry: OperatorRegistry,
        ledger: RSILedger,
        data_dir: Optional[Path] = None,
    ) -> None:
        self.archive = archive
        self.registry = registry
        self.ledger = ledger
        self.data_dir = Path(data_dir) if data_dir is not None else DEFAULT_RSI_DATA_DIR
        self.models_dir = self.data_dir / "models"
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.bus = TrajectoryBus(self.data_dir)

    def collect_teacher_trajectories(
        self,
        *,
        cases_per_niche: int = 1,
        teacher_max_steps: int = 24000,
        progress_cb=None,
    ) -> Dict[str, Any]:
        """运行大预算慢搜索收集高分轨迹样本。"""
        total_samples = 0
        for idx, niche in enumerate(NICHES):
            genome = self.archive.get_genome_for_niche(niche)
            cases = load_cases_for_niche("dev", niche, limit=cases_per_niche, ledger=self.ledger)
            for c in cases:
                buf: List[Dict[str, Any]] = []
                cspec = InputAdapter.parse_container(c["container"])
                skus = InputAdapter.parse_cargo_list(c["manifest"])
                sku_map = {s.sku_id: s for s in skus}
                rec_fn = self.bus.make_recorder(cspec, sku_map, buf, max_samples=24)
                res = evaluate_case_with_genome(
                    c, genome, self.registry,
                    max_steps=teacher_max_steps, budget_s=2.5, seed=42,
                    extra_options={"trajectory_recorder": rec_fn},
                )
                total_samples += self.bus.append_case_trajectories(
                    res["case_id"], niche, res["utilization_pct"], buf,
                )
            if progress_cb is not None:
                progress_cb((idx + 1) / len(NICHES) * 45.0, f"慢搜索轨迹采集 {idx + 1}/{len(NICHES)}: 样本 {total_samples}")
        fb_stats = self.bus.import_human_feedback_stats(PROJECT_ROOT / "data" / "feedback.db")
        return {"teacher_samples_added": total_samples, "human_feedback": fb_stats}

    def train_and_save_pruner(
        self,
        model_id: str = "value_pruner_mlp_v2",
        model_type: str = "mlp",
    ) -> Dict[str, Any]:
        """基于轨迹样本训练 MLP/线性剪枝器，并保留 value_pruner_v1 兼容基线。"""
        rows = self.bus.load_trajectories(limit=3000)
        lin_pruner = fit_linear_pruner(rows)
        lin_path = self.models_dir / "value_pruner_v1.json"
        lin_path.write_text(json.dumps(lin_pruner.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

        if model_type == "linear":
            pruner = lin_pruner
        else:
            pruner = fit_mlp_pruner(rows)
        out_path = self.models_dir / f"{model_id}.json"
        out_path.write_text(json.dumps(pruner.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "model_id": model_id,
            "model_type": "linear_v1" if model_type == "linear" else "mlp_residual_v2",
            "sample_count": len(rows),
            "rmse": compute_pruner_rmse(pruner, rows),
            "linear_rmse": compute_pruner_rmse(lin_pruner, rows),
            "model_path": str(out_path),
        }

    def load_pruner_hook(self, model_id: Optional[str]):
        """加载指定模型 ID（兼容 linear_v1 与 mlp_residual_v2）并转为 beam 剪枝回调。"""
        return load_pruner_hook_from_dir(self.data_dir, model_id)

    def _watch(self, msg: str) -> None:
        """诊断落盘（守护进程的 stdout 被日志系统接管，print 不可见）。"""
        try:
            base = Path(self.data_dir) if self.data_dir else Path(self.ledger.db_path).parent
            path = base / "reports" / "distill_watch.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {msg}\n")
        except Exception:
            pass

    def evaluate_and_promote_pruner(
        self,
        model_id: str = "value_pruner_mlp_v2",
        *,
        niches: Sequence[str] = NICHES,
        max_steps: int = 12000,
        budget_s: float = 1.8,
        bind_field: str = "value_pruner_id",
        progress_cb=None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """对蒸馏/训练模型逐 Niche 执行三道门禁并按 bind_field 绑定晋升。

        bind_field: "value_pruner_id"（价值剪枝）或 "policy_id"（选块策略先验）。
        """
        verify_constitution_integrity()
        if bind_field not in ("value_pruner_id", "policy_id"):
            raise ValueError(f"不支持的绑定字段: {bind_field!r}")
        hook = self.load_pruner_hook(model_id) if bind_field == "value_pruner_id" else None
        if bind_field == "value_pruner_id" and hook is None:
            return {"model_id": model_id, "promoted_niches": [], "details": {}, "error": "PRUNER_NOT_FOUND"}

        promoted_niches: List[str] = []
        details: Dict[str, Any] = {}
        total = max(1, len(niches))
        for idx, niche in enumerate(niches):
            parent = self.archive.get_genome_for_niche(niche)
            cand_ops = OperatorBindings(**{**asdict(parent.operators), bind_field: model_id})
            cand_id = f"{niche[:8]}_g{parent.generation + 1}_distill"
            cand = SolverGenome(
                genome_id=cand_id,
                niche=niche,
                generation=parent.generation + 1,
                parent_id=parent.genome_id,
                weights=parent.weights,
                search=parent.search,
                operators=cand_ops,
                notes=("策略先验网络 " if bind_field == "policy_id" else "第三层蒸馏剪枝 ") + model_id,
            )
            cases = gate_cases_v3(niche, self.ledger)
            worker_errors: List[str] = []
            stats_base: Dict[str, SuiteStats] = {}
            stats_cand: Dict[str, SuiteStats] = {}
            suites_base: Dict[str, Any] = {}
            suites_cand: Dict[str, Any] = {}
            branch, reason, early, ci = "", "", False, {}
            with ParallelEvaluator(registry=self.registry, max_steps=max_steps, seed=42) as evaluator:
                dev_batch = evaluator.evaluate_many(
                    [(parent, cases["dev_select"]), (cand, cases["dev_select"])],
                    max_steps=max_steps, budget_s=budget_s,
                )
                (rec_b, fit_b), (rec_c, fit_c) = dev_batch
                stats_base["dev_select"] = SuiteStats.from_records("dev_select", rec_b)
                stats_cand["dev_select"] = SuiteStats.from_records("dev_select", rec_c)
                suites_base["dev_select"], suites_cand["dev_select"] = fit_b, fit_c
                worker_errors = [str(r.get("error")) for r in (list(rec_b) + list(rec_c)) if r.get("error")]
                if worker_errors:
                    self._watch(f"{niche} 评测异常 {len(worker_errors)} 条: {worker_errors[0]}")
                branch, sel_ci = select_gain_branch(
                    stats_cand["dev_select"], stats_base["dev_select"])
                ci = sel_ci
                if branch is None:
                    early, reason = True, "NO_SIGNIFICANT_GAIN"
                else:
                    conf_batch = evaluator.evaluate_many(
                        [(parent, cases["dev_confirm"]), (cand, cases["dev_confirm"])],
                        max_steps=max_steps, budget_s=budget_s,
                    )
                    (rb2, fb2), (rc2, fc2) = conf_batch
                    stats_base["dev_confirm"] = SuiteStats.from_records("dev_confirm", rb2)
                    stats_cand["dev_confirm"] = SuiteStats.from_records("dev_confirm", rc2)
                    suites_base["dev_confirm"], suites_cand["dev_confirm"] = fb2, fc2
                    ok_conf, conf_ci = confirm_significant(
                        branch, stats_cand["dev_confirm"], stats_base["dev_confirm"])
                    ci = conf_ci
                    if not ok_conf:
                        early, reason = True, "CONFIRM_FAIL"
                if not early:
                    gate_batch = evaluator.evaluate_many(
                        [(g, cases[s]) for s in ("val_v3", "frozen_v3") for g in (parent, cand)],
                        max_steps=max_steps, budget_s=budget_s,
                    )
                    for j, sname in enumerate(("val_v3", "frozen_v3")):
                        (rb3, fb3), (rc3, fc3) = gate_batch[2 * j], gate_batch[2 * j + 1]
                        stats_base[sname] = SuiteStats.from_records(sname, rb3)
                        stats_cand[sname] = SuiteStats.from_records(sname, rc3)
                        suites_base[sname], suites_cand[sname] = fb3, fc3

            if early:
                decision = GateResult(False, reason,
                                      stage_failed=("dev_select" if reason == "NO_SIGNIFICANT_GAIN"
                                                    else "dev_confirm"),
                                      dev_gain=branch, ci=ci)
            else:
                decision = gate_decision_v2(stats_cand, stats_base)
            promoted = decision.promoted
            reason = decision.reason
            b_dev, c_dev = suites_base["dev_select"], suites_cand["dev_select"]
            b_val = suites_base.get("val_v3", b_dev)
            c_val = suites_cand.get("val_v3", c_dev)
            b_frz = suites_base.get("frozen_v3", b_dev)
            c_frz = suites_cand.get("frozen_v3", c_dev)

            snap_id = None
            if promoted and not dry_run:
                snap_id = self.archive.promote_elite(
                    niche, cand, c_dev,
                    mutation_type="distill",
                    op_type=("policy" if bind_field == "policy_id" else "pruner"),
                    diff_summary=(f"[{niche}] 蒸馏绑定 {model_id} dev_select "
                                  f"{b_dev.avg_utilization_pct:.2f}% -> {c_dev.avg_utilization_pct:.2f}%"),
                    frozen_util=c_frz.avg_utilization_pct,
                    val_util=c_val.avg_utilization_pct,
                    op_id=model_id,
                    base_fitness=b_dev,
                    extra_metrics={"gate": decision.to_dict(), "model": model_id,
                                   "cases": len(cases["dev_select"]), "worker_errors": worker_errors[:2]},
                )
                if snap_id is None:  # W0 冻结期：账本已记 PROMOTION_FROZEN
                    promoted = False
                    reason = "PROMOTION_FROZEN"
                else:
                    promoted_niches.append(niche)
            if dry_run:
                details[niche] = {"promoted": promoted, "reason": reason, "snapshot_id": None,
                                  "dry_run": True, "dev_gain": decision.dev_gain,
                                  "dev_delta_pct": round(c_dev.avg_utilization_pct - b_dev.avg_utilization_pct, 4)}
                if progress_cb is not None:
                    progress_cb(55.0 + (idx + 1) / total * 45.0,
                                f"三道盲测门禁 {idx + 1}/{total}: {niche} -> {reason}")
                continue
            if not promoted and reason != "PROMOTION_FROZEN":
                self.ledger.record_generation({
                    "gen_uid": cand_id, "niche": niche, "mutation_type": "distill",
                    "parent_genome_id": parent.genome_id, "candidate_genome_id": cand_id,
                    "op_type": ("policy" if bind_field == "policy_id" else "pruner"),
                    "op_id": model_id, "promoted": False,
                    "dev_util": c_dev.avg_utilization_pct,
                    "val_util": c_val.avg_utilization_pct,
                    "frozen_util": c_frz.avg_utilization_pct,
                    "rigid_pct": c_dev.avg_rigid_fulfillment_pct,
                    "gap_to_ub": c_dev.avg_gap_to_ub_pct,
                    "delta_util": c_dev.avg_utilization_pct - b_dev.avg_utilization_pct,
                    "reject_reason": reason,
                    "diff_summary": f"蒸馏模型 {model_id} 统计门禁 -> {reason}",
                    "metrics": {"gate": decision.to_dict(), "model": model_id,
                                "cases": len(cases["dev_select"]), "worker_errors": worker_errors[:2],
                                "dev_gain": decision.dev_gain},
                })
            details[niche] = {
                "promoted": promoted, "reason": reason, "snapshot_id": snap_id,
                "dev_gain": decision.dev_gain,
                "worker_errors": (worker_errors[:3] if worker_errors else []),
                "dev_delta_pct": round(c_dev.avg_utilization_pct - b_dev.avg_utilization_pct, 4),
                "val_delta_pct": round(c_val.avg_utilization_pct - b_val.avg_utilization_pct, 4),
                "frozen_delta_pct": round(c_frz.avg_utilization_pct - b_frz.avg_utilization_pct, 4),
            }
            if progress_cb is not None:
                progress_cb(55.0 + (idx + 1) / total * 45.0, f"三道盲测门禁 {idx + 1}/{total}: {niche} -> {reason}")

        return {"model_id": model_id, "promoted_niches": promoted_niches, "details": details}

    def run_distillation_cycle(
        self,
        *,
        cases_per_niche: int = 1,
        auto_promote: bool = True,
        max_steps: int = 10000,
        progress_cb=None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        collect_res = self.collect_teacher_trajectories(
            cases_per_niche=cases_per_niche, progress_cb=progress_cb,
        )
        train_res = self.train_and_save_pruner("value_pruner_mlp_v2", model_type="mlp")
        promo_res = (
            self.evaluate_and_promote_pruner("value_pruner_mlp_v2", max_steps=max_steps,
                                             progress_cb=progress_cb, dry_run=dry_run)
            if auto_promote else {"promoted_niches": [], "details": {}}
        )
        if progress_cb is not None:
            progress_cb(100.0, f"蒸馏完成: 样本 {train_res['sample_count']} 条, 晋升 {len(promo_res['promoted_niches'])} 场景")
        return {**collect_res, **train_res, "promotion": promo_res}
