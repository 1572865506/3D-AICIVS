"""
W5.1 场景划分消融：6 专家（A）/ 1 全局冠军（B）/ Gen-0 种子（C）对比。

用途：
- A 组：当前 MAP-Elites 六场景冠军；
- B 组：以 Gen-0 general_standard 为起点，在六场景 dev_select 并集上跑 CMA-ES；
- C 组：Gen-0 种子集合（按场景路由）；
- 在北极星固定集（默认 60 题）上比较三组 utilization / gap / rigid，按画像与场景分组报告
  bootstrap 95% CI，用于 W5.2 决策（保留 6 专家 / 合并 / 全局冠军）。

输入/输出：
- 输入：--data-dir / --limit / --b-generations / --b-population / --b-cases-per-niche
- 输出：data/rsi/reports/niche_ablation/<date>.json + .md

被谁调用：
- W5 阶段负责人决策、运维手动
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import sys
from typing import Any, Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints  # noqa: E402
from backend.solver_v2.engine.construct import solve_v2_construct  # noqa: E402
from backend.solver_v2.engine.router import extract_manifest_features  # noqa: E402
from backend.solver_v2.engine.step_budget import ExecutionBudget  # noqa: E402
from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.cmaes import CMAES  # noqa: E402
from backend.solver_v2.rsi.gates import SuiteStats, gate_cases_v3, gate_decision_v2  # noqa: E402
from backend.solver_v2.rsi.genome import NICHES, build_seed_genomes, classify_manifest_niche  # noqa: E402
from backend.solver_v2.rsi.genome_codec import BOUNDS, decode_vector, encode_genome  # noqa: E402
from backend.solver_v2.rsi.ledger import RSILedger  # noqa: E402
from backend.solver_v2.rsi.order_factory import generate_order  # noqa: E402
from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402
from backend.solver_v2.rsi.stats import bootstrap_ci  # noqa: E402

FIXED_SEED_START, FIXED_SEED_END = 98000, 98179
_SUITES = ("dev_select", "dev_confirm", "val_v3", "frozen_v3")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _north_star_cases(limit: int) -> List[Dict[str, Any]]:
    cases = []
    for seed in range(FIXED_SEED_START, FIXED_SEED_END + 1):
        cases.append(generate_order(seed))
        if limit and len(cases) >= limit:
            break
    return cases


def _solve(genome, case, max_steps: int, budget_s: float = 3.0) -> Dict[str, Any]:
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    features = extract_manifest_features(container, skus)
    route = genome.to_route_plan(budget_s=budget_s, features=features)
    placements = solve_v2_construct(
        container, skus, budget_s=budget_s, seed=42,
        options={"route_plan": route, "record_hard_cases": False,
                 "exec_budget": ExecutionBudget(max_steps=max_steps, wall_timeout_s=budget_s,
                                                deterministic=True)})
    report = validate_plan_hard_constraints(container, list(placements), skus)
    c_vol = max(float(container.volume), 1e-9)
    placed_vol = sum(float(p.volume) for p in placements)
    required = sum(int(s.quantity.required) for s in skus if not s.quantity.is_elastic)
    placed = {}
    for p in placements:
        placed[p.sku_id] = placed.get(p.sku_id, 0) + 1
    rigid = sum(min(placed.get(s.sku_id, 0), int(s.quantity.required))
                for s in skus if not s.quantity.is_elastic)
    return {"util": placed_vol / c_vol * 100.0,
            "rigid": (rigid / required * 100.0) if required else 100.0,
            "valid": bool(report.is_valid), "hard": int(report.total_hard_violations),
            "zero": len(placements) == 0}


def _train_global(base, union: Dict[str, List[Dict[str, Any]]], *, generations: int,
                  population: int, max_steps: int, seed: int = 42):
    """在并集 dev_select 上训练单个全局基因组（无场景路由）。"""
    rng = random.Random(seed)
    es = CMAES(encode_genome(base), sigma=0.18, bounds=BOUNDS,
               popsize=max(4, int(population)), seed=seed)
    best, best_fit = base, -1e9
    for _ in range(max(1, int(generations))):
        vectors = es.ask()
        candidates = [decode_vector(v, base) for v in vectors]
        with ParallelEvaluator(registry=base_registry, workers=None, deterministic=True,
                               max_steps=max_steps) as ev:
            batch = ev.evaluate_many([(c, union["dev_select"]) for c in candidates])
        fits = []
        for records, _fit in batch:
            util = sum(float(r.get("utilization_pct") or 0.0) for r in records) / max(1, len(records))
            fits.append(util)
        es.tell(vectors, fits)
        idx = max(range(len(fits)), key=lambda i: fits[i])
        if fits[idx] > best_fit:
            best, best_fit = candidates[idx], fits[idx]
    return best, best_fit


def _decide(overall: Dict[str, Any]) -> Dict[str, Any]:
    """W5.2 决策：A vs B 的 Δutil CI 位置决定保留专家/合并/全局冠军。"""
    ab = (overall.get("A_vs_B") or {}).get("util") or {}
    lo, hi = (ab.get("ci") or [0.0, 0.0])[:2]
    if lo > 0:
        decision = "KEEP_EXPERTS"
    elif hi < 0:
        decision = "GLOBAL_CHAMPION"
    else:
        decision = "MERGE_OR_GLOBAL"
    return {"decision": decision, "A_vs_B_delta": ab.get("delta"), "A_vs_B_ci": [lo, hi]}


def _pair_ci(rows: List[Dict[str, Any]], a: str, b: str, metric: str) -> Dict[str, Any]:
    by_a = {r["case_id"]: r[metric] for r in rows if r["group"] == a}
    by_b = {r["case_id"]: r[metric] for r in rows if r["group"] == b}
    ids = sorted(set(by_a) & set(by_b))
    deltas = [by_a[i] - by_b[i] for i in ids]
    if not deltas:
        return {"delta": 0.0, "ci": [0.0, 0.0], "n": 0}
    mean, lo, hi = bootstrap_ci(deltas)
    return {"delta": round(mean, 4), "ci": [lo, hi], "n": len(deltas)}


def run(data_dir: Path, *, limit: int = 60, b_generations: int = 10,
        b_population: int = 6, b_cases_per_niche: int = 8, max_steps: int = 6000) -> Dict[str, Any]:
    global base_registry
    from backend.solver_v2.rsi.registry import OperatorRegistry

    base_registry = OperatorRegistry(data_dir=data_dir)
    ledger = RSILedger(data_dir / "rsi_ledger.db")
    archive = MAPElitesArchive(data_dir=data_dir, ledger=ledger)
    seeds = build_seed_genomes()
    union: Dict[str, List[Dict[str, Any]]] = {s: [] for s in _SUITES}
    for niche in NICHES:
        cases = gate_cases_v3(niche, ledger)
        for suite in _SUITES:
            union[suite].extend(cases[suite][: int(b_cases_per_niche)])
    global_genome, train_fit = _train_global(seeds["general_standard"], union,
                                             generations=b_generations, population=b_population,
                                             max_steps=max_steps)
    # 并集版门禁：全局候选 vs Gen-0 general_standard 种子
    with ParallelEvaluator(registry=base_registry, deterministic=True, max_steps=max_steps) as ev:
        pairs = [(seeds["general_standard"], union[s]) for s in _SUITES] + \
                [(global_genome, union[s]) for s in _SUITES]
        batch = ev.evaluate_many(pairs)
    gate_base = {s: SuiteStats.from_records(s, batch[i][0]) for i, s in enumerate(_SUITES)}
    gate_cand = {s: SuiteStats.from_records(s, batch[len(_SUITES) + i][0])
                 for i, s in enumerate(_SUITES)}
    gate = gate_decision_v2(gate_cand, gate_base).to_dict()

    rows: List[Dict[str, Any]] = []
    for case in _north_star_cases(limit):
        niche = classify_manifest_niche(extract_manifest_features(
            InputAdapter.parse_container(case["container"]),
            InputAdapter.parse_cargo_list(case["manifest"])))
        for group, genome in (("A", archive.get_genome_for_niche(niche)),
                              ("B", global_genome), ("C", seeds[niche])):
            row = _solve(genome, case, max_steps)
            row.update({"group": group, "case_id": case["case_id"],
                        "niche": niche,
                        "profile": (case.get("meta") or {}).get("profile") or "unknown"})
            rows.append(row)
    summary = {"overall": {}, "profiles": {}}
    for scope, key in (("overall", None), ("profiles", "profile")):
        keys = [None] if key is None else sorted({r[key] for r in rows})
        block = {}
        for k in keys:
            subset = rows if k is None else [r for r in rows if r[key] == k]
            entry = {"cases": len({r["case_id"] for r in subset})}
            for a, b in (("A", "B"), ("A", "C"), ("B", "C")):
                entry[f"{a}_vs_{b}"] = {m: _pair_ci(subset, a, b, m)
                                        for m in ("util", "rigid")}
            block["ALL" if k is None else k] = entry
        summary[scope] = block
    decision = _decide(summary.get("overall", {}).get("ALL", {}))
    payload = {"generated_at": _now(), "limit": limit, "decision": decision,
               "b": {"generations": b_generations, "population": b_population,
                     "cases_per_niche": b_cases_per_niche, "train_fitness": round(train_fit, 4),
                     "gate": gate},
               "summary": summary, "rows": rows}
    out_dir = data_dir / "reports" / "niche_ablation"
    out_dir.mkdir(parents=True, exist_ok=True)
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = out_dir / f"{date}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    overall = summary["overall"].get("ALL", {})
    lines = [f"# 场景消融 {date}", "", f"- 题量：{limit}；B 组代数 {b_generations}",
             f"- 决策：**{decision['decision']}**（A−B Δutil {decision['A_vs_B_delta']} CI {decision['A_vs_B_ci']}）",
             f"- B 并集门禁：{gate.get('promoted')} / {gate.get('reason')}", ""]
    for pair in ("A_vs_B", "A_vs_C", "B_vs_C"):
        item = overall.get(pair, {}).get("util", {})
        lines.append(f"- {pair} Δutil={item.get('delta', 0):+.3f} CI{item.get('ci')}")
    (out_dir / f"{date}.md").write_text("\n".join(lines), encoding="utf-8")
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="W5.1 场景消融")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--b-generations", type=int, default=10)
    parser.add_argument("--b-population", type=int, default=6)
    parser.add_argument("--b-cases-per-niche", type=int, default=8)
    parser.add_argument("--max-steps", type=int, default=6000)
    args = parser.parse_args(argv)
    payload = run(Path(args.data_dir), limit=args.limit, b_generations=args.b_generations,
                  b_population=args.b_population, b_cases_per_niche=args.b_cases_per_niche,
                  max_steps=args.max_steps)
    print(json.dumps({"summary": payload["summary"]["overall"].get("ALL"),
                      "b_gate": payload["b"]["gate"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
