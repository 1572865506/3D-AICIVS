#!/usr/bin/env python3
"""
离线练功房命令行（CMA-ES / GP / 7×24 daemon / 性能剖析）。

用途：
- `cmaes`     对单场景或全部场景跑纯 NumPy CMA-ES 参数进化（三道盲测门禁晋升）；
- `gp-evolve` 在策略积木 DSL 上跑遗传编程，冠军自动走沙盒三门禁晋升；
- `daemon`    start / status / stop 7×24 无人值守调度器；
- `profile`   调用 P3a 剖析脚本定位热路径。

被谁调用：
- 开发者 / WSL2 systemd 单元 / `scripts/rsi_cli.py offline ...` 转发入口
"""
import argparse
import json
from pathlib import Path
import sys
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi import (  # noqa: E402
    NICHES,
    MAPElitesArchive,
    OperatorRegistry,
    RSILedger,
)
from backend.solver_v2.rsi.daemon import RSIDaemon, install_signal_handlers, read_daemon_status  # noqa: E402
from backend.solver_v2.rsi.gp_evolver import GPEvolver  # noqa: E402
from backend.solver_v2.rsi.offline_config import OfflineConfig  # noqa: E402
from backend.solver_v2.rsi.tuner import HyperParamTuner  # noqa: E402


def _make_ctx(config: OfflineConfig):
    ledger = RSILedger(config.data_dir / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=config.data_dir)
    archive = MAPElitesArchive(data_dir=config.data_dir, ledger=ledger)
    return archive, registry, ledger


def cmd_cmaes(args) -> int:
    config = OfflineConfig.from_env(max_steps=args.max_steps)
    archive, registry, ledger = _make_ctx(config)
    tuner = HyperParamTuner(archive, registry, ledger)
    targets = list(NICHES) if args.niche == "all" else [args.niche]
    out = {}
    for niche in targets:
        out[niche] = tuner.tune_niche_cmaes(
            niche,
            generations=args.generations,
            population=args.population,
            seed=args.seed,
            max_steps=args.max_steps,
            workers=args.workers,
        )
        print(f"[cmaes] {niche}: 晋升 {len(out[niche]['promotions'])} 次 "
              f"best={out[niche]['best_dev_util_pct']:.2f}%", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_gp_evolve(args) -> int:
    config = OfflineConfig.from_env(max_steps=args.max_steps)
    archive, registry, ledger = _make_ctx(config)
    gp = GPEvolver(archive, registry, ledger, data_dir=config.data_dir, workers=args.workers)
    targets = list(NICHES) if args.niche == "all" else [args.niche]
    kinds = ("scorer", "lns") if args.kind == "both" else (args.kind,)
    out = {}
    for niche in targets:
        for kind in kinds:
            report = gp.evolve(
                niche, kind=kind, generations=args.generations, population=args.population,
                max_steps=args.max_steps, seed=args.seed,
            )
            out[f"{niche}/{kind}"] = report
            print(f"[gp] {niche}/{kind}: best={report['best_score']} "
                  f"promoted={bool((report.get('promotion') or {}).get('promoted'))}", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_daemon_start(args) -> int:
    config = OfflineConfig.from_env(max_steps=args.max_steps, max_rss_gb=args.max_rss_gb)
    daemon = RSIDaemon(config, audit_every_cycles=args.audit_every)
    install_signal_handlers(daemon)
    res = daemon.run(
        cycles=(None if args.cycles <= 0 else args.cycles),
        sleep_s=args.sleep,
        max_steps=args.max_steps,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_daemon_status(args) -> int:
    """打印守护状态；--watch N 时每 N 秒刷新一次紧凑看板（终端版工作台）。"""
    import time

    config = OfflineConfig.from_env()
    watch = int(getattr(args, "watch", 0) or 0)
    if watch > 0:
        from backend.solver_v2.rsi.daemon_live import read_live, read_train_progress

        try:  # 行缓冲，保证 ssh 管道/重定向下也能实时看到刷新
            sys.stdout.reconfigure(line_buffering=True)
        except Exception:
            pass

        try:
            while True:
                res = read_daemon_status(config.data_dir)
                live = read_live(config.data_dir)
                train = read_train_progress(config.data_dir) or {}
                state = res.get("state") or {}
                pct = float(live.get("pct") or 0)
                bar_n = int(max(0, min(30, round(pct / 100 * 30))))
                print("\033[2J\033[H", end="")
                print(f"练功房训练看板   {time.strftime('%H:%M:%S')}   "
                      f"{'运行中' if res['running'] else '已停止'}  pid={res.get('pid', 0)}")
                print(f"周期 {live.get('cycle', 0)}  阶段 {live.get('phase_label') or live.get('phase')}  "
                      f"场景 {live.get('niche') or '-'}")
                print(f"[{'#' * bar_n}{'.' * (30 - bar_n)}] {pct:.1f}%  心跳 {live.get('updated_at')}")
                msg = (live.get("detail") or {}).get("msg")
                if msg:
                    print(f"  {msg}")
                if train.get("epochs"):
                    acc = train.get("policy_acc")
                    print(f"训练 {train.get('epoch', 0)}/{train.get('epochs')} epoch · "
                          f"{train.get('device')} · samples {train.get('samples')} · "
                          f"val_loss {train.get('val_loss')} · acc "
                          f"{'%.1f%%' % (float(acc) * 100) if acc is not None else '-'}")
                cycles = (state.get("cycles") or [])[-3:]
                for c in cycles:
                    print(f"  cycle {c.get('cycle')}: {c.get('niche')} {c.get('elapsed_s')}s "
                          f"cmaes晋升={c.get('cmaes_promotions')} gp={c.get('gp_promoted')}")
                print("\nCtrl+C 退出")
                time.sleep(max(1, watch))
        except KeyboardInterrupt:
            return 0
    res = read_daemon_status(config.data_dir)
    payload = {
        "running": res["running"],
        "pid": res.get("pid", 0),
        "state_path": res["state_path"],
    }
    state = res.get("state") or {}
    if state:
        payload.update({
            "cycle": state.get("cycle", 0),
            "status": state.get("status"),
            "last_niche": state.get("last_niche"),
            "updated_at": state.get("updated_at"),
            "per_niche": state.get("per_niche"),
        })
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if res["running"] or state else 1


def cmd_daemon_stop(args) -> int:
    config = OfflineConfig.from_env()
    flag = Path(config.data_dir) / "daemon" / "stop.flag"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text("stop\n", encoding="utf-8")
    res = read_daemon_status(config.data_dir)
    print(json.dumps({"stop_flag": str(flag), "running": res["running"], "pid": res.get("pid", 0)},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_ab_policy(args) -> int:
    """策略先验 A/B：同预算对比「开/关 policy_id」的 dev 利用率与步数。"""
    from dataclasses import replace

    from backend.solver_v2.rsi.curriculum import load_cases_for_niche
    from backend.solver_v2.rsi.genome import OperatorBindings
    from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator

    config = OfflineConfig.from_env(max_steps=args.max_steps)
    archive, registry, ledger = _make_ctx(config)
    current = archive.get_genome_for_niche(args.niche)
    # A/B 必须显式关掉 policy 作为对照（晋升后的基因组本身已绑定 policy，否则等于"开 vs 开"）
    base = replace(current, operators=OperatorBindings(**{**current.operators.__dict__, "policy_id": None}))
    bound = replace(current, operators=OperatorBindings(**{**current.operators.__dict__, "policy_id": args.model}))
    cases = load_cases_for_niche("dev", args.niche, limit=args.cases, ledger=ledger)
    with ParallelEvaluator(registry=registry, workers=args.workers, max_steps=args.max_steps) as ev:
        rec_off, fit_off = ev.evaluate_suite(base, cases)
        rec_on, fit_on = ev.evaluate_suite(bound, cases)
    steps_off = sum(int(r.get("steps_used", 0)) for r in rec_off)
    steps_on = sum(int(r.get("steps_used", 0)) for r in rec_on)
    util_delta = round(fit_on.avg_utilization_pct - fit_off.avg_utilization_pct, 4)
    steps_delta_pct = round((steps_on - steps_off) / max(1, steps_off) * 100.0, 2)
    report = {
        "niche": args.niche, "model_id": args.model, "cases": len(cases),
        "off": {"util": fit_off.avg_utilization_pct, "steps": steps_off, "valid": fit_off.is_valid},
        "on": {"util": fit_on.avg_utilization_pct, "steps": steps_on, "valid": fit_on.is_valid},
        "util_delta_pct": util_delta, "steps_delta_pct": steps_delta_pct,
        "acceptance_ok": bool(fit_on.is_valid and (util_delta >= -0.01 or steps_delta_pct <= -20.0)),
        "hard_violations": int(fit_on.total_hard_violations),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["acceptance_ok"] else 1


def cmd_profile(args) -> int:
    from scripts.rsi_profile import main as profile_main

    forwarded: List[str] = []
    if args.top:
        forwarded += ["--top", str(args.top)]
    if args.case:
        forwarded += ["--case", args.case]
    if args.niche:
        forwarded += ["--niche", args.niche]
    return int(profile_main(forwarded))


def _add_offline_config_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--niche", default="all", choices=("all",) + NICHES)
    p.add_argument("--max-steps", type=int, default=12000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=int, default=0)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="3D-AICIVS 离线练功房 CLI（CMA-ES / GP / daemon）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cma = sub.add_parser("cmaes", help="CMA-ES 超参数进化")
    _add_offline_config_args(p_cma)
    p_cma.add_argument("--generations", type=int, default=10)
    p_cma.add_argument("--population", type=int, default=10)
    p_cma.set_defaults(func=cmd_cmaes)

    p_gp = sub.add_parser("gp-evolve", help="策略积木 DSL 遗传编程")
    _add_offline_config_args(p_gp)
    p_gp.add_argument("--kind", default="scorer", choices=("scorer", "lns", "both"))
    p_gp.add_argument("--generations", type=int, default=3)
    p_gp.add_argument("--population", type=int, default=6)
    p_gp.set_defaults(func=cmd_gp_evolve)

    p_d = sub.add_parser("daemon", help="7×24 无人值守调度器")
    d_sub = p_d.add_subparsers(dest="action", required=True)
    d_start = d_sub.add_parser("start")
    d_start.add_argument("--cycles", type=int, default=0, help="0 表示无限挂机")
    d_start.add_argument("--sleep", type=float, default=30.0)
    d_start.add_argument("--max-steps", type=int, default=None,
                        help="单周期步数预算（缺省读 RSI_OFFLINE_MAX_STEPS，未设置则 12000）")
    d_start.add_argument("--max-rss-gb", type=float, default=0.0)
    d_start.add_argument("--audit-every", type=int, default=20)
    d_start.set_defaults(func=cmd_daemon_start)
    d_status = d_sub.add_parser("status")
    d_status.add_argument("--watch", type=int, default=0, help="每 N 秒刷新一次终端看板（0=只打印一次 JSON）")
    d_status.set_defaults(func=cmd_daemon_status)
    d_sub.add_parser("stop").set_defaults(func=cmd_daemon_stop)

    p_ab = sub.add_parser("ab-policy", help="策略先验 A/B 验收（P2）")
    p_ab.add_argument("--niche", required=True, choices=NICHES)
    p_ab.add_argument("--model", required=True, help="pv_net_v3/v4 模型 ID（models/<id>.json）")
    p_ab.add_argument("--cases", type=int, default=3)
    p_ab.add_argument("--max-steps", type=int, default=12000)
    p_ab.add_argument("--workers", type=int, default=0)
    p_ab.set_defaults(func=cmd_ab_policy)

    p_prof = sub.add_parser("profile", help="热点剖析（P3a）")
    p_prof.add_argument("--top", type=int, default=25)
    p_prof.add_argument("--case", default=None)
    p_prof.add_argument("--niche", default=None)
    p_prof.set_defaults(func=cmd_profile)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
