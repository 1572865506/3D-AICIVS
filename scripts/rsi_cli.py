#!/usr/bin/env python3
"""
3D-AICIVS 递归自我提升（RSI）命令行指挥工具。

用途：
- status      查看 6 大场景特种兵战力、较历史守门员增益与快照列表
- mine        运行对抗找茬出题器挖掘高难度错题入库
- tune        运行内层 (1+λ) 超参数自调优闭环
- propose     为 Carbon Agent 生成三维错题瓶颈诊断与进化提示包
- submit      将候选算子 Python 文件送入 AST + 子进程沙盒三级盲测闯关并自动晋升
- evolve-api  使用外部 LLM API Key 全自动循环进化算子代码
- distill     运行离线慢搜索轨迹采集并蒸馏轻量 ValuePruner
- rollback    1 秒原子回滚激活战队快照

被谁调用：
- 开发者 / Carbon Agent 终端 CLI 调用
"""
import argparse
import json
from pathlib import Path
import sys
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi import (
    NICHES,
    NICHE_INFO,
    CodeEvolver,
    HyperParamTuner,
    MAPElitesArchive,
    OperatorRegistry,
    RSILedger,
    ValueDistiller,
    mine_adversarial_cases,
    run_flagship_parity_audit,
    verify_constitution_integrity,
)
from backend.solver_v2.rsi.llm_provider import LLMMutatorProvider


def _make_ctx():
    ledger = RSILedger()
    registry = OperatorRegistry()
    archive = MAPElitesArchive(ledger=ledger)
    return archive, registry, ledger


def cmd_status(args) -> int:
    arch, _, ledger = _make_ctx()
    integrity = verify_constitution_integrity()
    state = arch.get_active_state()
    print(f"=== 3D-AICIVS RSI 算法进化舱状态 ===")
    print(f"宪法完整性: {'OK' if integrity['intact'] else 'BROKEN'} | 激活快照: {state.get('active_snapshot_id')} | 代数: Gen-{state.get('generation_num', 0)}")
    print(f"外部 LLM API: {'已就绪' if LLMMutatorProvider().is_configured() else '未配置 (Carbon CLI 模式可用)'}")
    print("\n--- 6 大场景特种兵战队 ---")
    elites = state.get("elites") or {}
    for n in NICHES:
        info = NICHE_INFO[n]
        rec = elites.get(n) or {}
        g = rec.get("genome") or {}
        fit = rec.get("fitness") or {}
        ops = g.get("operators") or {}
        util_s = f"{fit['avg_utilization_pct']:.2f}%" if fit.get("case_count") else "待评测"
        gap_s = f"{fit['avg_gap_to_ub_pct']:.2f}%" if fit.get("case_count") else "-"
        leg = rec.get("legacy_baseline_util")
        delta_s = f"{(fit['avg_utilization_pct'] - leg):+.2f}%" if (leg is not None and fit.get("case_count")) else "-"
        active_op = (
            f"lns={ops.get('lns_op_id')}"
            if ops.get("lns_op_id") and ops.get("lns_op_id") != "seed_lns_v1"
            else (
                f"block={ops.get('block_op_id')}"
                if ops.get("block_op_id") and ops.get("block_op_id") != "seed_blocks_v1"
                else f"scorer={ops.get('scorer_op_id')}"
            )
        )
        if ops.get("value_pruner_id"):
            active_op += f"+pruner={ops.get('value_pruner_id')}"
        if ops.get("policy_id"):
            active_op += f"+policy={ops.get('policy_id')}"
        print(f"  [{n:18s}] {info['label_zh']:10s} | Gen-{g.get('generation', 0)} {g.get('genome_id', '-'):24s} | 利用率={util_s:7s} | 差距={gap_s:6s} | vs老单体={delta_s:7s} | {active_op}")
    snaps = ledger.list_snapshots(limit=6)
    print(f"\n--- 最近快照 ({len(snaps)}) ---")
    for s in snaps:
        print(f"  {s['snapshot_id']:34s} | Gen-{s['generation_num']} | avg_util={s['avg_util_pct']:.2f}% | {s['summary']}")
    return 0


def cmd_mine(args) -> int:
    arch, reg, ledger = _make_ctx()
    res = mine_adversarial_cases(arch, reg, ledger, count=args.count, seed=args.seed)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_tune(args) -> int:
    arch, reg, ledger = _make_ctx()
    tuner = HyperParamTuner(arch, reg, ledger)
    if args.niche == "all":
        res = tuner.tune_all(iterations_per_niche=args.iters, seed=args.seed, max_steps=args.max_steps)
    else:
        res = tuner.tune_niche(args.niche, iterations=args.iters, seed=args.seed, max_steps=args.max_steps)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_propose(args) -> int:
    arch, reg, ledger = _make_ctx()
    evolver = CodeEvolver(arch, reg, ledger)
    bundle = evolver.propose(args.niche, args.op)
    if args.out:
        Path(args.out).write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已导出错题任务包至: {args.out}")
    else:
        print(bundle["prompt"])
    return 0


def cmd_submit(args) -> int:
    arch, reg, ledger = _make_ctx()
    evolver = CodeEvolver(arch, reg, ledger)
    src = Path(args.file).read_text(encoding="utf-8")
    res = evolver.evaluate_and_submit(
        args.niche, args.op, src, notes=args.notes or "", max_steps=args.max_steps,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("promoted") or not args.strict else 1


def cmd_evolve_api(args) -> int:
    arch, reg, ledger = _make_ctx()
    evolver = CodeEvolver(arch, reg, ledger)
    targets = NICHES if args.niche == "all" else (args.niche,)
    out = {}
    for n in targets:
        out[n] = evolver.evolve_with_api(n, args.op, rounds=args.rounds, max_steps=args.max_steps)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_distill(args) -> int:
    arch, reg, ledger = _make_ctx()
    distiller = ValueDistiller(arch, reg, ledger)
    res = distiller.run_distillation_cycle(cases_per_niche=args.cases, dry_run=getattr(args, "dry_run", False))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_rollback(args) -> int:
    arch, _, _ = _make_ctx()
    res = arch.rollback(args.snapshot)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_flagship_audit(args) -> int:
    """运行纯 RSI（legacy_guard=False）vs 冻结老单体 5 大旗舰基准公平对决审计。"""
    arch, _, _ = _make_ctx()
    res = run_flagship_parity_audit(archive=arch, budget_s=args.budget, seed=args.seed)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_bench_legacy(args) -> int:
    """评测当前 6 大特种兵与冻结历史守门员 UnifiedSolver 的基线对照分并写入档案。"""
    from backend.solver_v2.api.adapter import InputAdapter
    from backend.solver_v2.rsi.constitution import compute_suite_fitness
    from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome, load_cases_for_niche
    from backend.solver_v2.solver.unified_solver import UnifiedSolver

    arch, reg, ledger = _make_ctx()
    summary = {}
    for n in NICHES:
        cases = load_cases_for_niche("dev", n, limit=3, ledger=ledger)
        genome = arch.get_genome_for_niche(n)
        rsi_recs = [evaluate_case_with_genome(c, genome, reg, max_steps=10000, budget_s=2.5, seed=42) for c in cases]
        rsi_fit = compute_suite_fitness(rsi_recs)
        leg_utils = []
        for c in cases:
            cspec = InputAdapter.parse_container(c["container"])
            skus = InputAdapter.parse_cargo_list(c["manifest"])
            try:
                sol = UnifiedSolver(cspec).solve(skus, seed=42, time_budget=2.0)
                leg_utils.append(float(sol.volume_utilization_pct))
            except Exception:
                leg_utils.append(0.0)
        leg_avg = sum(leg_utils) / max(1, len(leg_utils))
        arch.update_baseline_metrics(n, rsi_fit, legacy_util=leg_avg)
        summary[n] = {
            "rsi_util_pct": rsi_fit.avg_utilization_pct,
            "legacy_util_pct": round(leg_avg, 4),
            "delta_pct": round(rsi_fit.avg_utilization_pct - leg_avg, 4),
        }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "offline":
        from scripts.rsi_offline_cli import main as offline_main

        return int(offline_main(argv[1:]))
    p = argparse.ArgumentParser(description="3D-AICIVS 递归自我提升（RSI）CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status").set_defaults(func=cmd_status)

    p_mine = sub.add_parser("mine")
    p_mine.add_argument("--count", type=int, default=12)
    p_mine.add_argument("--seed", type=int, default=2026)
    p_mine.set_defaults(func=cmd_mine)

    p_tune = sub.add_parser("tune")
    p_tune.add_argument("--niche", default="all", choices=("all",) + NICHES)
    p_tune.add_argument("--iters", type=int, default=4)
    p_tune.add_argument("--seed", type=int, default=42)
    p_tune.add_argument("--max-steps", type=int, default=12000)
    p_tune.set_defaults(func=cmd_tune)

    p_prop = sub.add_parser("propose")
    p_prop.add_argument("--niche", required=True, choices=NICHES)
    p_prop.add_argument("--op", default="scorer", choices=("scorer", "block", "lns"))
    p_prop.add_argument("--out", default=None)
    p_prop.set_defaults(func=cmd_propose)

    p_sub = sub.add_parser("submit")
    p_sub.add_argument("--niche", required=True, choices=NICHES)
    p_sub.add_argument("--op", default="scorer", choices=("scorer", "block", "lns"))
    p_sub.add_argument("--file", required=True)
    p_sub.add_argument("--notes", default="")
    p_sub.add_argument("--max-steps", type=int, default=12000)
    p_sub.add_argument("--strict", action="store_true")
    p_sub.set_defaults(func=cmd_submit)

    p_api = sub.add_parser("evolve-api")
    p_api.add_argument("--niche", default="door_thin_seal", choices=("all",) + NICHES)
    p_api.add_argument("--op", default="scorer", choices=("scorer", "block", "lns"))
    p_api.add_argument("--rounds", type=int, default=2)
    p_api.add_argument("--max-steps", type=int, default=12000)
    p_api.set_defaults(func=cmd_evolve_api)

    p_dist = sub.add_parser("distill")
    p_dist.add_argument("--cases", type=int, default=1)
    p_dist.add_argument("--dry-run", action="store_true", help="只评测门禁，不写账本、不产生快照")
    p_dist.set_defaults(func=cmd_distill)

    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--snapshot", required=True)
    p_rb.set_defaults(func=cmd_rollback)

    sub.add_parser("bench-legacy").set_defaults(func=cmd_bench_legacy)

    p_fa = sub.add_parser("flagship-audit")
    p_fa.add_argument("--budget", type=float, default=4.0)
    p_fa.add_argument("--seed", type=int, default=42)
    p_fa.set_defaults(func=cmd_flagship_audit)

    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
