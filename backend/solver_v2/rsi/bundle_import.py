"""
签名 Bundle 导入器：AST 复审 + 本地三道门禁复跑 + 快照不覆盖合并与原子激活。

用途：
- 接收 `sync_bundle.py` 导出的已签名 Bundle，在**目标机本地**重新验证一切：
  验签 → 宪法指纹一致 → 引擎指纹一致（不一致只入库不激活）→ 算子重跑 AST 审计 →
  dev/val/frozen_v2 三道门禁（用本地算力复算，兜底跨平台浮点差异）→
  快照 ID 冲突则新建 ID 合并（绝不覆盖本地历史）→ 可选原子激活；
- 未通过门禁的场景**保持本地冠军不变**，绝不降级。

输入/输出：
- 输入：bundle 目录、data_dir、注册表/档案馆/账本、是否激活、评测预算
- 输出：导入报告（验签结果、各场景门禁明细、合并快照 ID、错误列表）

被谁调用：
- scripts/rsi_sync.py、tests/test_rsi_sync_bundle.py
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import verify_operator_ast
from backend.solver_v2.rsi.gates import (
    SuiteStats,
    gate_cases_v3,
    gate_decision_v2,
    gate_v3_suite_limits,
)
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.ledger_incremental import append_generation_row, append_hard_case_row
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
from backend.solver_v2.rsi.registry import BUILTIN_OPERATOR_IDS, EXPECTED_ENTRYPOINTS, OperatorRegistry
from backend.solver_v2.rsi.sync_bundle import (
    MANIFEST_NAME,
    verify_bundle,
)

_OP_FIELDS = ("block_op_id", "scorer_op_id", "lns_op_id")
_MODEL_FIELDS = ("value_pruner_id", "policy_id")
_V3_SUITES = ("dev_select", "dev_confirm", "val_v3", "frozen_v3")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stage_assets(bundle_dir: Path, staging_dir: Path) -> Tuple[Dict[Tuple[str, str], str], List[str]]:
    """把 bundle 内算子/模型复制进 staging，并对每个算子源码重跑 AST 静态审计。"""
    sources: Dict[Tuple[str, str], str] = {}
    errors: List[str] = []
    for path in sorted((bundle_dir / "operators").rglob("*.py")):
        op_type, op_id = path.parent.name, path.stem
        entry = EXPECTED_ENTRYPOINTS.get(op_type)
        if entry is None:
            errors.append(f"UNKNOWN_OP_TYPE:{op_type}")
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"READ_FAIL:{path.name}:{exc}")
            continue
        ok, reasons = verify_operator_ast(source, entry)
        if not ok:
            errors.append(f"AST_REJECT:{op_type}:{op_id}:{';'.join(reasons)}")
            continue
        target = staging_dir / "operators" / op_type / f"{op_id}.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
        sources[(op_type, op_id)] = source
    for path in sorted((bundle_dir / "models").glob("*")) if (bundle_dir / "models").exists() else []:
        if not path.is_file():
            continue
        target = staging_dir / "models" / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return sources, errors


def _missing_operators(genome: SolverGenome, staged: Dict[Tuple[str, str], str],
                       local: OperatorRegistry) -> List[str]:
    """检查基因组引用的自定义算子是否在 bundle 或本地注册表里存在（防静默回退）。"""
    missing: List[str] = []
    for field in _OP_FIELDS:
        op_type = field.split("_")[0]
        op_id = getattr(genome.operators, field, None)
        if not op_id or op_id == BUILTIN_OPERATOR_IDS.get(op_type):
            continue
        if (op_type, op_id) in staged:
            continue
        if (local.operators_dir / op_type / f"{op_id}.py").exists():
            continue
        missing.append(f"{op_type}:{op_id}")
    return missing


def _missing_models(genome: SolverGenome, staging_dir: Path, data_dir: Path) -> List[str]:
    """检查基因组引用的模型权重是否存在于 staging 或本地 models 目录。"""
    missing: List[str] = []
    for field in _MODEL_FIELDS:
        model_id = getattr(genome.operators, field, None)
        if not model_id or str(model_id).startswith("builtin"):
            continue
        found = any(
            (root / "models" / f"{model_id}{ext}").exists()
            for root in (staging_dir, data_dir)
            for ext in (".json", ".npz")
        )
        if not found:
            missing.append(f"{field}:{model_id}")
    return missing


def _apply_ledger_increments(bundle_dir: Path, ledger: RSILedger) -> Dict[str, int]:
    """把账本增量 JSONL 幂等回灌（代数按 gen_uid+候选去重，错题按 case_id 去重）。"""
    stats = {"generations": 0, "hard_cases": 0}
    for name, fn in (("generations.jsonl", append_generation_row), ("hard_cases.jsonl", append_hard_case_row)):
        path = bundle_dir / "ledger" / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if fn(ledger, row):
                stats[name.split(".")[0]] += 1
    return stats


def import_bundle(
    bundle_dir: Path,
    *,
    data_dir: Path,
    registry: OperatorRegistry,
    archive: MAPElitesArchive,
    ledger: Optional[RSILedger] = None,
    key: Optional[str] = None,
    activate: bool = False,
    max_steps: int = 12000,
    workers: int = 0,
    gate_limits: Optional[Sequence[Tuple[str, int]]] = None,
    run_gates: bool = True,
) -> Dict[str, Any]:
    """执行完整导入流水线；任何安全校验失败都不会改动本地激活状态。"""
    bundle_dir, data_dir = Path(bundle_dir), Path(data_dir)
    ledger = ledger or archive.ledger
    effective_limits = tuple(gate_limits) if gate_limits is not None else gate_v3_suite_limits()
    report: Dict[str, Any] = {
        "bundle_dir": str(bundle_dir), "imported": False, "activated": False,
        "gates": {}, "errors": [], "ledger_increments": {}, "snapshot_id": None,
    }
    check = verify_bundle(bundle_dir, key=key)
    report.update({
        "signature_ok": check["signature_ok"], "files_ok": check["files_ok"],
        "constitution_match": check["constitution_match"], "engine_match": check["engine_match"],
        "errors": list(check["errors"]),
    })
    if not (check["signature_ok"] and check["files_ok"]):
        report["reason"] = "SIGNATURE_OR_FILES_INVALID"
        return report
    if not check["constitution_match"]:
        report["reason"] = "CONSTITUTION_MISMATCH"
        return report

    manifest = check["manifest"] or {}
    bundle_id = str(manifest.get("bundle_id") or bundle_dir.name)
    if not check["engine_match"]:
        incoming = data_dir / "bundles" / "incoming" / bundle_id
        if incoming.exists():
            shutil.rmtree(incoming)
        shutil.copytree(bundle_dir, incoming)
        report.update({"reason": "ENGINE_FINGERPRINT_MISMATCH", "staged_path": str(incoming)})
        return report

    staging_dir = data_dir / "bundles" / "staging" / bundle_id
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    staged_ops, ast_errors = _stage_assets(bundle_dir, staging_dir)
    if ast_errors:
        report.update({"reason": "OPERATOR_AST_REJECT", "errors": ast_errors})
        return report
    report["ledger_increments"] = _apply_ledger_increments(bundle_dir, ledger)

    snapshot = json.loads((bundle_dir / "snapshot.json").read_text(encoding="utf-8"))
    elites = snapshot.get("elites") or {}
    staged_registry = OperatorRegistry(data_dir=staging_dir)
    evaluator = ParallelEvaluator(
        registry=staged_registry, workers=(workers or 0), deterministic=True,
        max_steps=max_steps, budget_s=2.5, seed=42,
    )
    merged_state = json.loads(json.dumps(archive.get_active_state()))
    passed_niches: List[str] = []
    try:
        for niche, elite in elites.items():
            cand_dict = (elite or {}).get("genome") or {}
            if not cand_dict:
                continue
            cand = SolverGenome.from_dict(cand_dict)
            local_genome = archive.get_genome_for_niche(niche)
            if cand.to_dict() == local_genome.to_dict():
                # 与本地完全一致：视为已生效（幂等导入），无需复算门禁
                report["gates"][niche] = {"passed": True, "reason": "IDENTICAL"}
                passed_niches.append(niche)
                continue
            missing = _missing_operators(cand, staged_ops, registry)
            if missing:
                report["gates"][niche] = {"passed": False, "reason": "MISSING_OPERATOR", "detail": missing}
                continue
            if not run_gates:
                report["gates"][niche] = {"passed": True, "reason": "GATES_SKIPPED(dangerous)"}
                passed_niches.append(niche)
                merged_state.setdefault("elites", {})[niche] = {
                    "genome": cand_dict,
                    "fitness": (elite or {}).get("fitness"),
                    "legacy_baseline_util": (elite or {}).get("legacy_baseline_util"),
                    "updated_at": _utc_now(),
                }
                continue
            gate = _run_niche_gate(niche, cand, local_genome, evaluator, ledger, effective_limits, max_steps)
            report["gates"][niche] = gate
            if gate["passed"]:
                passed_niches.append(niche)
                merged_state.setdefault("elites", {})[niche] = {
                    "genome": cand_dict,
                    "fitness": gate["cand_dev"],
                    "legacy_baseline_util": (elite or {}).get("legacy_baseline_util"),
                    "updated_at": _utc_now(),
                }

        gc_dict = snapshot.get("global_champion")
        if isinstance(gc_dict, dict) and gc_dict:
            gc_genome = SolverGenome.from_dict(gc_dict)
            gc_missing = _missing_operators(gc_genome, staged_ops, registry) + _missing_models(
                gc_genome, staging_dir, data_dir
            )
            if gc_missing:
                report["global_champion_error"] = {"reason": "MISSING_ASSETS", "detail": gc_missing}
            else:
                local_gc_dict = merged_state.get("global_champion")
                if not run_gates or not local_gc_dict or gc_dict == local_gc_dict:
                    merged_state["global_champion"] = gc_dict
                    report["global_champion_imported"] = True
                else:
                    local_gc = SolverGenome.from_dict(local_gc_dict)
                    gc_gate = _run_niche_gate(
                        gc_genome.niche or "general_standard",
                        gc_genome,
                        local_gc,
                        evaluator,
                        ledger,
                        effective_limits,
                        max_steps,
                    )
                    report["gates"]["global_champion"] = gc_gate
                    if gc_gate["passed"]:
                        merged_state["global_champion"] = gc_dict
                        report["global_champion_imported"] = True
    finally:
        evaluator.close()

    if not passed_niches and not report.get("global_champion_imported"):
        report["reason"] = "NO_NICHE_PASSED_GATE"
        return report

    # 门禁通过后才把算子与模型正式落盘（未通过则永不下沉到生产目录）
    for (op_type, op_id) in staged_ops:
        registry.register_operator_code(op_type, op_id, staged_ops[(op_type, op_id)])
    for path in sorted((staging_dir / "models").glob("*")) if (staging_dir / "models").exists() else []:
        target = data_dir / "models" / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)

    gen = int(merged_state.get("generation_num", 0)) + 1
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    niche_tag = (passed_niches[0] if passed_niches else "global")[:6]
    snap_id = f"snap_import_gen{gen}_{niche_tag}_{stamp}"
    while (archive.snapshots_dir / f"{snap_id}.json").exists():
        snap_id = f"{snap_id}x"
    merged_state.update({
        "active_snapshot_id": snap_id,
        "generation_num": gen,
        "trigger_niche": ",".join(passed_niches) if passed_niches else "global_champion",
        "summary": f"跨机导入 {bundle_id}: {', '.join(passed_niches) if passed_niches else 'global_champion'}",
        "updated_at": _utc_now(),
    })
    snap_path = archive.snapshots_dir / f"{snap_id}.json"
    snap_path.write_text(json.dumps(merged_state, ensure_ascii=False, indent=2), encoding="utf-8")
    report.update({"imported": True, "snapshot_id": snap_id, "passed_niches": passed_niches})
    freeze = str(os.environ.get("RSI_PROMOTION_FREEZE") or "0").strip().lower() in ("1", "true", "yes", "on")
    if activate:
        if freeze:
            report["activated"] = False
            report["freeze_blocked"] = True
            report["reason"] = "PROMOTION_FROZEN"
        else:
            archive.rollback(snap_id)
            report["activated"] = True
    return report


def _run_niche_gate(
    niche: str,
    cand: SolverGenome,
    local: SolverGenome,
    evaluator: ParallelEvaluator,
    ledger: RSILedger,
    gate_limits: Sequence[Tuple[str, int]],
    max_steps: int,
) -> Dict[str, Any]:
    """对单场景复跑 v3 四套件统计门禁（gate_decision_v2）。"""
    v3_cases = gate_cases_v3(niche, ledger=ledger)
    limit_map = dict(gate_limits or ())
    cases_by_suite = {
        suite: (v3_cases[suite][: limit_map[suite]] if suite in limit_map else v3_cases[suite])
        for suite in _V3_SUITES
    }
    pairs = [(local, cases_by_suite[s]) for s in _V3_SUITES] + \
            [(cand, cases_by_suite[s]) for s in _V3_SUITES]
    batch = evaluator.evaluate_many(pairs, max_steps=max_steps)
    local_stats = {s: SuiteStats.from_records(s, batch[i][0]) for i, s in enumerate(_V3_SUITES)}
    cand_stats = {
        s: SuiteStats.from_records(s, batch[len(_V3_SUITES) + i][0])
        for i, s in enumerate(_V3_SUITES)
    }
    decision = gate_decision_v2(cand_stats, local_stats)
    return {
        "passed": bool(decision.promoted),
        "reason": decision.reason,
        "cand_dev": cand_stats["dev_select"].fitness().to_dict(),
        "local_dev": local_stats["dev_select"].fitness().to_dict(),
        "dev_delta_pct": round(cand_stats["dev_select"].util - local_stats["dev_select"].util, 4),
        "val_delta_pct": round(cand_stats["val_v3"].util - local_stats["val_v3"].util, 4),
        "frozen_delta_pct": round(cand_stats["frozen_v3"].util - local_stats["frozen_v3"].util, 4),
        "gate": decision.to_dict(),
    }
