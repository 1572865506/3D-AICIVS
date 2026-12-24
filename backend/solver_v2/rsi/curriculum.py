"""
RSI 课程题库、确定性评测器、对抗找茬出题器与实战难单脱敏收集器。

用途：
- 提供确定性步数定额单用例评测 evaluate_case_with_genome（0 违规/防饥饿/防倒挂审计）；
- 从 dev/val/frozen_v2 提取对应 Niche 的考题（样本不足时自动确定性补题）；
- 自动找茬对抗出题器 mine_adversarial_cases 专挑高 gap_to_ub 难单充实错题本；
- 在线难单脱敏入库 capture_online_hard_case。

输入/输出：
- 输入：case_dict 或 CargoSKU 列表、SolverGenome、OperatorRegistry
- 输出：单用例评测指标字典、挖掘出的错题统计

被谁调用：
- backend/solver_v2/rsi/tuner.py、evolver.py、sandbox_worker.py、facade.py、cli
"""
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Sequence
import zlib

from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import CargoClass, CargoSKU, ContainerSpec, PackingRole, ZoneType
from backend.solver_v2.engine.bounds import compute_bounds
from backend.solver_v2.engine.constraints import validate_plan_hard_constraints
from backend.solver_v2.engine.construct import solve_v2_construct
from backend.solver_v2.engine.router import extract_manifest_features
from backend.solver_v2.engine.step_budget import ExecutionBudget
from backend.solver_v2.rsi.constitution import PROJECT_ROOT
from backend.solver_v2.rsi.genome import SolverGenome, classify_manifest_niche
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.pruner_models import load_pruner_hook_from_dir
from backend.solver_v2.rsi.registry import OperatorRegistry
from backend.solver_v2.rsi.case_synth import synthesize_niche_case

# 向后兼容：历史代码/测试可能引用私有名
_synthesize_niche_case = synthesize_niche_case

SUITE_PATHS: Dict[str, Path] = {
    "dev": PROJECT_ROOT / "bench" / "suites" / "dev_suite.json",
    "val": PROJECT_ROOT / "bench" / "suites" / "val_suite.json",
    "frozen_v2": PROJECT_ROOT / "bench" / "suites" / "frozen_v2_suite.json",
    # W3：统计显著性门禁专用套件（盲测种子区间，绝不参与训练）
    "val_v3": PROJECT_ROOT / "bench" / "suites" / "val_v3_suite.json",
    "frozen_v3": PROJECT_ROOT / "bench" / "suites" / "frozen_v3_suite.json",
}


def _budget_calibration_steps() -> Optional[int]:
    """W4：读取生产等效步数标定；缺失/损坏返回 None。"""
    path = PROJECT_ROOT / "data" / "rsi" / "budget_calibration.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        value = int(payload.get("prod_equiv_steps") or 0)
        return value if value > 0 else None
    except (OSError, ValueError, TypeError):
        return None


def eval_step_floor() -> int:
    """评测步数下限：env 优先，其次生产等效步数标定，最后回退 48000。"""
    raw = os.environ.get("RSI_EVAL_STEP_FLOOR")
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return _budget_calibration_steps() or 48000


def niche_of_case(case_dict: Dict[str, Any]) -> str:
    """套件用例的**唯一**场景判定入口（挑题与评测记录必须同源，避免 P8 的两处不一致）。"""
    container_spec = InputAdapter.parse_container(case_dict["container"])
    cargo_skus = InputAdapter.parse_cargo_list(case_dict["manifest"])
    return classify_manifest_niche(extract_manifest_features(container_spec, cargo_skus))


def evaluate_case_with_genome(
    case_dict: Dict[str, Any],
    genome: SolverGenome,
    registry: OperatorRegistry,
    *,
    max_steps: Optional[int] = 16000,
    budget_s: float = 3.0,
    seed: int = 42,
    extra_options: Optional[Dict[str, Any]] = None,
    deterministic: bool = True,
    wall_factor: float = 10.0,
) -> Dict[str, Any]:
    """用给定基因组在单用例上执行确定性步数预算评测与硬约束复检。

    deterministic=True 时挂钟上限放宽 wall_factor 倍，仅作防死锁保险，
    评测结果完全由 max_steps 主导（12 进程抢核下同基因组同分数）。
    """
    container_spec = InputAdapter.parse_container(case_dict["container"])
    cargo_skus = InputAdapter.parse_cargo_list(case_dict["manifest"])
    bounds = compute_bounds(container_spec, cargo_skus)
    features = extract_manifest_features(container_spec, cargo_skus)
    route = genome.to_route_plan(budget_s=budget_s, features=features)
    total_req_units = sum(int(s.quantity.required) for s in cargo_skus)
    # 步数下限：历史写死 48000，导致 --max-steps 调小完全无效、单题固定烧 10~30s。
    # 现改为可配置（默认仍 48000 保持既有语义，练功房通过 RSI_EVAL_STEP_FLOOR 调低）。
    step_floor = eval_step_floor()
    eff_max_steps = None if max_steps is None else max(int(max_steps) * 4, total_req_units * 160, step_floor)
    exec_budget = ExecutionBudget(
        max_steps=eff_max_steps,
        wall_timeout_s=float(budget_s) * 2.5,
        deterministic=bool(deterministic),
        wall_factor=float(wall_factor),
    )

    block_fn = registry.load_callable("block", genome.operators.block_op_id)
    scorer_fn = registry.load_callable("scorer", genome.operators.scorer_op_id)
    lns_extra = registry.load_callable("lns", genome.operators.lns_op_id)
    pruner_fn = load_pruner_hook_from_dir(registry.data_dir, genome.operators.value_pruner_id)

    opts: Dict[str, Any] = {
        "route_plan": route,
        "exec_budget": exec_budget,
        "block_generator_fn": block_fn,
        "state_scorer_fn": scorer_fn,
        "lns_extra_ops": (lns_extra,) if lns_extra is not None else (),
    }
    if pruner_fn is not None:
        opts["value_pruner_fn"] = pruner_fn
    policy_id = getattr(genome.operators, "policy_id", None)
    if policy_id:
        from backend.solver_v2.rsi.nn_infer import load_policy_hook_from_dir

        policy_fn = load_policy_hook_from_dir(
            registry.data_dir, policy_id, beta=1.5, niche=genome.niche)
        if policy_fn is not None:
            opts["block_policy_fn"] = policy_fn
    if extra_options:
        opts.update(extra_options)

    t0 = time.perf_counter()
    placements = solve_v2_construct(
        container_spec, cargo_skus, budget_s=budget_s, seed=seed, options=opts,
    )
    runtime_s = time.perf_counter() - t0
    report = validate_plan_hard_constraints(container_spec, placements, cargo_skus)

    c_vol = max(float(container_spec.volume), 1e-9)
    placed_vol = sum(p.volume for p in placements)
    util_pct = (placed_vol / c_vol) * 100.0
    gap_to_ub_pct = max(0.0, float(bounds.ub_util_pct) - util_pct)

    placed_by_sku: Dict[str, int] = {}
    for p in placements:
        placed_by_sku[p.sku_id] = placed_by_sku.get(p.sku_id, 0) + 1

    rigid_req = sum(int(s.quantity.required) for s in cargo_skus if not s.quantity.is_elastic)
    rigid_placed = sum(
        placed_by_sku.get(s.sku_id, 0) for s in cargo_skus if not s.quantity.is_elastic
    )
    rigid_total_vol = sum(
        float(s.box.volume) * int(s.quantity.required) for s in cargo_skus if not s.quantity.is_elastic
    )
    # 刚性需求可能超过柜内容积（实测 dense 场景达 162%/192%），此时"装不满"是物理必然。
    # 口径修正：按体积把需求缩放到「装得下」的量，再算履约率；原始值保留在 rigid_raw_pct 里。
    rigid_overbooked = rigid_total_vol > c_vol
    if rigid_overbooked and rigid_req > 0:
        rigid_req_eff = max(1, int(round(rigid_req * (c_vol / rigid_total_vol))))
    else:
        rigid_req_eff = rigid_req
    rigid_pct = min(100.0, rigid_placed / rigid_req_eff * 100.0) if rigid_req_eff > 0 else 100.0
    rigid_raw_pct = (rigid_placed / rigid_req * 100.0) if rigid_req > 0 else 100.0
    rigid_easily_fits = (rigid_total_vol <= c_vol * 0.62) and (bounds.binding == "volume")
    if rigid_easily_fits:
        starved_rigid = sum(
            1 for s in cargo_skus
            if not s.quantity.is_elastic and int(s.quantity.required) > 0 and placed_by_sku.get(s.sku_id, 0) == 0
        )
        if rigid_overbooked and rigid_req_eff > 0:
            # 超订题：只要装了有效需求的一半以上就不算"饥饿"，避免把不可满足需求当违规
            starved_rigid = 0 if rigid_pct >= 50.0 else starved_rigid
    else:
        starved_rigid = 1 if (rigid_req > 0 and rigid_placed == 0) else 0
    elastic_placed = sum(
        placed_by_sku.get(s.sku_id, 0) for s in cargo_skus if s.quantity.is_elastic
    )
    priority_inversion = bool(
        (rigid_easily_fits and rigid_pct < 85.0 and util_pct < 88.0 and elastic_placed > 0)
        or (rigid_req > 0 and rigid_placed == 0 and elastic_placed > 0)
    )

    return {
        "case_id": case_dict.get("case_id", "unknown"),
        "niche": niche_of_case(case_dict),
        "container": container_spec.code,
        "sku_count": len(cargo_skus),
        "placed_count": len(placements),
        "utilization_pct": round(util_pct, 4),
        "ub_util_pct": round(float(bounds.ub_util_pct), 4),
        "gap_to_ub_pct": round(gap_to_ub_pct, 4),
        "binding": bounds.binding,
        "rigid_fulfillment_pct": round(rigid_pct, 4),
        "rigid_raw_pct": round(rigid_raw_pct, 4),
        "rigid_req_effective": int(rigid_req_eff),
        "rigid_overbooked": bool(rigid_overbooked),
        "starved_rigid_count": starved_rigid,
        "priority_inversion": priority_inversion,
        "hard_violations": int(report.total_hard_violations),
        "is_valid": bool(report.is_valid),
        "reasons": list(report.reasons),
        "steps_used": int(exec_budget.steps_used),
        "runtime_s": round(runtime_s, 4),
        "placements": placements,
    }


def load_cases_for_niche(
    suite_name: str,
    niche: str,
    *,
    limit: int = 4,
    ledger: Optional[RSILedger] = None,
) -> List[Dict[str, Any]]:
    """按场景收集评测用例。

    dev 优先级（题库窄是过拟合根因，这里换成客户视角虚拟货单为主体）：
    1. 手工套件原题（少，保留作回归锚点）
    2. **客户视角虚拟货单池**（主力，来自 virtual_orders/train.jsonl）
    3. 错题本（对抗挖出的难例）
    4. 确定性合成补题（兜底，保证至少 2 道）

    注意：虚拟池只用于 dev；val / frozen_v2 仍用冻结套件，保持盲测口径不变。
    """
    path = SUITE_PATHS[suite_name]
    raw_cases = list(json.loads(path.read_text(encoding="utf-8")).get("cases", []))
    matched: List[Dict[str, Any]] = []
    for c in raw_cases:
        if niche_of_case(c) == niche:
            matched.append(c)
        if len(matched) >= limit:
            break

    if suite_name == "dev" and ledger is not None and len(matched) < limit:
        data_dir = Path(getattr(ledger, "db_path", "")).parent
        try:
            from backend.solver_v2.rsi.virtual_pool import bin_by_niche, read_pool

            pool_bins = bin_by_niche(read_pool(data_dir, "train"))
            matched.extend(pool_bins.get(niche, [])[: limit - len(matched)])
        except Exception:
            pass

    if suite_name == "dev" and ledger is not None and len(matched) < limit:
        for hc in ledger.list_hard_cases(niche=niche, limit=limit - len(matched)):
            c_data = hc.get("case_data")
            if c_data:
                matched.append(c_data)

    if suite_name in ("val_v3", "frozen_v3"):
        # W3：新盲测套件只用套件原题，禁止虚拟池/错题本/合成补题
        return matched[:limit]

    syn_seed = 7000 + zlib.crc32(f"{suite_name}:{niche}".encode("utf-8")) % 1000
    while len(matched) < min(2, limit):
        matched.append(synthesize_niche_case(niche, syn_seed))
        syn_seed += 1
    return matched[:limit]


def mine_adversarial_cases(
    archive: Any,
    registry: OperatorRegistry,
    ledger: RSILedger,
    *,
    count: int = 12,
    seed: int = 2026,
    max_steps: int = 12000,
    progress_cb=None,
) -> Dict[str, Any]:
    """自动找茬对抗出题器：合成边界难例并筛选高 gap_to_ub 错题入库。"""
    from backend.solver_v2.rsi.genome import NICHES

    from backend.solver_v2.rsi.parallel_eval import ParallelEvaluator

    mined = 0
    best_gap = 0.0
    total = max(1, int(count))
    # 每场景错题配额：历史出现 434/471 条全压在 multistop 的失衡，这里硬性封顶
    cap = int(os.environ.get("RSI_MINE_CAP_PER_NICHE") or 60)
    existing = ledger.count_hard_cases()
    # 先把「场景 × 合成题」一次性铺开，交给并行评测内核批量跑
    pairs: List[tuple] = []
    for idx in range(total):
        niche = NICHES[idx % len(NICHES)]
        pairs.append((archive.get_genome_for_niche(niche), synthesize_niche_case(niche, int(seed) + idx * 17)))
    with ParallelEvaluator(registry=registry, max_steps=max_steps) as evaluator:
        batch = evaluator.evaluate_many([(g, [c]) for g, c in pairs], budget_s=2.0, seed=42)
    evaluated = len(batch)
    for idx, ((genome, case_data), (records, _fit)) in enumerate(zip(pairs, batch)):
        niche = NICHES[idx % len(NICHES)]
        res = records[0]
        gap = float(res["gap_to_ub_pct"])
        best_gap = max(best_gap, gap)
        target_niche = str(res["niche"])
        if target_niche != niche:
            continue  # 合成题串场（请求 A 场景、实际判定为 B）不入库，避免污染其它场景
        if existing.get(target_niche, 0) >= cap:
            continue  # 该场景已到配额上限
        if gap >= 8.0 or res["rigid_fulfillment_pct"] < 99.5:
            existing[target_niche] = existing.get(target_niche, 0) + 1
            ledger.upsert_hard_case({
                "case_id": case_data["case_id"],
                "niche": res["niche"],
                "source": "adversarial_miner",
                "container_code": res["container"],
                "sku_count": res["sku_count"],
                "ub_util_pct": res["ub_util_pct"],
                "achieved_util_pct": res["utilization_pct"],
                "gap_to_ub_pct": gap,
                "rigid_pct": res["rigid_fulfillment_pct"],
                "binding": res["binding"],
                "case_data": case_data,
            })
            mined += 1
        if progress_cb is not None:
            progress_cb((idx + 1) / total * 100.0, f"对抗挖掘 {idx + 1}/{total}: 已入库 {mined} 题")
    return {"evaluated": evaluated, "mined_hard_cases": mined, "max_gap_to_ub_pct": round(best_gap, 2)}


def capture_online_hard_case(
    container: ContainerSpec,
    cargo_skus: Sequence[CargoSKU],
    achieved_util_pct: float,
    rigid_pct: float,
    ledger: RSILedger,
    failure_mode: Optional[str] = None,
) -> Optional[str]:
    """实战难单脱敏收集：当离紧上界差距 >= 12% 或刚性不满时，剥离商品名存入错题本。"""
    bounds = compute_bounds(container, cargo_skus)
    gap = max(0.0, float(bounds.ub_util_pct) - float(achieved_util_pct))
    if gap < 12.0 and rigid_pct >= 99.0:
        return None
    features = extract_manifest_features(container, cargo_skus)
    niche = classify_manifest_niche(features)
    anon_manifest: List[Dict[str, Any]] = []
    for idx, s in enumerate(cargo_skus, start=1):
        tags: List[str] = []
        if s.target_zone == ZoneType.DOOR or PackingRole.DOOR_SEAL in s.packing_roles:
            tags.append("封柜门")
        if s.orientation_policy.allow_upright and not s.orientation_policy.allow_flat and not s.orientation_policy.allow_side:
            tags.append("严禁平放")
        if not s.stacking_policy.allow_stacking_on_top:
            tags.append("禁止叠压")
        if s.stacking_policy.must_be_on_floor or s.target_zone == ZoneType.FLOOR_ONLY:
            tags.append("必须落地")
        if s.cargo_class == CargoClass.FRAGILE:
            tags.append("易碎")
        anon_manifest.append({
            "sku": f"ANON_SKU_{idx:02d}",
            "name": f"ANON_ITEM_{idx:02d}",
            "dimensions": {"length": round(s.box.x, 4), "width": round(s.box.y, 4), "height": round(s.box.z, 4)},
            "weightKg": round(float(s.weight_kg), 3),
            "quantity": int(s.quantity.required),
            "isElastic": bool(s.quantity.is_elastic),
            "unloadStop": s.unload_stop,
            "requirement": ",".join(tags),
        })
    case_id = f"online_{niche}_{container.code}_{len(cargo_skus)}s_{int(achieved_util_pct * 10)}"
    case_data = {
        "case_id": case_id,
        "failure_mode": failure_mode,
        "family": f"online_{niche}",
        "seed": 42,
        "container": {
            "code": container.code,
            "inner": {"x": container.Lx, "y": container.Ly, "z": container.Lz},
            "maxPayloadKg": container.max_payload_kg,
        },
        "manifest": anon_manifest,
        "meta": {"source": "online_anonymized"},
    }
    ledger.upsert_hard_case({
        "case_id": case_id,
        "niche": niche,
        "source": "online_anonymized",
        "container_code": container.code,
        "sku_count": len(cargo_skus),
        "ub_util_pct": float(bounds.ub_util_pct),
        "achieved_util_pct": float(achieved_util_pct),
        "gap_to_ub_pct": gap,
        "rigid_pct": float(rigid_pct),
        "binding": bounds.binding,
        "case_data": case_data,
    })
    return case_id
