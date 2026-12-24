"""
RSI 外层算子代码进化编排器（双模驱动：Carbon Agent CLI + 独立 LLM API）。

用途：
- 导出指定场景的三维错题瓶颈诊断任务包 propose()；
- 通过 AST 静态门禁 + 独立子进程沙盒闯关（dev -> val -> frozen_v2），
  对候选算子代码执行严格验证与自动晋升 evaluate_and_submit()；
- 支持外部 API Key 无人值守循环代码进化 evolve_with_api()。

输入/输出：
- 输入：niche, op_type, source_code, notes
- 输出：晋升报告（promoted, reject_reason, snapshot_id, fitness）

被谁调用：
- scripts/rsi_cli.py、backend/api/rsi_admin_api.py、tests/test_rsi_evolution_loop.py
"""
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Dict, Optional

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.attribution import build_mutation_prompt_bundle
from backend.solver_v2.rsi.constitution import (
    FitnessScore,
    PROJECT_ROOT,
    compute_suite_fitness,
    verify_constitution_integrity,
    verify_operator_ast,
)
from backend.solver_v2.rsi.curriculum import load_cases_for_niche
from backend.solver_v2.rsi.gates import (
    SANDBOX_DEV_LIMIT, SuiteStats, gate_cases, gate_cases_v3, gate_decision_v2,
    stats_from_fitness,
)
from backend.solver_v2.rsi.genome import OperatorBindings, SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.llm_provider import LLMMutatorProvider
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.registry import EXPECTED_ENTRYPOINTS, OperatorRegistry

_V3_SUITES = ("dev_select", "dev_confirm", "val_v3", "frozen_v3")

# 沙盒单题超时预算（秒）：实际时限 = max(调用方给的 timeout_s, 该值 × 题数)。
# 单题实测 10~17 秒（并发抢占时更慢），留 2 倍余量，仅用于拦死循环。
PER_CASE_TIMEOUT_S = float(os.environ.get("RSI_SANDBOX_PER_CASE_S") or 25.0)


class CodeEvolver:
    """类 AlphaEvolve 算子代码自动进化与沙盒闯关器。"""

    def __init__(
        self,
        archive: MAPElitesArchive,
        registry: OperatorRegistry,
        ledger: RSILedger,
    ) -> None:
        self.archive = archive
        self.registry = registry
        self.ledger = ledger

    def propose(self, niche: str, op_type: str = "scorer") -> Dict[str, Any]:
        """导出结构化错题归因诊断包，供 Carbon Agent 或外部大模型变异。"""
        verify_constitution_integrity()
        return build_mutation_prompt_bundle(niche, op_type, self.archive, self.registry, self.ledger)

    def _baseline_suites(
        self,
        niche: str,
        parent: SolverGenome,
        *,
        max_steps: int,
        workers: Optional[int] = None,
        limits: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        """父代在三套件上的基线战力（与候选沙盒用**同一套题**，否则比较无效）。"""
        out: Dict[str, Any] = {}
        all_cases = gate_cases(niche, self.ledger)
        cases = {s: (all_cases[s][: int(limits[s])] if limits and s in limits else all_cases[s])
                 for s in ("dev", "val", "frozen_v2")}
        with ParallelEvaluator(registry=self.registry, workers=workers, max_steps=max_steps) as ev:
            batch = ev.evaluate_many(
                [(parent, cases[s]) for s in ("dev", "val", "frozen_v2")], max_steps=max_steps,
            )
            for sname, (records, _fit) in zip(("dev", "val", "frozen_v2"), batch):
                out[sname] = SuiteStats.from_records(sname, records)
        return out

    def _run_in_sandbox(
        self,
        niche: str,
        op_type: str,
        source_code: str,
        parent: SolverGenome,
        *,
        max_steps: int,
        timeout_s: float = 90.0,
        suites: Optional[tuple] = ("dev", "val", "frozen_v2"),
        limits: Optional[Dict[str, int]] = None,
    ) -> Dict[str, Any]:
        """在独立子进程里评测候选算子。

        超时按「题数」缩放：沙盒内部是一题接一题串行跑的，固定时限在并发抬高后
        会把正常评测误判成 SANDBOX_TIMEOUT（GP 种群 2→6 后就出现过一次）。
        时限的作用是拦死循环，不该成为正常工作的天花板。
        """
        from backend.solver_v2.rsi.gates import GATE_SUITE_LIMITS

        _limits = dict(GATE_SUITE_LIMITS)
        total_cases = sum(int(_limits.get(s, 3)) for s in (suites or ("dev",)))
        timeout_s = max(float(timeout_s), PER_CASE_TIMEOUT_S * max(1, total_cases))
        payload = {
            "niche": niche,
            "op_type": op_type,
            "source_code": source_code,
            "genome": parent.to_dict(),
            "suites": list(suites),
            "limits": dict(limits or {}),
            "max_steps": max_steps,
            "data_dir": str(self.registry.data_dir),
        }
        with tempfile.TemporaryDirectory(prefix="rsi_sandbox_") as tmpdir:
            p_in = Path(tmpdir) / "payload.json"
            p_out = Path(tmpdir) / "result.json"
            p_in.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "backend.solver_v2.rsi.sandbox_worker", "--payload", str(p_in), "--out", str(p_out)],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "SANDBOX_TIMEOUT"}
            if not p_out.exists():
                return {"ok": False, "error": f"SANDBOX_NO_OUTPUT(rc={proc.returncode}): {proc.stderr[:200]}"}
            return json.loads(p_out.read_text(encoding="utf-8"))

    def evaluate_and_submit(
        self,
        niche: str,
        op_type: str,
        source_code: str,
        *,
        notes: str = "",
        max_steps: int = 12000,
        sandbox_timeout_s: float = 90.0,
    ) -> Dict[str, Any]:
        """AST 安全审计 -> 子进程沙盒三级闯关 -> 胜出自动落盘并晋升快照。"""
        verify_constitution_integrity()
        entry_fn = EXPECTED_ENTRYPOINTS.get(op_type)
        if not entry_fn:
            raise ValueError(f"不支持的算子类型: {op_type!r}")

        parent = self.archive.get_genome_for_niche(niche)
        op_id = f"{op_type}_{niche[:6]}_g{parent.generation + 1}"
        ok, reasons = verify_operator_ast(source_code, entry_fn)
        if not ok:
            self.ledger.record_generation({
                "gen_uid": op_id, "niche": niche, "mutation_type": "code",
                "parent_genome_id": parent.genome_id, "candidate_genome_id": op_id,
                "op_type": op_type, "op_id": op_id, "promoted": False,
                "reject_reason": "AST_REJECT:" + ";".join(reasons),
                "diff_summary": notes or f"AST 拒绝 ({op_type})",
            })
            return {"promoted": False, "reject_reason": "AST_REJECT", "reasons": reasons}

        # 沙盒是单进程串行跑题，dev 池 40 道会让单次晋升评估超过 20 分钟（实测周期被拖到 53 分钟）。
        # 代码路径统一用 SANDBOX_DEV_LIMIT，且基线/候选取同一批题。
        sandbox_limits = {"dev": int(SANDBOX_DEV_LIMIT)}
        base_scores = self._baseline_suites(niche, parent, max_steps=max_steps,
                                            limits=sandbox_limits)
        cur_rec = self.archive.get_elite_record(niche)
        if not cur_rec.get("fitness"):
            self.archive.update_baseline_metrics(niche, base_scores["dev"].fitness())

        sb = self._run_in_sandbox(
            niche, op_type, source_code, parent,
            max_steps=max_steps, timeout_s=sandbox_timeout_s,
            limits=sandbox_limits,
        )
        if not sb.get("ok"):
            err = str(sb.get("error") or "SANDBOX_FAIL")
            self.ledger.record_generation({
                "gen_uid": op_id, "niche": niche, "mutation_type": "code",
                "parent_genome_id": parent.genome_id, "candidate_genome_id": op_id,
                "op_type": op_type, "op_id": op_id, "promoted": False,
                "reject_reason": err,
                "diff_summary": notes or f"沙盒失败 ({op_type})",
            })
            return {"promoted": False, "reject_reason": err}

        rec = sb.get("records") or {}
        cand_dev = FitnessScore.from_dict(sb["suites"]["dev"])
        base_dev = base_scores["dev"].fitness()
        if cand_dev.sort_key() <= base_dev.sort_key():
            reason = "NO_DEV_GAIN"
            self.ledger.record_generation({
                "gen_uid": op_id, "niche": niche, "mutation_type": "code",
                "parent_genome_id": parent.genome_id, "candidate_genome_id": op_id,
                "op_type": op_type, "op_id": op_id, "promoted": False,
                "reject_reason": reason,
                "dev_util": cand_dev.avg_utilization_pct,
                "gap_to_ub": cand_dev.avg_gap_to_ub_pct,
                "rigid_pct": cand_dev.avg_rigid_fulfillment_pct,
                "delta_util": round(cand_dev.avg_utilization_pct - base_dev.avg_utilization_pct, 4),
                "diff_summary": notes or f"代码进化沙盒初筛未涨分 ({op_type})",
            })
            return {"promoted": False, "reject_reason": reason, "dev": cand_dev.to_dict()}

        # 沙盒初筛通过：登记算子并跑完整 v3 统计门禁（dev_select/dev_confirm/val_v3/frozen_v3）
        op_path = self.registry.register_operator_code(op_type, op_id, source_code)
        promoted_kept = False
        try:
            ops_dict = asdict(parent.operators)
            ops_dict[f"{op_type}_op_id"] = op_id
            new_genome = SolverGenome(
                genome_id=f"{niche[:8]}_code_g{parent.generation + 1}",
                niche=niche,
                generation=parent.generation + 1,
                parent_id=parent.genome_id,
                weights=parent.weights,
                search=parent.search,
                operators=OperatorBindings(**ops_dict),
                notes=notes or f"代码进化算子 {op_id}",
            )
            v3_cases = gate_cases_v3(niche, self.ledger)
            with ParallelEvaluator(registry=self.registry, max_steps=max_steps) as ev:
                pairs = [(parent, v3_cases[s]) for s in _V3_SUITES] + \
                        [(new_genome, v3_cases[s]) for s in _V3_SUITES]
                batch = ev.evaluate_many(pairs, max_steps=max_steps)
            base_stats = {s: SuiteStats.from_records(s, batch[i][0])
                          for i, s in enumerate(_V3_SUITES)}
            cand_stats = {s: SuiteStats.from_records(s, batch[len(_V3_SUITES) + i][0])
                          for i, s in enumerate(_V3_SUITES)}
            decision = gate_decision_v2(cand_stats, base_stats)
            if not decision.promoted:
                reason = decision.reason
                self.ledger.record_generation({
                    "gen_uid": op_id, "niche": niche, "mutation_type": "code",
                    "parent_genome_id": parent.genome_id, "candidate_genome_id": op_id,
                    "op_type": op_type, "op_id": op_id, "promoted": False,
                    "reject_reason": reason,
                    "dev_util": cand_stats["dev_select"].util,
                    "val_util": cand_stats["val_v3"].util,
                    "frozen_util": cand_stats["frozen_v3"].util,
                    "gap_to_ub": cand_stats["dev_select"].gap,
                    "rigid_pct": cand_stats["dev_select"].rigid,
                    "delta_util": round(cand_stats["dev_select"].util - base_stats["dev_select"].util, 4),
                    "diff_summary": notes or f"代码进化未晋升: {reason}",
                    "metrics": decision.to_dict(),
                })
                return {
                    "promoted": False, "reject_reason": reason, "dev_gain": decision.dev_gain,
                    "dev_select": cand_stats["dev_select"].fitness().to_dict(),
                    "val_v3": cand_stats["val_v3"].fitness().to_dict(),
                    "frozen_v3": cand_stats["frozen_v3"].fitness().to_dict(),
                }

            snap_id = self.archive.promote_elite(
                niche, new_genome, cand_stats["dev_select"].fitness(), mutation_type="code",
                op_type=op_type,
                diff_summary=notes or (f"新算子 {op_id} (dev_select "
                                       f"{base_stats['dev_select'].util:.2f}%->{cand_stats['dev_select'].util:.2f}%)"),
                val_util=cand_stats["val_v3"].util, frozen_util=cand_stats["frozen_v3"].util,
                base_fitness=base_stats["dev_select"].fitness(),
                extra_metrics={"gate": decision.to_dict()},
            )
            result = {
                "promoted": True, "snapshot_id": snap_id, "op_id": op_id,
                "op_path": str(op_path),
                "delta_dev_util_pct": round(cand_stats["dev_select"].util - base_stats["dev_select"].util, 4),
                "dev_select": cand_stats["dev_select"].fitness().to_dict(),
                "val_v3": cand_stats["val_v3"].fitness().to_dict(),
                "frozen_v3": cand_stats["frozen_v3"].fitness().to_dict(),
            }
            if snap_id is None:  # W0 冻结期：账本已记 PROMOTION_FROZEN，不切换冠军
                result.update({"promoted": False, "snapshot_id": None,
                               "reject_reason": "PROMOTION_FROZEN"})
            else:
                promoted_kept = True
            return result
        finally:
            if not promoted_kept:
                op_path.unlink(missing_ok=True)

    def evolve_with_api(
        self,
        niche: str,
        op_type: str = "scorer",
        *,
        rounds: int = 3,
        max_steps: int = 12000,
        provider: Optional[LLMMutatorProvider] = None,
        progress_cb=None,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """使用外部大模型 API 自动执行多轮代码变异与沙盒闯关。"""
        llm = provider or LLMMutatorProvider()
        if not llm.is_configured():
            raise RuntimeError("未检测到 RSI_LLM_API_KEY，请配置后使用 API 挂机模式，或直接使用 Carbon CLI 模式。")
        results = []
        promotions = 0
        for r in range(1, max(1, int(rounds)) + 1):
            if cancel_check is not None and cancel_check():
                break
            bundle = self.propose(niche, op_type)
            code = llm.generate_operator_code(bundle["prompt"])
            res = self.evaluate_and_submit(
                niche, op_type, code,
                notes=f"API 自动进化轮次 {r}/{rounds} ({llm.model})",
                max_steps=max_steps,
            )
            results.append(res)
            if res.get("promoted"):
                promotions += 1
            if progress_cb is not None:
                progress_cb(r / max(1, int(rounds)) * 100.0, f"[{niche}] API 代码进化 {r}/{rounds} | 晋升 {promotions} 次")
        return {"niche": niche, "op_type": op_type, "rounds": len(results), "promotions": promotions, "details": results}
