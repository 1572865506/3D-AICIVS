"""
RSI 北极星评测（W2.1）：在盲测种子区间上对「当前冠军 / Gen-0 种子 / 老单体」做三方配对评测。

用途：
- 固定集：种子 98000~98179（180 题，按 8 类发货方画像自然分布），跨日对比；
- 轮换集：按日期从 98180~99999 确定性抽 60 题，用于发现固定集过拟合；
- 两档预算：训练口径（确定性步数）与生产口径（标定步数或挂钟）；
- 输出逐题指标（util / gap / rigid / 硬违规 / 零放置）、配对 Δ、bootstrap 95% CI、符号检验 p 值；
- 结果写 data/rsi/reports/north_star/<date>.json + .md。

输入/输出：
- 输入：--data-dir / --date / --limit / --fixed-only / --train-steps / --prod-steps / --prod-budget
- 输出：JSON/MD 报告 + 终端摘要

被谁调用：
- 运维 cron（每晚）、daemon 的 RSI_NORTH_STAR_EVERY_CYCLES 钩子、负责人验收
"""
import argparse
from datetime import datetime, timezone
import json
import random
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.api.adapter import InputAdapter  # noqa: E402
from backend.solver_v2.engine.adapter import solve_with_engine  # noqa: E402
from backend.solver_v2.engine.bounds import compute_bounds  # noqa: E402
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints  # noqa: E402
from backend.solver_v2.engine.construct import solve_v2_construct  # noqa: E402
from backend.solver_v2.engine.router import extract_manifest_features  # noqa: E402
from backend.solver_v2.engine.step_budget import ExecutionBudget  # noqa: E402
from backend.solver_v2.rsi.archive import MAPElitesArchive  # noqa: E402
from backend.solver_v2.rsi.facade import solve_rsi_plan  # noqa: E402
from backend.solver_v2.rsi.genome import classify_manifest_niche, build_seed_genomes  # noqa: E402
from backend.solver_v2.rsi.order_factory import generate_batch, generate_order  # noqa: E402
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR  # noqa: E402
from backend.solver_v2.rsi.stats import bootstrap_ci, paired_deltas, sign_test_p  # noqa: E402

FIXED_SEED_START, FIXED_SEED_END = 98000, 98179
ROTATE_SEED_START, ROTATE_SEED_END = 98180, 99999
GROUPS = ("champion", "seed", "legacy")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_cases(date: str, *, fixed_only: bool = False, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """固定集 180 题 + 按日期确定性轮换 60 题（盲测区间 98000~99999）。"""
    cases = generate_batch(FIXED_SEED_END - FIXED_SEED_START + 1,
                           seed_base=FIXED_SEED_START,
                           span=(FIXED_SEED_START, ROTATE_SEED_END))
    if not fixed_only:
        rng = random.Random(int(str(date).replace("-", "")))
        seeds = rng.sample(range(ROTATE_SEED_START, ROTATE_SEED_END + 1), 60)
        cases = cases + [generate_order(int(s)) for s in seeds]
    return cases[: int(limit)] if limit else cases


def _load_real_holdout(data_dir: Path) -> List[Dict[str, Any]]:
    """W7：读取脱敏真实订单（独立目录，永不参与训练/门禁）。"""
    base = Path(data_dir) / "real_holdout"
    for name in ("cases.jsonl", "cases.json"):
        path = base / name
        if not path.exists():
            continue
        try:
            if name.endswith(".jsonl"):
                return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                        if line.strip()]
            payload = json.loads(path.read_text(encoding="utf-8"))
            return list(payload.get("cases") or [])
        except (OSError, ValueError):
            return []
    return []


def _rigid_pct(placements: Sequence[Any], skus: Sequence[Any]) -> float:
    required = sum(int(s.quantity.required) for s in skus if not s.quantity.is_elastic)
    if required <= 0:
        return 100.0
    placed: Dict[str, int] = {}
    for p in placements:
        placed[p.sku_id] = placed.get(p.sku_id, 0) + 1
    got = sum(min(placed.get(s.sku_id, 0), int(s.quantity.required))
              for s in skus if not s.quantity.is_elastic)
    return got / required * 100.0


def _case_metrics(case: Dict[str, Any], placements: Sequence[Any], ub: float) -> Dict[str, Any]:
    """单题指标：util / gap / rigid / 硬违规 / 零放置。"""
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    report = validate_plan_hard_constraints(container, list(placements), skus)
    c_vol = max(float(container.volume), 1e-9)
    util = sum(p.volume for p in placements) / c_vol * 100.0
    return {
        "util": round(util, 6),
        "gap": round(max(0.0, float(ub) - util), 6),
        "rigid": round(_rigid_pct(placements, skus), 6),
        "valid": bool(report.is_valid),
        "hard": int(report.total_hard_violations),
        "zero": len(placements) == 0,
    }


def _solve_group(group: str, case: Dict[str, Any], ub: float, *, archive: MAPElitesArchive,
                 budget_s: float, max_steps: Optional[int], deterministic: bool) -> Dict[str, Any]:
    container = InputAdapter.parse_container(case["container"])
    skus = InputAdapter.parse_cargo_list(case["manifest"])
    features = extract_manifest_features(container, skus)
    niche = classify_manifest_niche(features)
    exec_budget = ExecutionBudget(max_steps=max_steps, wall_timeout_s=float(budget_s),
                                  deterministic=deterministic)
    if group == "champion":
        plan = solve_rsi_plan(container, skus, budget_s=budget_s, seed=42, archive=archive,
                              options={"record_hard_cases": False, "exec_budget": exec_budget})
        placements = plan.raw_placements
    elif group == "seed":
        route = build_seed_genomes()[niche].to_route_plan(budget_s=budget_s, features=features)
        placements = solve_v2_construct(container, skus, budget_s=budget_s, seed=42,
                                        options={"route_plan": route, "exec_budget": exec_budget,
                                                 "record_hard_cases": False})
    elif group == "legacy":
        plan = solve_with_engine(container, skus, engine="legacy", budget_s=budget_s, seed=42,
                                 options={"exec_budget": exec_budget})
        placements = plan.raw_placements
    else:
        raise ValueError(f"未知对照组: {group!r}")
    out = _case_metrics(case, placements, ub)
    out.update({"case_id": str(case.get("case_id")), "profile": (case.get("meta") or {}).get("profile") or "unknown", "niche": niche})
    return out


def _scope_deltas(rows: List[Dict[str, Any]], metric: str, group: str, base: str) -> List[float]:
    """按 case_id 配对（单侧失败/缺题不会错位）。"""
    by_group = {r["case_id"]: r[metric] for r in rows if r["group"] == group}
    by_base = {r["case_id"]: r[metric] for r in rows if r["group"] == base}
    ids = sorted(set(by_group) & set(by_base))
    return paired_deltas([by_group[i] for i in ids], [by_base[i] for i in ids])


def _summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """按整体/画像/场景汇总 champion-vs-seed / champion-vs-legacy。"""
    out: Dict[str, Any] = {"overall": {}, "profiles": {}, "niches": {}}
    for scope, key in (("overall", None), ("profiles", "profile"), ("niches", "niche")):
        keys = [None] if key is None else sorted({r[key] for r in rows})
        bucket: Dict[str, Any] = {}
        for k in keys:
            subset = rows if k is None else [r for r in rows if r[key] == k]
            champion_ids = {r["case_id"] for r in subset if r["group"] == "champion"}
            seed_ids = {r["case_id"] for r in subset if r["group"] == "seed"}
            entry: Dict[str, Any] = {"cases": len(champion_ids & seed_ids)}
            for base in ("seed", "legacy"):
                name = f"vs_{base}"
                entry[name] = {}
                for metric in ("util", "gap", "rigid"):
                    deltas = _scope_deltas(subset, metric, "champion", base)
                    mean, lo, hi = bootstrap_ci(deltas)
                    wins = sum(1 for d in deltas if d > 0.05)
                    losses = sum(1 for d in deltas if d < -0.05)
                    tie = len(deltas) - wins - losses
                    entry[name][metric] = {
                        "delta": mean, "ci": [lo, hi],
                        "wins": wins, "ties": tie, "losses": losses,
                        "p": round(sign_test_p(deltas), 6),
                    }
            entry["champion_invalid"] = sum(1 for r in subset if r["group"] == "champion" and not r["valid"])
            entry["champion_hard"] = sum(int(r["hard"]) for r in subset if r["group"] == "champion")
            entry["champion_zero"] = sum(1 for r in subset if r["group"] == "champion" and r["zero"])
            bucket[("ALL" if k is None else k)] = entry
        out[scope] = bucket
    return out


def _write_report(data_dir: Path, date: str, payload: Dict[str, Any], summary: Dict[str, Any]) -> Path:
    out_dir = Path(data_dir) / "reports" / "north_star"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{date}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    red = payload.get("red_flags") or []
    lines = [f"# RSI 北极星报告 {date}", "",
             f"- 生成时间：{payload['generated_at']}",
             f"- 题量：{payload['cases']}（固定 {payload['fixed']} + 轮换 {payload['rotating']}）",
             f"- 训练口径 max_steps：{payload['budgets']['train_steps']}",
             f"- 生产口径 max_steps：{payload['budgets']['prod_steps']} / 挂钟 {payload['budgets']['prod_budget_s']}s", ""]
    if red:
        lines.append(f"> ⚠️ 训练/生产两档方向不一致：{', '.join('vs ' + r for r in red)}（需人工复核）")
        lines.append("")
    for budget in ("train", "prod"):
        block = summary[budget]["overall"]["ALL"]
        lines.append(f"## {budget} 口径（champion vs seed / legacy）")
        for base in ("seed", "legacy"):
            item = block[f"vs_{base}"]
            u = item["util"]
            lines.append(f"- vs {base}: Δutil={u['delta']:+.3f}pp CI[{u['ci'][0]:+.3f},{u['ci'][1]:+.3f}] "
                         f"W/T/L={u['wins']}/{u['ties']}/{u['losses']} p={u['p']:.4f}；"
                         f"Δgap={item['gap']['delta']:+.3f}pp；Δrigid={item['rigid']['delta']:+.3f}pp")
        lines.append("")
    real = payload.get("real_holdout") or {}
    if real.get("cases"):
        block = real["summary"]["overall"]["ALL"]
        lines.append(f"## 真实订单 real_holdout（{real['cases']} 题，只读）")
        for base in ("seed", "legacy"):
            item = block[f"vs_{base}"]["util"]
            lines.append(f"- vs {base}: Δutil={item['delta']:+.3f}pp "
                         f"CI[{item['ci'][0]:+.3f},{item['ci'][1]:+.3f}] p={item['p']:.4f}")
        lines.append("")
    md_path = out_dir / f"{date}.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="RSI 北极星评测（W2.1）")
    parser.add_argument("--data-dir", default=str(DEFAULT_RSI_DATA_DIR))
    parser.add_argument("--date", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--fixed-only", action="store_true")
    parser.add_argument("--train-steps", type=int, default=0,
                        help="训练口径 max_steps（缺省 RSI_EVAL_STEP_FLOOR 或标定值）")
    parser.add_argument("--prod-steps", type=int, default=0)
    parser.add_argument("--prod-budget", type=float, default=10.0)
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    archive = MAPElitesArchive(data_dir=data_dir)
    cases = _build_cases(args.date, fixed_only=args.fixed_only, limit=args.limit or None)
    import os as _os

    def _calib_steps() -> int:
        try:
            payload = json.loads((data_dir / "budget_calibration.json").read_text(encoding="utf-8"))
            return int(payload.get("prod_equiv_steps") or 0)
        except (OSError, ValueError, TypeError):
            return 0

    train_steps = args.train_steps or int(_os.environ.get("RSI_EVAL_STEP_FLOOR") or _calib_steps() or 24000)
    prod_steps = (args.prod_steps or int(_os.environ.get("RSI_PROD_EQUIV_STEPS") or 0)
                  or _calib_steps() or None)

    rows: Dict[str, List[Dict[str, Any]]] = {"train": [], "prod": []}
    for idx, case in enumerate(cases, 1):
        try:
            container = InputAdapter.parse_container(case["container"])
            skus = InputAdapter.parse_cargo_list(case["manifest"])
            ub = float(compute_bounds(container, skus).ub_util_pct)
        except Exception:
            continue
        for budget_name, deterministic, max_steps in (
            ("train", True, train_steps),
            ("prod", False, prod_steps),
        ):
            for group in GROUPS:
                try:
                    row = _solve_group(group, case, ub, archive=archive,
                                       budget_s=args.prod_budget, max_steps=max_steps,
                                       deterministic=deterministic)
                except Exception as exc:  # noqa: BLE001 - 单题失败记为无效，不中断整轮
                    row = {"case_id": str(case.get("case_id")),
                           "profile": (case.get("meta") or {}).get("profile") or "unknown",
                           "niche": "unknown", "util": 0.0, "gap": float(ub), "rigid": 0.0,
                           "valid": False, "hard": 1, "zero": True,
                           "error": f"{type(exc).__name__}: {exc}"}
                row["group"] = group
                row["budget"] = budget_name
                rows[budget_name].append(row)
        if idx % 20 == 0:
            print(f"[north_star] {idx}/{len(cases)} ...", flush=True)

    summary = {"train": _summarize(rows["train"]), "prod": _summarize(rows["prod"])}
    real_cases = _load_real_holdout(data_dir)
    real_payload: Dict[str, Any] = {}
    if real_cases:
        real_rows: List[Dict[str, Any]] = []
        for case in real_cases:
            try:
                container = InputAdapter.parse_container(case["container"])
                skus = InputAdapter.parse_cargo_list(case["manifest"])
                ub = float(compute_bounds(container, skus).ub_util_pct)
            except Exception:
                continue
            for group in GROUPS:
                try:
                    row = _solve_group(group, case, ub, archive=archive,
                                       budget_s=args.prod_budget, max_steps=prod_steps,
                                       deterministic=False)
                except Exception as exc:  # noqa: BLE001
                    row = {"case_id": str(case.get("case_id")),
                           "profile": "unknown", "niche": "unknown", "util": 0.0,
                           "gap": ub, "rigid": 0.0, "valid": False, "hard": 1, "zero": True}
                row["group"] = group
                row["budget"] = "real"
                real_rows.append(row)
        real_payload = {"cases": len(real_cases), "summary": _summarize(real_rows)}
    red_flags = []
    for base in ("seed", "legacy"):
        t_delta = summary["train"]["overall"]["ALL"][f"vs_{base}"]["util"]["delta"]
        p_delta = summary["prod"]["overall"]["ALL"][f"vs_{base}"]["util"]["delta"]
        if abs(t_delta) > 0.1 and abs(p_delta) > 0.1 and t_delta * p_delta < 0:
            red_flags.append(base)
    payload = {
        "date": args.date, "generated_at": _utc_now(), "cases": len(cases),
        "fixed": FIXED_SEED_END - FIXED_SEED_START + 1,
        "rotating": 0 if args.fixed_only else 60,
        "budgets": {"train_steps": train_steps, "prod_steps": prod_steps,
                    "prod_budget_s": args.prod_budget},
        "red_flags": red_flags,
        "real_holdout": real_payload,
        "rows": rows, "summary": summary,
    }
    path = _write_report(data_dir, args.date, payload, summary)
    overall = summary["train"]["overall"]["ALL"]
    print(json.dumps({"report": str(path), "cases": len(cases),
                      "champion_vs_seed_util": overall["vs_seed"]["util"],
                      "champion_vs_legacy_util": overall["vs_legacy"]["util"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
