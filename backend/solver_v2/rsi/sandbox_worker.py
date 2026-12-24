"""
隔离沙盒评测子进程执行器（Sandbox Worker）。

用途：
- 在独立 Python 子进程中执行候选进化算子的编译与三级套件评测，
  避免候选代码死循环、内存异常或运行时错误影响主进程或服务器稳定；
- 严格遵循“不信任磁盘文件，先 AST 安全校验再编译执行”原则。

输入/输出：
- CLI 参数：--payload <json_path> --out <json_path>
- 输出：JSON 格式的三级套件 FitnessScore 报告

被谁调用：
- backend/solver_v2/rsi/evolver.py（通过 subprocess.run 带硬超时调用）
"""
import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.solver_v2.rsi.constitution import compute_suite_fitness
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome, load_cases_for_niche
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import OperatorRegistry


def run_sandbox_payload(payload: dict) -> dict:
    """在沙盒进程内编译候选算子源码并在指定套件上运行确定性评测。"""
    niche = str(payload["niche"])
    op_type = str(payload["op_type"])
    source_code = str(payload["source_code"])
    genome = SolverGenome.from_dict(payload["genome"])
    suite_names = list(payload.get("suites") or ["dev"])
    max_steps = int(payload.get("max_steps") or 12000)
    data_dir = Path(payload["data_dir"]) if payload.get("data_dir") else None

    registry = OperatorRegistry(data_dir=data_dir)
    custom_fn = registry.compile_source(op_type, source_code)

    hook_key = {
        "block": "block_generator_fn",
        "scorer": "state_scorer_fn",
        "lns": "lns_extra_ops",
    }[op_type]
    extra_opts = {hook_key: (custom_fn,) if op_type == "lns" else custom_fn}

    ledger = RSILedger(data_dir / "rsi_ledger.db") if data_dir is not None else None
    suite_results = {}
    suite_records = {}
    from backend.solver_v2.rsi.gates import GATE_SUITE_LIMITS
    # 调用方可覆盖题数上限：GP 初筛只跑少量 dev，避免单进程串行评测被拖到十分钟级
    _limits = dict(GATE_SUITE_LIMITS)
    _limits.update({str(k): int(v) for k, v in (payload.get("limits") or {}).items()})
    for sname in suite_names:
        limit = int(_limits.get(sname, 3))
        cases = load_cases_for_niche(sname, niche, limit=limit, ledger=ledger if sname == "dev" else None)
        records = [
            evaluate_case_with_genome(
                c, genome, registry,
                max_steps=max_steps, budget_s=2.5, seed=42, extra_options=extra_opts,
            )
            for c in cases
        ]
        suite_results[sname] = compute_suite_fitness(records).to_dict()
        # 逐题记录要跨进程 JSON 回传，必须剥掉 Placement 等非标量对象；
        # 门禁只用到 case_id/utilization_pct/gap_to_ub_pct/rigid_fulfillment_pct 等标量
        suite_records[sname] = [
            {k: v for k, v in r.items() if k != "placements"} for r in records
        ]
    return {"ok": True, "suites": suite_results, "records": suite_records}


def main() -> int:
    parser = argparse.ArgumentParser(description="RSI 子进程安全沙盒评测器")
    parser.add_argument("--payload", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
        res = run_sandbox_payload(payload)
    except Exception as exc:
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    Path(args.out).write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
