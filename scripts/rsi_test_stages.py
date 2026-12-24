#!/usr/bin/env python3
"""
练功房测试驱动器的阶段实现（health / determinism / accel / cmaes / gp / daemon / throughput）。

用途：
- 把每个测试阶段的实现从 `rsi_test_driver.py` 拆出，保持单文件 ≤350 行（AGENTS.md 铁律）；
- 每个阶段接收 `StageResult` + 配置字典，自己填 metrics/log 并置 PASS/FAIL/SKIP，
  抛异常即视为 FAIL（由 driver 捕获，不会中断整轮测试）。

输入/输出：
- 输入：StageResult、cfg（profile 合并后的参数）
- 输出：原地修改 StageResult

被谁调用：
- scripts/rsi_test_driver.py（主流程 import STAGES / PROFILES / StageResult）
"""
from dataclasses import dataclass, field
import json
import os
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parents[1] if False else None  # 由下方 __file__ 计算
from pathlib import Path as _Path
PROFILES: Dict[str, Dict[str, Any]] = {
    "smoke": {
        "cmaes_gens": 2, "cmaes_pop": 6, "gp_gens": 2, "gp_pop": 4,
        "daemon_cycles": 1, "max_steps": 4000, "throughput": True, "throughput_tasks": 8,
        "determinism_full": False,
    },
    "standard": {
        "cmaes_gens": 3, "cmaes_pop": 8, "gp_gens": 3, "gp_pop": 6,
        "daemon_cycles": 2, "max_steps": 6000, "throughput": True, "throughput_tasks": 16,
        "determinism_full": True,
    },
    "full": {
        "cmaes_gens": 8, "cmaes_pop": 10, "gp_gens": 8, "gp_pop": 10,
        "daemon_cycles": 3, "max_steps": 12000, "throughput": True, "throughput_tasks": 40,
        "determinism_full": True,
    },
}



PROJECT_ROOT = _Path(__file__).resolve().parents[1]
DATA_DIR = _Path(os.environ.get("RSI_DATA_DIR") or (PROJECT_ROOT / "data" / "rsi"))


@dataclass
class StageResult:
    """单个测试阶段的结果（用于控制台进度与报告渲染）。"""

    name: str
    status: str = "PENDING"        # PASS / FAIL / SKIP
    started_at: float = 0.0
    seconds: float = 0.0
    metrics: Dict[str, Any] = field(default_factory=dict)
    notes: str = ""
    log: List[str] = field(default_factory=list)


def stage_health(res: StageResult, cfg: Dict[str, Any]) -> None:
    from backend.solver_v2.rsi.constitution import verify_constitution_integrity
    from backend.solver_v2.engine._accel import accel_info
    from backend.solver_v2.rsi.archive import MAPElitesArchive

    integrity = verify_constitution_integrity()
    accel = accel_info()
    state = MAPElitesArchive().get_active_state()
    res.metrics = {
        "constitution": "OK" if integrity["intact"] else "BROKEN",
        "accel": accel["backend"],
        "generation": state.get("generation_num", 0),
        "active_snapshot": state.get("active_snapshot_id"),
    }
    res.log.append(f"宪法指纹: {json.dumps(integrity['fingerprints'], ensure_ascii=False)[:200]}")
    res.log.append(f"加速后端: {accel}")
    if not integrity["intact"]:
        raise RuntimeError("宪法指纹校验失败")
    res.status = "PASS"


def stage_determinism(res: StageResult, cfg: Dict[str, Any]) -> None:
    from backend.solver_v2.rsi.genome import build_seed_genomes
    from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
    from backend.solver_v2.rsi.registry import OperatorRegistry

    case = {
        "case_id": "determinism_tiny", "family": "tiny", "seed": 1,
        "container": {"code": "20GP", "inner": {"x": 5.9, "y": 2.35, "z": 2.39}, "maxPayloadKg": 28000},
        "manifest": [
            {"sku": "A", "name": "A", "dimensions": {"length": 0.6, "width": 0.4, "height": 0.4},
             "weightKg": 12.0, "quantity": 40, "isElastic": False, "requirement": ""},
            {"sku": "B", "name": "B", "dimensions": {"length": 0.5, "width": 0.35, "height": 0.3},
             "weightKg": 6.0, "quantity": 30, "isElastic": True, "requirement": ""},
        ],
    }
    cases = [dict(case, case_id=f"determinism_{i}") for i in range(4)]
    genome = build_seed_genomes()["general_standard"]
    registry = OperatorRegistry()
    fits = {}
    for workers in (1, 4):
        with ParallelEvaluator(registry=registry, workers=workers, max_steps=3000) as ev:
            recs, fit = ev.evaluate_suite(genome, cases)
        fits[workers] = fit.to_dict()
        res.log.append(f"workers={workers}: util={fit.avg_utilization_pct} valid={fit.is_valid}")
    res.metrics = {"workers": "1 vs 4", "identical": fits[1] == fits[4],
                   "util_pct": fits[4]["avg_utilization_pct"]}
    if fits[1] != fits[4]:
        raise RuntimeError("不同并发度下 FitnessScore 不一致")
    res.status = "PASS"



def stage_determinism_full(res: StageResult, cfg: Dict[str, Any]) -> None:
    """P0 验收：dev_select / dev_confirm / val_v3 / frozen_v3 四套件在 1 进程与多进程下逐字段一致。"""
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.gates import gate_cases_v3
    from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
    from backend.solver_v2.rsi.registry import OperatorRegistry

    if not cfg.get("determinism_full"):
        res.status = "SKIP"
        res.notes = "smoke profile 跳过四套件全量比对（用 standard/full 跑）"
        return
    genome = MAPElitesArchive().get_genome_for_niche(cfg["niche"])
    registry = OperatorRegistry()
    workers_hi = min(10, os.cpu_count() or 1)
    suites = (("dev_select", 4), ("dev_confirm", 4), ("val_v3", 3), ("frozen_v3", 3))
    v3_cases = gate_cases_v3(cfg["niche"])
    results: Dict[int, Dict[str, Any]] = {}
    for workers in (1, workers_hi):
        with ParallelEvaluator(registry=registry, workers=workers, max_steps=cfg["max_steps"]) as ev:
            per: Dict[str, Any] = {}
            for name, limit in suites:
                cases = v3_cases[name][:limit]
                recs, fit = ev.evaluate_suite(genome, cases)
                per[name] = fit.to_dict()
                res.log.append(f"workers={workers} {name}: util={fit.avg_utilization_pct} "
                               f"gap={fit.avg_gap_to_ub_pct} valid={fit.is_valid}")
            results[workers] = per
    identical = results[1] == results[workers_hi]
    res.metrics = {"workers": f"1 vs {workers_hi}", "suites": len(suites),
                   "identical": identical, "cases": sum(l for _, l in suites),
                   "util_pct": results[workers_hi]["dev_select"]["avg_utilization_pct"]}
    if not identical:
        raise RuntimeError("四套件 FitnessScore 在不同并发度下不一致")
    res.status = "PASS"


def stage_accel(res: StageResult, cfg: Dict[str, Any]) -> None:
    import subprocess

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_accel_parity.py"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=600,
    )
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()[-4:]
    res.log.extend(tail)
    skipped = "skipped" in (proc.stdout or "")
    res.metrics = {"pytest": tail[-1] if tail else "no-output"}
    res.status = "SKIP" if skipped else ("PASS" if proc.returncode == 0 else "FAIL")
    if res.status == "FAIL":
        raise RuntimeError("加速核一致性测试失败")


def _progress_printer(res: StageResult, prefix: str) -> Callable[[float, str], None]:
    def _cb(pct: float, msg: str) -> None:
        line = f"    {prefix} {pct:5.1f}% {msg}"
        res.log.append(line)
        print(line, flush=True)

    return _cb


def stage_cmaes(res: StageResult, cfg: Dict[str, Any]) -> None:
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.ledger import RSILedger
    from backend.solver_v2.rsi.registry import OperatorRegistry
    from backend.solver_v2.rsi.tuner import HyperParamTuner

    ledger = RSILedger(DATA_DIR / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=DATA_DIR)
    archive = MAPElitesArchive(data_dir=DATA_DIR, ledger=ledger)
    tuner = HyperParamTuner(archive, registry, ledger)
    out = tuner.tune_niche_cmaes(
        cfg["niche"], generations=cfg["cmaes_gens"], population=cfg["cmaes_pop"],
        seed=42, max_steps=cfg["max_steps"], progress_cb=_progress_printer(res, "cmaes"),
    )
    res.metrics = {
        "niche": cfg["niche"], "gens": out["generations"], "promotions": len(out["promotions"]),
        "dev_util_pct": out["best_dev_util_pct"], "gap_pct": out["best_gap_to_ub_pct"],
        "sigma": (out["history"][-1]["sigma"] if out.get("history") else None),
    }
    for h in out.get("history", []):
        res.log.append(f"gen{h['generation']}: dev={h['best_dev_util_pct']}% sigma={h['sigma']} promoted={h['promoted']}")
    if out["promotions"]:
        res.log.append(f"晋升快照: {out['promotions']}")
    res.status = "PASS"


def stage_gp(res: StageResult, cfg: Dict[str, Any]) -> None:
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.gp_evolver import GPEvolver
    from backend.solver_v2.rsi.ledger import RSILedger
    from backend.solver_v2.rsi.registry import OperatorRegistry

    ledger = RSILedger(DATA_DIR / "rsi_ledger.db")
    registry = OperatorRegistry(data_dir=DATA_DIR)
    archive = MAPElitesArchive(data_dir=DATA_DIR, ledger=ledger)
    gp = GPEvolver(archive, registry, ledger, data_dir=DATA_DIR)
    out = gp.evolve(
        cfg["niche"], kind="scorer", generations=cfg["gp_gens"], population=cfg["gp_pop"],
        max_steps=cfg["max_steps"], seed=97,
        progress_cb=_progress_printer(res, "gp"),
    )
    prom = out.get("promotion") or {}
    res.metrics = {
        "niche": cfg["niche"], "gens": out["generations"],
        "degenerate": out.get("degenerate_population"),
        "best": out.get("best_score"), "baseline": out.get("baseline_score"),
        "promoted": bool(prom.get("promoted")),
        "reject": prom.get("reject_reason") or "-",
    }
    for h in out.get("history", []):
        res.log.append(f"gen{h['generation']}: best={h['best_score']} median={h['median_score']} invalid={h['invalid_ratio']}")
    res.log.append(f"产物: {out.get('artifact_path')}")
    if out.get("degenerate_population"):
        res.notes = "种群全部与基线打平（退化），说明 DSL 信号未生效"
    res.status = "PASS"


def stage_daemon(res: StageResult, cfg: Dict[str, Any]) -> None:
    from backend.solver_v2.rsi.daemon import RSIDaemon
    from backend.solver_v2.rsi.offline_config import OfflineConfig

    config = OfflineConfig(max_steps=cfg["max_steps"], data_dir=DATA_DIR)
    daemon = RSIDaemon(config)
    run = daemon.run(cycles=int(cfg["daemon_cycles"]), sleep_s=1.0, max_steps=cfg["max_steps"])
    state = json.loads((DATA_DIR / "daemon" / "state.json").read_text(encoding="utf-8"))
    cycles = state.get("cycles") or []
    res.metrics = {
        "cycles": run["cycles_run"], "status": run["status"],
        "last_niche": state.get("last_niche"),
        "cmaes_promos": sum(int(c.get("cmaes_promotions", 0)) for c in cycles[-int(cfg["daemon_cycles"]):]),
    }
    for c in cycles[-int(cfg["daemon_cycles"]):]:
        res.log.append(f"cycle{c['cycle']}: niche={c['niche']} elapsed={c['elapsed_s']}s "
                       f"cmaes_promo={c['cmaes_promotions']} gp_promo={c['gp_promoted']}")
    if run["cycles_run"] < int(cfg["daemon_cycles"]):
        raise RuntimeError("daemon 未完成预期周期数")
    res.status = "PASS"


def stage_throughput(res: StageResult, cfg: Dict[str, Any]) -> None:
    from backend.solver_v2.rsi.curriculum import load_cases_for_niche
    from backend.solver_v2.rsi.genome import build_seed_genomes
    from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator
    from backend.solver_v2.rsi.registry import OperatorRegistry

    cases = load_cases_for_niche("dev", "general_standard", limit=4)
    if not cases:
        res.status = "SKIP"
        res.notes = "dev 套件无可用用例"
        return
    seeds = build_seed_genomes()
    names = ["general_standard", "door_thin_seal", "dense_thin_panel", "high_hetero_mixed"]
    n_pairs = max(2, int(cfg["throughput_tasks"]) // len(cases))
    pairs = [(seeds[names[i % 4]], cases) for i in range(n_pairs)]
    registry = OperatorRegistry()
    seconds, fits = {}, {}
    for workers in (1, min(10, os.cpu_count() or 1)):
        with ParallelEvaluator(registry=registry, workers=workers, max_steps=cfg["max_steps"]) as ev:
            t0 = time.perf_counter()
            out = ev.evaluate_many(pairs)
            seconds[workers] = round(time.perf_counter() - t0, 2)
            fits[workers] = [f.to_dict() for _, f in out]
        res.log.append(f"workers={workers}: {seconds[workers]}s")
    seq = seconds[1]
    par_key = max(seconds)
    speedup = round(seq / max(seconds[par_key], 0.01), 2)
    res.metrics = {"tasks": len(pairs) * len(cases), "serial_s": seq,
                   "parallel_s": seconds[par_key], "speedup": speedup,
                   "identical": fits[1] == fits[par_key]}
    if fits[1] != fits[par_key]:
        raise RuntimeError("并行与串行结果不一致")
    res.status = "PASS"


STAGES: List[tuple] = [
    ("health 健康检查", stage_health),
    ("determinism 并行确定性", stage_determinism),
    ("determinism-full 三套件一致性", stage_determinism_full),
    ("accel 加速核一致性", stage_accel),
    ("cmaes CMA-ES 进化", stage_cmaes),
    ("gp 策略积木 GP", stage_gp),
    ("daemon 无人值守周期", stage_daemon),
    ("throughput 并行吞吐", stage_throughput),
]





