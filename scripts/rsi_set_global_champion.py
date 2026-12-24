"""
W5.2 设置全局冠军：基于统一全场景综合考卷（6 场景并集）评估并挑选 `global_champion`。

用途：
- 严禁跨不同考卷硬比 `elites` 分数；
- 在统一全场景综合考卷（默认 `val_v3` 的 6 场景均衡并集，可选 `frozen_v3` 或自定义 JSON）
  上并行评测健康通用候选（`enable_composite=True`、`enable_floor_first=True`、
  `lns_iters>=8`、`top_cap_floor_penalty>=16`），选出综合得分最高的通用冠军；
- 写入新快照 `snap_global_<ts>`，保留历史快照支持 1 秒热回滚。

输入/输出：
- 输入：--data-dir / --suite / --per-niche / --max-steps / --workers / --niche / --dry-run
- 输出：JSON 格式的候选排行榜、快照 ID 与所选全局冠军

被谁调用：
- W5.2 / P0-1 上线或训练出新的通用候选后手动执行
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.constitution import FitnessScore  # noqa: E402
from backend.solver_v2.rsi.curriculum import SUITE_PATHS, niche_of_case  # noqa: E402
from backend.solver_v2.rsi.genome import NICHES, SolverGenome, build_seed_genomes  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR, OperatorRegistry  # noqa: E402
from backend.solver_v2.rsi.routing import is_healthy_global_candidate  # noqa: E402


def load_unified_cases(suite: str = "val_v3", *, per_niche: int = 4) -> List[Dict[str, Any]]:
    """加载统一全场景综合考卷（按 6 个场景均衡抽取，per_niche<=0 取全量）。"""
    path = SUITE_PATHS.get(suite) or Path(suite)
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    raw_cases = payload.get("cases") if isinstance(payload, dict) else payload
    if not isinstance(raw_cases, list) or not raw_cases:
        raise RuntimeError(f"考卷为空或格式无效: {path}")
    if per_niche <= 0:
        return list(raw_cases)
    buckets: Dict[str, List[Dict[str, Any]]] = {n: [] for n in NICHES}
    for case in raw_cases:
        niche = niche_of_case(case)
        if niche in buckets and len(buckets[niche]) < per_niche:
            buckets[niche].append(case)
        if all(len(v) >= per_niche for v in buckets.values()):
            break
    selected: List[Dict[str, Any]] = []
    for niche in NICHES:
        selected.extend(buckets[niche])
    return selected


def collect_healthy_candidates(
    archive: MAPElitesArchive,
    *,
    include_seeds: bool = True,
) -> List[Tuple[str, SolverGenome]]:
    """收集满足健康结构约束的候选（严禁跨考卷直接比精英旧分）。"""
    elites = archive.get_active_state().get("elites") or {}
    pool: List[Tuple[str, SolverGenome]] = []
    seen_ids = set()

    for niche, entry in elites.items():
        g_dict = (entry or {}).get("genome")
        if not g_dict:
            continue
        genome = SolverGenome.from_dict(g_dict)
        if genome.genome_id not in seen_ids:
            seen_ids.add(genome.genome_id)
            pool.append((f"elite:{niche}", genome))

    if include_seeds:
        for niche, seed_g in build_seed_genomes().items():
            if is_healthy_global_candidate(seed_g, strict_penalty=True) and seed_g.genome_id not in seen_ids:
                seen_ids.add(seed_g.genome_id)
                pool.append((f"seed:{niche}", seed_g))

    strict = [(src, g) for src, g in pool if is_healthy_global_candidate(g, strict_penalty=True)]
    if strict:
        return strict
    relaxed = [(src, g) for src, g in pool if is_healthy_global_candidate(g, strict_penalty=False)]
    return relaxed or pool


def _best_elite(
    archive: MAPElitesArchive,
    *,
    suite: str = "val_v3",
    per_niche: int = 4,
    max_steps: int = 8000,
    budget_s: float = 2.5,
    workers: int = 0,
    include_seeds: bool = True,
) -> Tuple[str, SolverGenome, FitnessScore, List[Dict[str, Any]]]:
    """在统一全场景综合考卷上评测所有健康候选并选出最优者。"""
    candidates = collect_healthy_candidates(archive, include_seeds=include_seeds)
    if not candidates:
        raise RuntimeError("没有可用候选基因组，无法选拔全局冠军")
    cases = load_unified_cases(suite, per_niche=per_niche)
    registry = OperatorRegistry(data_dir=archive.data_dir)
    with ParallelEvaluator(
        registry=registry,
        workers=workers,
        deterministic=True,
        max_steps=max_steps,
        budget_s=budget_s,
    ) as evaluator:
        batch = evaluator.evaluate_many([(g, cases) for _, g in candidates])

    leaderboard: List[Tuple[Tuple[Any, ...], str, SolverGenome, FitnessScore]] = []
    for (src, genome), (_recs, fit) in zip(candidates, batch):
        leaderboard.append((fit.sort_key(), src, genome, fit))
    leaderboard.sort(key=lambda item: item[0], reverse=True)

    summary_rows = [
        {
            "source": src,
            "genome_id": g.genome_id,
            "avg_utilization_pct": round(f.avg_utilization_pct, 2),
            "avg_gap_to_ub_pct": round(f.avg_gap_to_ub_pct, 2),
            "avg_rigid_fulfillment_pct": round(f.avg_rigid_fulfillment_pct, 2),
            "total_hard_violations": f.total_hard_violations,
            "starved_rigid_cases": f.starved_rigid_cases,
            "top_cap_floor_penalty": g.weights.top_cap_floor_penalty,
            "lns_iters": g.search.lns_iters,
        }
        for _, src, g, f in leaderboard
    ]
    _, best_src, best_genome, best_fit = leaderboard[0]
    return best_src, best_genome, best_fit, summary_rows


def set_global(
    data_dir: Path,
    *,
    niche: Optional[str] = None,
    suite: str = "val_v3",
    per_niche: int = 4,
    max_steps: int = 8000,
    budget_s: float = 2.5,
    workers: int = 0,
    include_seeds: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    ledger = RSILedger(Path(data_dir) / "rsi_ledger.db")
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    leaderboard: List[Dict[str, Any]] = []
    if niche:
        genome = archive.get_genome_for_niche(niche)
        source: Dict[str, Any] = {"niche": niche, "genome_id": genome.genome_id, "mode": "explicit_niche"}
    else:
        best_src, genome, best_fit, leaderboard = _best_elite(
            archive,
            suite=suite,
            per_niche=per_niche,
            max_steps=max_steps,
            budget_s=budget_s,
            workers=workers,
            include_seeds=include_seeds,
        )
        source = {
            "source": best_src,
            "genome_id": genome.genome_id,
            "suite": suite,
            "avg_utilization_pct": round(best_fit.avg_utilization_pct, 2),
            "avg_gap_to_ub_pct": round(best_fit.avg_gap_to_ub_pct, 2),
        }
    state = json.loads(json.dumps(archive.get_active_state()))
    state["global_champion"] = genome.to_dict()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    snap_id = f"snap_global_{ts}"
    if not dry_run:
        summary = f"W5.2 统一考卷选拔全局冠军（{genome.genome_id}）"
        archive.write_state_snapshot(state, snap_id, summary)
        elites = state.get("elites") or {}
        avg_u, avg_g = archive._aggregate_avg_metrics(elites)
        ledger.save_snapshot_meta(
            snap_id,
            int(state.get("generation_num", 0)),
            "global",
            summary,
            avg_u,
            avg_g,
            state,
        )
    ledger.close()
    return {
        "snapshot_id": None if dry_run else snap_id,
        "source": source,
        "dry_run": dry_run,
        "genome_id": genome.genome_id,
        "leaderboard": leaderboard,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="W5.2 基于统一全场景考卷设置全局冠军")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--niche", default=None)
    parser.add_argument("--suite", default="val_v3")
    parser.add_argument("--per-niche", type=int, default=4)
    parser.add_argument("--max-steps", type=int, default=8000)
    parser.add_argument("--budget-s", type=float, default=2.5)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--no-seeds", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    res = set_global(
        Path(args.data_dir),
        niche=args.niche,
        suite=args.suite,
        per_niche=args.per_niche,
        max_steps=args.max_steps,
        budget_s=args.budget_s,
        workers=args.workers,
        include_seeds=not args.no_seeds,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
