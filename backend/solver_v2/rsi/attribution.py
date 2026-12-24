"""
三维几何错题瓶颈归因器（Failure Packager）。

用途：
- 分析指定 Niche 最难错题的残余状态，提取“未装货物尺寸 vs 剩余空腔瓶颈 vs 紧上界约束”，
  连同父代 SolverGenome 参数和父代算子源码，打包成紧凑的结构化进化任务包（< 2500 tokens）；
- 同时服务于 Carbon Agent CLI 原生代码进化和后台 LLM API 自动代码进化。

输入/输出：
- 输入：niche, op_type, MAPElitesArchive, OperatorRegistry, RSILedger
- 输出：包含 prompt、错题诊断列表、父代源码与函数签名契约的字典

被谁调用：
- backend/solver_v2/rsi/evolver.py、scripts/rsi_cli.py
"""
from typing import Any, Dict, List

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.engine.ems import EMS, EMSSet
from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.curriculum import evaluate_case_with_genome, load_cases_for_niche
from backend.solver_v2.rsi.genome import NICHE_INFO
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import EXPECTED_ENTRYPOINTS, OperatorRegistry

_SIGNATURES: Dict[str, str] = {
    "scorer": (
        "def evolved_score_state(container, placements, remaining_counts, sku_map, ems_set, weights) -> float:\n"
        "    # 返回当前装柜状态综合评分（越大越优）。可从 backend.solver_v2.engine.objective 导入基础项并增强。\n"
    ),
    "block": (
        "def evolved_gen_blocks(items_remaining, ems, container, placed_items, *, sku_map=None, max_blocks=16,\n"
        "                       used_weight=0.0, rank_mode='wall', enable_composite=True,\n"
        "                       allow_elastic=False, placed_counts=None, diverse=False,\n"
        "                       single_box_only=False, strict_tipping=True):\n"
        "    # 返回按优先级排序的 List[CandidateBlock]，建议调用 gen_blocks 并二次重排或补全候选。\n"
    ),
    "lns": (
        "def evolved_lns_step(best_placements, container, sku_map, init_rem, rng, weights):\n"
        "    # 返回局部重排后的新 List[Placement] 或 None；外层会自动执行硬约束复检与分数对比。\n"
    ),
}


def build_mutation_prompt_bundle(
    niche: str,
    op_type: str,
    archive: MAPElitesArchive,
    registry: OperatorRegistry,
    ledger: RSILedger,
    *,
    max_cases: int = 3,
) -> Dict[str, Any]:
    """生成给 Carbon / LLM 的紧凑错题归因诊断包。"""
    if op_type not in EXPECTED_ENTRYPOINTS:
        raise ValueError(f"不支持的进化算子类型: {op_type!r}")
    genome = archive.get_genome_for_niche(niche)
    cases = load_cases_for_niche("dev", niche, limit=max_cases, ledger=ledger)

    diagnostics: List[Dict[str, Any]] = []
    for c in cases:
        res = evaluate_case_with_genome(c, genome, registry, max_steps=12000, budget_s=2.0)
        cspec = InputAdapter.parse_container(c["container"])
        skus = InputAdapter.parse_cargo_list(c["manifest"])
        ems_set = EMSSet(cspec.Lx, cspec.Ly, max(0.0, cspec.Lz - cspec.top_forklift_clearance_m))
        placed_counts: Dict[str, int] = {}
        for p in res["placements"]:
            ems_set.place(EMS(p.min_x, p.min_y, p.min_z, p.max_x, p.max_y, p.max_z))
            placed_counts[p.sku_id] = placed_counts.get(p.sku_id, 0) + 1
        unplaced_dims = [
            f"{s.sku_id}({'弹性' if s.quantity.is_elastic else '刚性'} 缺{int(s.quantity.required) - placed_counts.get(s.sku_id, 0)}件: {s.box.x:.2f}x{s.box.y:.2f}x{s.box.z:.2f})"
            for s in skus
            if int(s.quantity.required) - placed_counts.get(s.sku_id, 0) > 0
        ][:4]
        top_ems = [
            f"{sp.dx:.2f}x{sp.dy:.2f}x{sp.dz:.2f}@z={sp.z0:.2f}"
            for sp in sorted(ems_set.spaces, key=lambda x: x.volume, reverse=True)[:4]
        ]
        diagnostics.append({
            "case_id": res["case_id"],
            "utilization_pct": res["utilization_pct"],
            "ub_util_pct": res["ub_util_pct"],
            "gap_to_ub_pct": res["gap_to_ub_pct"],
            "binding": res["binding"],
            "rigid_pct": res["rigid_fulfillment_pct"],
            "unplaced_samples": unplaced_dims,
            "largest_residual_ems": top_ems,
        })

    op_id = getattr(genome.operators, f"{op_type}_op_id", None)
    parent_source = registry.read_source(op_type, op_id)[:3200]
    niche_zh = NICHE_INFO.get(niche, {}).get("label_zh", niche)
    entry_name = EXPECTED_ENTRYPOINTS[op_type]

    prompt = (
        f"你是 3D-AICIVS 装柜引擎的算法进化专家。\n"
        f"目标场景: {niche} ({niche_zh})\n"
        f"待进化算子类型: {op_type}，必须定义顶层函数 `{entry_name}`，函数签名:\n"
        f"```python\n{_SIGNATURES[op_type]}```\n"
        f"安全沙盒约束:\n"
        f"- 仅输出纯 Python 代码（<=250行），严禁 os/sys/subprocess/open/eval/exec/__import__/validation。\n"
        f"- 允许导入 math, random, typing, dataclasses, collections, "
        f"backend.solver_v2.domain.models, backend.solver_v2.engine.(ems|blocks|objective|construct|router)。\n"
        f"- 严禁硬编码任何 SKU ID 或案例名，必须 100% 通用。\n\n"
        f"当前瓶颈错题诊断:\n"
        + "\n".join(
            f"- {d['case_id']}: util={d['utilization_pct']}% (紧上界={d['ub_util_pct']}%, gap={d['gap_to_ub_pct']}%, 瓶颈={d['binding']}, 刚性={d['rigid_pct']}%) | "
            f"未装={d['unplaced_samples']} | 最大残余空腔={d['largest_residual_ems']}"
            for d in diagnostics
        )
        + f"\n\n父代参考代码 ({op_id}):\n```python\n{parent_source}\n```\n"
    )
    return {
        "niche": niche,
        "op_type": op_type,
        "entrypoint": entry_name,
        "parent_genome_id": genome.genome_id,
        "parent_op_id": op_id,
        "diagnostics": diagnostics,
        "prompt": prompt,
    }
