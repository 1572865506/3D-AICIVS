#!/usr/bin/env python3
"""
P3a 热路径剖析脚本（先剖析，后加速）。

用途：
- 在 `14-SKU-1845` 旗舰题或 dev 套件任意题上跑 cProfile，输出 Top-N 累计耗时函数，
  用于定位 `EMSSet.place/candidates`、`try_commit_block` 邻域扫描、`gen_blocks` 等热点；
- 同时对比「加速后端开/关」的墙钟耗时，给出真实提速倍数（不臆测 3×）；
- `--json` 输出机器可读报告，便于 CI 归档。

被谁调用：
- scripts/rsi_offline_cli.py profile 子命令、运维手工调用
"""
import argparse
import cProfile
import importlib.util
import io
import json
from pathlib import Path
import pstats
import sys
import time
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.engine._accel import accel_info  # noqa: E402
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome, load_cases_for_niche  # noqa: E402
from backend.solver_v2.rsi.genome import build_seed_genomes  # noqa: E402
from backend.solver_v2.rsi.registry import OperatorRegistry  # noqa: E402
from bench.generators.standard_gen import generate_case  # noqa: E402


def _load_flagship_case() -> Dict[str, Any]:
    """加载 14-SKU-1845 旗舰基准题（与 flagship-audit 同一数据源）。"""
    path = PROJECT_ROOT / "tests" / "benchmark_suite.py"
    spec = importlib.util.spec_from_file_location("_aicivs_profile_bs", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载旗舰基准模块: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cspec, clist, cid, _name, _desc = mod.get_benchmark_case_1_14sku()
    return {"case_id": str(cid), "container": cspec, "manifest": clist}


def resolve_case(case_id: Optional[str], niche: Optional[str]) -> Dict[str, Any]:
    """按 case_id / niche / 默认旗舰题的顺序解析待剖析用例。"""
    if case_id:
        for suite in ("dev", "val", "frozen_v2"):
            for case in load_cases_for_niche(suite, niche or "general_standard", limit=6):
                if case.get("case_id") == case_id:
                    return case
        return _load_flagship_case()
    if niche:
        cases = load_cases_for_niche("dev", niche, limit=1)
        if cases:
            return cases[0]
    return _load_flagship_case()


def profile_case(case: Dict[str, Any], *, top: int, max_steps: int, budget_s: float) -> Dict[str, Any]:
    """对单用例执行一次 cProfile 采样评测，返回热点统计。"""
    registry = OperatorRegistry()
    genome = build_seed_genomes()["general_standard"]
    profiler = cProfile.Profile()
    t0 = time.perf_counter()
    profiler.enable()
    record = evaluate_case_with_genome(case, genome, registry, max_steps=max_steps, budget_s=budget_s)
    profiler.disable()
    wall = time.perf_counter() - t0
    stream = io.StringIO()
    stats = pstats.Stats(profiler, stream=stream).sort_stats("cumulative")
    stats.print_stats(int(top))
    hot: List[Dict[str, Any]] = []
    for func, (cc, nc, tt, ct, _callers) in stats.stats.items():
        hot.append({
            "function": f"{func[0].split('/')[-1]}:{func[1]}({func[2]})",
            "calls": int(nc),
            "tottime_s": round(float(tt), 4),
            "cumtime_s": round(float(ct), 4),
        })
    hot.sort(key=lambda item: item["cumtime_s"], reverse=True)
    return {
        "case_id": record["case_id"],
        "niche": record["niche"],
        "utilization_pct": record["utilization_pct"],
        "hard_violations": record["hard_violations"],
        "steps_used": record["steps_used"],
        "wall_s": round(wall, 4),
        "top_functions": hot[: int(top)],
    }


def accel_ab(case: Dict[str, Any], *, max_steps: int, budget_s: float) -> Dict[str, Any]:
    """AICIVS_ACCEL=off vs auto 的同一题 A/B 计时（验证加速核真实收益）。"""
    import os

    from backend.solver_v2.engine import _accel
    from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome
    from backend.solver_v2.rsi.genome import build_seed_genomes
    from backend.solver_v2.rsi.registry import OperatorRegistry

    registry = OperatorRegistry()
    genome = build_seed_genomes()["general_standard"]
    out: Dict[str, Any] = {}
    for mode in ("off", "auto"):
        if mode == "off":
            os.environ["AICIVS_ACCEL"] = "off"
        else:
            os.environ.pop("AICIVS_ACCEL", None)
        _accel.reset_backend()
        t0 = time.perf_counter()
        rec = evaluate_case_with_genome(case, genome, registry, max_steps=max_steps, budget_s=budget_s)
        elapsed = time.perf_counter() - t0
        out[mode] = {
            "backend": _accel.accel_info()["backend"],
            "wall_s": round(elapsed, 3),
            "utilization_pct": rec["utilization_pct"],
            "hard_violations": rec["hard_violations"],
        }
    base = max(out["off"]["wall_s"], 1e-6)
    out["speedup"] = round(base / max(out["auto"]["wall_s"], 1e-6), 3)
    out["identical_result"] = out["off"]["utilization_pct"] == out["auto"]["utilization_pct"]
    os.environ.pop("AICIVS_ACCEL", None)
    _accel.reset_backend()
    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="3D-AICIVS P3a 热路径剖析")
    parser.add_argument("--case", default=None, help="用例 ID（缺省用 14-SKU-1845）")
    parser.add_argument("--niche", default=None)
    parser.add_argument("--top", type=int, default=25)
    parser.add_argument("--max-steps", type=int, default=12000)
    parser.add_argument("--budget", type=float, default=4.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--accel-ab", action="store_true", help="测 AICIVS_ACCEL=off vs auto 的提速倍数")
    args = parser.parse_args(argv)

    case = resolve_case(args.case, args.niche)
    report = {
        "accel": accel_info(),
        "case": profile_case(case, top=args.top, max_steps=args.max_steps, budget_s=args.budget),
    }
    if args.accel_ab:
        report["accel_ab"] = accel_ab(case, max_steps=args.max_steps, budget_s=args.budget)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"加速后端: {report['accel']['backend']} (enabled={report['accel']['enabled']})")
    if report["accel"]["import_error"]:
        print(f"  回退原因: {report['accel']['import_error']}")
    case_rep = report["case"]
    print(f"用例: {case_rep['case_id']} [{case_rep['niche']}] 利用率={case_rep['utilization_pct']:.2f}% "
          f"违规={case_rep['hard_violations']} 步数={case_rep['steps_used']} 墙钟={case_rep['wall_s']:.2f}s")
    if "accel_ab" in report:
        ab = report["accel_ab"]
        print(f"A/B 加速: off={ab['off']['wall_s']}s ({ab['off']['backend']}) -> "
              f"auto={ab['auto']['wall_s']}s ({ab['auto']['backend']}) 提速 {ab['speedup']}x  "
              f"结果一致={ab['identical_result']}")
    print(f"{'cum_s':>9} {'tottime':>9} {'calls':>9}  function")
    for item in case_rep["top_functions"]:
        print(f"{item['cumtime_s']:9.3f} {item['tottime_s']:9.3f} {item['calls']:9d}  {item['function']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
