"""
冠军统一重测（T3）：用**同一套门禁题**把 6 个场景的现任冠军全部重新评测一遍。

为什么需要：
- 历史晋升里，不同路径（CMA-ES / GP / distill）用了不同题数与阈值，导致
  `elites[*].fitness` 口径混杂、快照 avg_util 不可比（P2）；
- 本模块只更新"度量"，不换基因组、不算晋升（ledger 记 promoted=0 / REBASELINE）。

输入/输出：
- 输入：archive / registry / ledger、max_steps、workers
- 输出：
  - `elites[niche]["fitness"]`（dev 口径）、`elites[niche]["gate_fitness"]`（三套件）；
  - 快照 `snap_rebaseline_<ts>.json`；
  - `reports/champion_board.json`（含 val_informative_cases 与 WARN）

被谁调用：
- 部署前人工执行（`python -m backend.solver_v2.rsi.champion_rebaseline`）；
- daemon 每 RSI_REBASELINE_EVERY 个周期自动调用一次。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from backend.solver_v2.rsi.eval_cache import DeterministicEvalCache
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.adapter import solve_with_engine
from backend.solver_v2.rsi.gates import NEUTRAL_GAP, SuiteStats, gate_cases_v3
from backend.solver_v2.rsi.genome import NICHES
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator

MIN_INFORMATIVE_VAL = 2


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _legacy_mean_util(cases, *, budget_s: float = 2.0) -> Optional[float]:
    """用冻结老单体在同一 dev 题集上的平均利用率（W1.2 的 legacy_baseline_util）。"""
    utils = []
    for case in cases:
        try:
            container = InputAdapter.parse_container(case["container"])
            skus = InputAdapter.parse_cargo_list(case["manifest"])
            plan = solve_with_engine(container, skus, engine="legacy", budget_s=budget_s, seed=42)
            utils.append(float(plan.score.volume_utilization_pct))
        except Exception:  # noqa: BLE001 - 单题失败不阻断重测
            continue
    return round(sum(utils) / len(utils), 4) if utils else None


def rebaseline_all(archive, registry, ledger, *, max_steps: int = 6000,
                   workers: Optional[int] = None,
                   cache: Optional[DeterministicEvalCache] = None) -> Dict[str, Any]:
    """用 v3 四套件重测 6 场景冠军并落盘（幂等、确定性；基线走缓存）。"""
    state = json.loads(json.dumps(archive.get_active_state()))
    elites = state.setdefault("elites", {})
    board: Dict[str, Any] = {}
    warns = []
    cache_hits = 0
    dev_fitness: Dict[str, Any] = {}
    legacy_utils: Dict[str, Optional[float]] = {}
    with ParallelEvaluator(registry=registry, workers=workers, max_steps=max_steps) as evaluator:
        if cache is None and bool(evaluator.deterministic):
            try:
                cache = DeterministicEvalCache(evaluator.data_dir)
            except Exception:  # noqa: BLE001 - 缓存故障不得阻断重测
                cache = None
        for niche in NICHES:
            genome = archive.get_genome_for_niche(niche)
            cases = gate_cases_v3(niche, ledger)
            stats: Dict[str, SuiteStats] = {}
            records_by_suite: Dict[str, Any] = {}
            for suite, suite_cases in cases.items():
                key = None
                records = None
                if cache is not None:
                    key = cache.make_key(
                        genome, registry, suite, suite_cases,
                        max_steps=max_steps, budget_s=8.0, seed=evaluator.seed,
                        deterministic=evaluator.deterministic,
                        wall_factor=evaluator.wall_factor,
                        case_timeout_s=evaluator.case_timeout_s,
                    )
                    records = cache.get(key, role="baseline", deterministic=evaluator.deterministic)
                if records is not None:
                    cache_hits += 1
                else:
                    records, _fit = evaluator.evaluate_suite(
                        genome, suite_cases, max_steps=max_steps, budget_s=8.0)
                    if cache is not None and key is not None:
                        cache.put(key, records, role="baseline",
                                  deterministic=evaluator.deterministic)
                stats[suite] = SuiteStats.from_records(suite, records)
                records_by_suite[suite] = records
            dev_all = SuiteStats.from_records(
                "dev", list(records_by_suite.get("dev_select", [])) + list(records_by_suite.get("dev_confirm", [])))
            val_n = sum(1 for g in stats["val_v3"].gaps if g >= NEUTRAL_GAP)
            if val_n < MIN_INFORMATIVE_VAL:
                warns.append(f"{niche}: val 有效题只有 {val_n} 道（<{MIN_INFORMATIVE_VAL}），建议人工补题")
            entry = elites.setdefault(niche, {})
            entry["fitness"] = dev_all.fitness().to_dict()
            entry["gate_fitness"] = {name: st.fitness().to_dict() for name, st in stats.items()}
            legacy_util = _legacy_mean_util(list(cases["dev_select"]) + list(cases["dev_confirm"]))
            if legacy_util is not None:
                entry["legacy_baseline_util"] = legacy_util
            entry["rebaselined_at"] = _now()
            dev_fitness[niche] = dev_all.fitness()
            legacy_utils[niche] = legacy_util
            board[niche] = {
                "generation": int(entry.get("genome", {}).get("generation", 0)),
                "dev": {"util": round(dev_all.util, 4), "gap": round(dev_all.gap, 4),
                        "rigid": round(dev_all.rigid, 4), "cases": dev_all.case_count},
                "dev_select": {"util": round(stats["dev_select"].util, 4),
                               "gap": round(stats["dev_select"].gap, 4),
                               "cases": stats["dev_select"].case_count},
                "dev_confirm": {"util": round(stats["dev_confirm"].util, 4),
                                "gap": round(stats["dev_confirm"].gap, 4),
                                "cases": stats["dev_confirm"].case_count},
                "val_v3": {"util": round(stats["val_v3"].util, 4), "gap": round(stats["val_v3"].gap, 4),
                           "rigid": round(stats["val_v3"].rigid, 4),
                           "cases": stats["val_v3"].case_count, "informative": val_n},
                "frozen_v3": {"util": round(stats["frozen_v3"].util, 4),
                              "gap": round(stats["frozen_v3"].gap, 4),
                              "rigid": round(stats["frozen_v3"].rigid, 4),
                              "cases": stats["frozen_v3"].case_count},
                "genome_id": (entry.get("genome") or {}).get("genome_id"),
                "ops": (entry.get("genome") or {}).get("operators") or {},
            }
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    snap_id = f"snap_rebaseline_{ts}"
    summary = f"统一重测 {ts}（同一题集，promoted=0）"
    archive.write_state_snapshot(state, snap_id, summary)
    for niche, fitness in dev_fitness.items():
        try:
            archive.update_baseline_metrics(niche, fitness, legacy_util=legacy_utils.get(niche))
        except Exception:  # noqa: BLE001 - 度量回写失败不得阻断重测
            pass
    ledger.save_snapshot_meta(snap_id, int(state.get("generation_num", 0)), "all", summary,
                              float(sum(v["dev"]["util"] for v in board.values()) / max(1, len(board))),
                              float(sum(v["dev"]["gap"] for v in board.values()) / max(1, len(board))),
                              state)
    for niche, row in board.items():
        ledger.record_generation({
            "gen_uid": f"{snap_id}:{niche}", "niche": niche, "mutation_type": "rebaseline",
            "parent_genome_id": None, "candidate_genome_id": row["genome_id"],
            "op_type": "measure", "op_id": row["genome_id"], "promoted": False,
            "reject_reason": "REBASELINE",
            "dev_util": row["dev"]["util"], "val_util": row["val_v3"]["util"],
            "frozen_util": row["frozen_v3"]["util"], "gap_to_ub": row["dev"]["gap"],
            "rigid_pct": row["dev"]["rigid"], "delta_util": 0.0,
            "diff_summary": "统一题集重测（不晋升）",
            "metrics": {"board": row, "snap": snap_id},
        })
    data_dir = Path(getattr(archive, "data_dir", "."))
    out = data_dir / "reports" / "champion_board.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"generated_at": _now(), "snapshot_id": snap_id,
                               "warnings": warns, "niches": board}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    return {"snapshot_id": snap_id, "warnings": warns, "board_path": str(out),
            "board": board, "cache_hits": cache_hits}


def maybe_rebaseline(archive, registry, ledger, cycle: int, *, every: int = 50,
                     max_steps: int = 6000, workers: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """daemon 周期钩子：每 `every` 个周期重测一次（env RSI_REBASELINE_EVERY 可覆盖）。"""
    try:
        every = int(os.environ.get("RSI_REBASELINE_EVERY") or every)
    except ValueError:
        pass
    if every <= 0 or int(cycle) % every != 0:
        return None
    return rebaseline_all(archive, registry, ledger, max_steps=max_steps, workers=workers)


def safe_rebaseline(daemon, cycle: int, *, max_steps: Optional[int] = None) -> Dict[str, Any]:
    """daemon 调用包装：任何异常都只记录，绝不打断周期。"""
    try:
        res = maybe_rebaseline(daemon.archive, daemon.registry, daemon.ledger, cycle,
                               max_steps=int(max_steps or daemon.config.max_steps),
                               workers=daemon.config.resolved_workers())
        return res or {}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    """命令行入口：在真实 data/rsi 上执行一次统一重测。"""
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.ledger import RSILedger
    from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR, OperatorRegistry

    data_dir = Path(os.environ.get("RSI_DATA_DIR") or DEFAULT_RSI_DATA_DIR)
    ledger = RSILedger(data_dir / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=data_dir)
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    res = rebaseline_all(archive, registry, ledger)
    print(json.dumps({k: res[k] for k in ("snapshot_id", "warnings", "board_path")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
