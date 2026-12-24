"""
旗舰实测基准对决审计器（Pure RSI vs 冻结历史守门员 UnifiedSolver）。

用途：
- 动态加载 tests/benchmark_suite.py 中的 5 大旗舰基准货单（含 14-SKU-1845），
  对比纯 RSI（legacy_guard=False）与冻结老单体 UnifiedSolver 的体积利用率、
  已放箱数、硬约束合规性及可退役判定（pure_rsi_ready_to_retire_legacy）。

输入/输出：
- 输入：archive（可选 MAPElitesArchive）、budget_s、seed
- 输出：逐题对比结果及汇总指标字典

被谁调用：
- scripts/rsi_cli.py（flagship-audit 子命令）、tests/test_rsi_phase2_flagship_and_mlp.py
"""
import importlib.util
from typing import Any, Dict, List, Optional

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.router import extract_manifest_features
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import PROJECT_ROOT
from backend.solver_v2.rsi.facade import RSISolverFacade
from backend.solver_v2.rsi.genome import classify_manifest_niche
from backend.solver_v2.solver.unified_solver import UnifiedSolver


def _load_benchmark_suite_module() -> Any:
    path = PROJECT_ROOT / "tests" / "benchmark_suite.py"
    spec = importlib.util.spec_from_file_location("_aicivs_flagship_bs", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载旗舰基准模块: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_flagship_parity_audit(
    archive: Optional[MAPElitesArchive] = None,
    *,
    budget_s: float = 4.0,
    seed: int = 42,
) -> Dict[str, Any]:
    """在 5 大旗舰基准上执行纯 RSI（无老单体兜底）与 UnifiedSolver 的公平对决审计。"""
    arch = archive or MAPElitesArchive()
    bs = _load_benchmark_suite_module()
    case_fns = [
        getattr(bs, name)
        for name in sorted(dir(bs))
        if name.startswith("get_benchmark_case_") and callable(getattr(bs, name))
    ]

    cases_out: List[Dict[str, Any]] = []
    for fn in case_fns:
        cspec, clist, cid, cname, _desc = fn()
        container = InputAdapter.parse_container(cspec)
        skus = InputAdapter.parse_cargo_list(clist)
        niche = classify_manifest_niche(extract_manifest_features(container, skus))

        rsi_facade = RSISolverFacade(container, legacy_guard=False, archive=arch)
        rsi_sol = rsi_facade.solve(
            skus,
            time_budget=float(budget_s),
            seed=int(seed),
            options={"record_hard_cases": False},
        )
        rsi_rep = validate_plan_hard_constraints(container, rsi_sol.placements, skus)

        leg_sol = UnifiedSolver(container).solve(
            skus, seed=int(seed), time_budget=max(1.5, float(budget_s)),
        )
        rsi_util = round(float(rsi_sol.volume_utilization_pct), 4)
        leg_util = round(float(leg_sol.volume_utilization_pct), 4)
        cases_out.append({
            "case_id": str(cid),
            "case_name": str(cname),
            "niche": niche,
            "rsi_util_pct": rsi_util,
            "legacy_util_pct": leg_util,
            "delta_pct": round(rsi_util - leg_util, 4),
            "rsi_placed": int(rsi_sol.placed_count),
            "legacy_placed": int(leg_sol.placed_count),
            "rsi_valid": bool(rsi_rep.is_valid),
            "rsi_hard_violations": int(rsi_rep.total_hard_violations),
            "rsi_runtime_ms": round(float(rsi_sol.telemetry.runtime_ms), 2),
        })

    n = max(1, len(cases_out))
    avg_rsi = round(sum(c["rsi_util_pct"] for c in cases_out) / n, 4)
    avg_leg = round(sum(c["legacy_util_pct"] for c in cases_out) / n, 4)
    all_valid = bool(cases_out) and all(c["rsi_valid"] for c in cases_out)
    no_regression = bool(cases_out) and all(
        c["rsi_util_pct"] >= c["legacy_util_pct"] - 0.5 for c in cases_out
    )
    ready_to_retire = bool(all_valid and no_regression and avg_rsi >= avg_leg)

    return {
        "case_count": len(cases_out),
        "cases": cases_out,
        "avg_rsi_util_pct": avg_rsi,
        "avg_legacy_util_pct": avg_leg,
        "avg_delta_pct": round(avg_rsi - avg_leg, 4),
        "all_valid": all_valid,
        "pure_rsi_ready_to_retire_legacy": ready_to_retire,
    }
