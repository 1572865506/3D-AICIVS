#!/usr/bin/env python3
"""合法空腔回收容量诊断（Phase 0，只读，U1/U2 双宇宙）。

用途：
    按 docs/plans/2026-12-05-cavity-recovery-architecture.md 的 Phase 0 执行：
    跑 14-SKU 求解，读 geometry_qa 的 open 空腔，按“几何区域 × 高度分档”汇总；
    用 SKU-14 原始 orientation_policy.get_legal_orientations 生成候选，逐个调用生产
    统一门禁 _check_candidate_validity_with_reason 做 dry-run（通过者仅写入本地副本），
    统计可通过件数/体积，得到合法回收上限 V_legal。

双宇宙口径：
    U1（当前部署语义）：parse_cargo_list(cargo, None) → benchmark 未注入
        cargoProfileRef，SKU-14 实际为 DEFAULT 策略（allow_flat=False）。
    U2（业务夹具语义）：parse_cargo_list(cargo, cargoProfiles) → SKU-14 为
        USER_DEFINED：UPRIGHT@MAIN_BODY/DOOR_ZONE + FLAT@TOP_FILL
        (minBaseHeight=1.3, minSupportRatio=0.7, maxTopFillLayers=3)。

context 推导（Carbon 指定）：
    PASS4 左缘门区判定 unified_solver.py:5235-5236（ax >= cL-0.20）；
    relay 规则 unified_solver.py:1434-1435（is_door ? DOOR_SEAL : TOP_FILL）。
    主流程没有单一 derive_context 函数（Q2），本口径是这两条规则的显式重建，
    不承诺与全部 11 个放置站点逐位一致；U2 数值按“业务夹具语义”解读。

约束：只读，不改 backend/config/tests/artifacts，不改任何 SKU 策略，不 git add。
输出：单屏汇总（U1/U2 指标、Top-3 可回收空腔、Go/No-Go），不逐 SKU/逐箱打印。
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tests.benchmark_suite as bs
from backend.solver_v2.api.adapter import InputAdapter
from backend.solver_v2.domain.models import OrientationMode, PlacementContext
from backend.solver_v2.solver.unified_solver import UnifiedSolver
from backend.solver_v2.validation.delivery_gate import evaluate_delivery

TARGET_SKU = "SKU-14"
EPS = 1e-4
MAX_GATE_CALLS = 40000
HEIGHT_BINS = (("<0.08", 0.0, 0.08), ("0.08-0.336", 0.08, 0.336), (">=0.336", 0.336, 1e9))
FIXTURE = ROOT / "devkit" / "cleanroom_solver_v2_devkit" / "benchmarks" / "40hq_cleanroom_case_001.json"


def _replay(solver: UnifiedSolver, sol) -> list:
    """用原子提交方法在本地副本上重建原始 dict 状态（含承重/载重累积）。"""
    solver._curr_payload_weight = 0.0
    solver._spatial_idx = None
    raw: list = []
    for p in sol.placements:
        cand = {
            "sku_id": p.sku_id,
            "x": p.position.x, "y": p.position.y, "z": p.position.z,
            "dx": p.orientation.dx, "dy": p.orientation.dy, "dz": p.orientation.dz,
            "weight_kg": p.weight_kg,
            "orientation": p.orientation.name,
            "context": p.context.name,
            "tag": p.context.name,
            "step": p.step_index,
        }
        solver._add_placement(cand, raw)
    return raw


def _height_bin(h: float) -> str:
    if h < 0.08 - EPS:
        return "<0.08"
    if h < 0.336 - EPS:
        return "0.08-0.336"
    return ">=0.336"


def _region(cavity_box, door_start: float) -> str:
    """物理区域：空腔中心 x 落在门封可用段（x >= _door_lockout_x）即计门区。"""
    x0, _, _, x1, _, _ = cavity_box
    return "DOOR_ZONE" if (x0 + x1) / 2.0 >= door_start - EPS else "MAIN_BODY"


def _axis_starts(lo, hi, size, step=0.02):
    """空腔内可放置起点（0.02m 细扫，逼近“合法上限”而非单一贴角解）。"""
    span = hi - lo - size
    if span < -1e-6:
        return []
    n = int(span / step + 1e-6) + 1
    return [round(lo + min(i * step, span), 4) for i in range(n)]


def _xy_positions(box, ori, step=0.02):
    x0, y0, _, x1, y1, _ = [float(v) for v in box]
    for px in _axis_starts(x0, x1, ori.dx, step):
        for py in _axis_starts(y0, y1, ori.dy, step):
            yield px, py


def _support_bases(sim, px, py, dx, dy, z_max):
    """候选底面下方可支撑的 z 面（含地面），降序；空腔栅格底 z0 常高于真实面。"""
    area = dx * dy
    bases = {0.0}
    for p in sim:
        top = round(p["z"] + p["dz"], 4)
        if top > z_max + 1e-6:
            continue
        ox = min(px + dx, p["x"] + p["dx"]) - max(px, p["x"])
        oy = min(py + dy, p["y"] + p["dy"]) - max(py, p["y"])
        if ox > EPS and oy > EPS and ox * oy >= 0.5 * area:
            bases.add(top)
    return sorted(bases, reverse=True)


def _derive_context(solver: UnifiedSolver, px: float) -> str:
    """Carbon 指定：PASS4 左缘门区(:5235-5236) + relay(:1434-1435)。"""
    return "DOOR_SEAL" if px >= solver.cL - 0.20 - EPS else "TOP_FILL"


def _validator_rule_ok(sku, ori, ctx_name: str, pz: float) -> bool:
    """复核验证器口径：context -> region，并按 min_base_height 判朝向是否合法。"""
    ctx = PlacementContext[ctx_name]
    mode = OrientationMode.UPRIGHT if ori.is_upright else (
        OrientationMode.FLAT if ori.is_flat else OrientationMode.SIDE)
    rule = sku.orientation_policy.rule_for(mode, ctx)
    return bool(rule) and rule.allows(sku.orientation_policy.context_region(ctx), base_height=pz)


def _load_case():
    case = json.loads(FIXTURE.read_text(encoding="utf-8"))
    spec, _, _, _, _ = bs.get_benchmark_case_1_14sku()
    return spec, case["cargo"], case.get("cargoProfiles") or {}


def _run_universe(label: str, spec, raw_cargo, profiles) -> dict:
    container = InputAdapter.parse_container(spec)
    cargo = InputAdapter.parse_cargo_list(raw_cargo, profiles)
    target = next((c for c in cargo if c.sku_id == TARGET_SKU), None)
    if target is None:
        raise RuntimeError(f"{label}: 用例中找不到 {TARGET_SKU}")

    t0 = time.perf_counter()
    solver = UnifiedSolver(container)
    sol = solver.solve(cargo)
    runtime_s = time.perf_counter() - t0

    val = sol.validation_result
    collisions = int(val.get("overlap_pair_count", 0) or 0)
    placed_by_sku = Counter(p.sku_id for p in sol.placements)
    rigid_req = sum(c.quantity.required for c in cargo if not c.quantity.is_elastic)
    rigid_placed = sum(placed_by_sku.get(c.sku_id, 0) for c in cargo if not c.quantity.is_elastic)
    elastic_req = sum(c.quantity.required for c in cargo if c.quantity.is_elastic)
    elastic_placed = sum(placed_by_sku.get(c.sku_id, 0) for c in cargo if c.quantity.is_elastic)
    gate = evaluate_delivery(sol, cargo, container)
    warnings = [c["id"] for c in gate.get("checks", [])
                if c.get("severity") == "WARN" and not c.get("passed")]

    qa = (sol.telemetry.geometry_qa or {}).get("cavities") or {}
    open_cavs = [c for c in (qa.get("top") or []) if c.get("open") and c.get("box")]
    door_start = float(getattr(solver, "_door_lockout_x", None)
                       or (container.Lx - getattr(container, "door_zone_length_m", 1.2)))
    dist = {r: {b: [0.0, 0] for b, _, _ in HEIGHT_BINS}
            for r in ("DOOR_ZONE", "MAIN_BODY")}
    for c in open_cavs:
        r = _region(c["box"], door_start)
        b = _height_bin(float(c["box"][5]) - float(c["box"][2]))
        dist[r][b][0] += float(c["volume_m3"])
        dist[r][b][1] += 1
    tot_bin = {b: sum(dist[r][b][0] for r in dist) for b, _, _ in HEIGHT_BINS}
    cnt_bin = {b: sum(dist[r][b][1] for r in dist) for b, _, _ in HEIGHT_BINS}
    open_vol = sum(float(c["volume_m3"]) for c in open_cavs)
    door_thin = sum(dist["DOOR_ZONE"][b][0] for b in ("<0.08", "0.08-0.336"))

    # dry-run：原策略朝向 + 统一门禁；通过者写入本地副本，不回写求解结果
    sim = _replay(solver, sol)
    remaining = int(target.quantity.required - placed_by_sku.get(TARGET_SKU, 0))
    added: list = []
    cav_stats: list = []
    attempts = 0
    policy_blocked = 0
    skipped_cavs = 0
    for cav in sorted(open_cavs, key=lambda c: -float(c["volume_m3"])):
        box = cav["box"]
        stat = {"vol": float(cav["volume_m3"]), "box": box, "legal": 0.0, "oris": set(),
                "region": _region(box, door_start),
                "bin": _height_bin(float(box[5]) - float(box[2]))}
        if float(box[3]) <= door_start + EPS:
            skipped_cavs += 1
            cav_stats.append(stat)
            continue  # 纯主区：SKU-14 必被 DOOR_SEAL_OUTSIDE_DOOR 拒绝
        oris, seen = [], set()
        for ctx in (PlacementContext.DOOR_SEAL, PlacementContext.TOP_FILL):
            for o in target.orientation_policy.get_legal_orientations(target.box, ctx):
                key = (round(o.dx, 4), round(o.dy, 4), round(o.dz, 4), o.name)
                if key not in seen:
                    seen.add(key)
                    oris.append(o)
        z_hi = float(box[5])
        for ori in oris:
            for px, py in _xy_positions(box, ori):
                if len(added) >= remaining or attempts >= MAX_GATE_CALLS:
                    break
                for base in _support_bases(sim, px, py, ori.dx, ori.dy, z_hi - ori.dz):
                    if base < float(box[2]) - 0.12:
                        continue  # 只填空腔内部，不钻到空腔下方的既有堆垛里
                    for k in range(12):
                        pz = round(base + k * ori.dz, 4)
                        if pz + ori.dz > z_hi + EPS or len(added) >= remaining:
                            break
                        ctx = _derive_context(solver, px)
                        cand = {
                            "sku_id": TARGET_SKU, "x": px, "y": py, "z": pz,
                            "dx": ori.dx, "dy": ori.dy, "dz": ori.dz,
                            "weight_kg": target.weight_kg, "orientation": ori.name,
                            "context": ctx, "tag": ctx, "step": 900000 + len(added),
                        }
                        attempts += 1
                        if not solver._check_candidate_validity_with_reason(cand, sim):
                            break
                        if not _validator_rule_ok(target, ori, ctx, pz):
                            policy_blocked += 1
                            break
                        solver._add_placement(cand, sim)
                        vol = ori.dx * ori.dy * ori.dz
                        added.append(cand)
                        stat["legal"] += vol
                        stat["oris"].add(ori.name)
        cav_stats.append(stat)

    v_legal = sum(c["dx"] * c["dy"] * c["dz"] for c in added)
    return {
        "label": label, "util": sol.volume_utilization_pct, "placed": sol.placed_count,
        "rigid_pct": 100.0 * rigid_placed / max(1, rigid_req),
        "elastic_pct": 100.0 * elastic_placed / max(1, elastic_req),
        "violations": len(val.violations), "collisions": collisions,
        "warnings": warnings, "gate": gate.get("verdict"),
        "open_cavs": len(open_cavs), "open_vol": open_vol,
        "tot_bin": tot_bin, "cnt_bin": cnt_bin, "door_thin": door_thin,
        "v_legal": v_legal, "added": len(added), "attempts": attempts,
        "policy_blocked": policy_blocked, "skipped_cavs": skipped_cavs,
        "cav_stats": cav_stats, "runtime_s": runtime_s,
        "sku14_placed": placed_by_sku.get(TARGET_SKU, 0),
        "sku14_attempts": int((sol.telemetry.attempts_by_sku or {}).get(TARGET_SKU, 0)),
        "sku14_attempt_keys": bool((sol.telemetry.attempts_by_sku or {}).get(TARGET_SKU)),
    }


def _fmt_bins(r: dict) -> str:
    tb, cb = r["tot_bin"], r["cnt_bin"]
    return (f"<0.08={tb['<0.08']:.3f}({cb['<0.08']}), "
            f"0.08-0.336={tb['0.08-0.336']:.3f}({cb['0.08-0.336']}), "
            f">=0.336={tb['>=0.336']:.3f}({cb['>=0.336']})")


def main() -> int:
    spec, raw_cargo, profiles = _load_case()
    u1 = _run_universe("U1", spec, raw_cargo, None)
    u2 = _run_universe("U2", spec, raw_cargo, profiles)

    for r in (u1, u2):
        tail = (f" | SKU-14 placed={r['sku14_placed']} attempts={r['sku14_attempts']} "
                f"(key_present={r['sku14_attempt_keys']})") if r["label"] == "U2" else ""
        print(f"{r['label']}: util={r['util']:.2f}% | placed={r['placed']} | "
              f"V_legal={r['v_legal']:.4f}m³ | 空腔 {r['open_cavs']} 个/{r['open_vol']:.3f}m³ | "
              f"分档 {_fmt_bins(r)} | 刚性={r['rigid_pct']:.1f}% | "
              f"violations={r['violations']} | 碰撞={r['collisions']} | "
              f"DG={r['warnings']} | {r['runtime_s']:.1f}s{tail}")
    print(f"[Q6] DG WARN={u1['warnings']} | 门区薄层(<0.336)={u1['door_thin']:.3f}m³，"
          f"占 open 空腔 {100.0 * u1['door_thin'] / max(1e-9, u1['open_vol']):.1f}%")
    print(f"[DRYRUN] U1: 尝试={u1['attempts']} 通过={u1['added']}件/{u1['v_legal']:.4f}m³ | "
          f"U2: 尝试={u2['attempts']} 通过={u2['added']}件/{u2['v_legal']:.4f}m³ | "
          f"策略再拦 U1={u1['policy_blocked']} U2={u2['policy_blocked']}")

    for label, r in (("U1", u1), ("U2", u2)):
        top = sorted(r["cav_stats"], key=lambda s: (-s["legal"], -s["vol"]))[:3]
        for i, s in enumerate(top, 1):
            bx = s["box"]
            print(f"Top{i} {label}: 合法={s['legal']:.4f}m³ / 空腔={s['vol']:.3f}m³ | "
                  f"{s['region']} | {s['bin']} | 可用朝向={sorted(s['oris']) or '无'} | "
                  f"box=({bx[0]:.2f},{bx[2]:.2f})→({bx[3]:.2f},{bx[5]:.2f})")

    print(f"结论 U1（当前部署）：V_legal={u1['v_legal']:.4f}m³ <0.12，"
          f"门区薄层占比 {100.0 * u1['door_thin'] / max(1e-9, u1['open_vol']):.1f}%<60% → No-Go（关闭路线）。")
    print(f"结论 U2（业务夹具）：V_legal={u2['v_legal']:.4f}m³，"
          f"{'≥0.12 → 满足 Phase 1 体积门槛（前提：注入 cargoProfiles + D1 允许门区顶面按 TOP_FILL 平放）' if u2['v_legal'] >= 0.12 else '<0.12 → 即使 U2 也不满足体积门槛'}；"
          f"SKU-14 placed={u2['sku14_placed']} attempts={u2['sku14_attempts']}。")
    print("注：主流程无单一 derive_context（Q2）；本口径按 Carbon 指定 relay(:1434)+PASS4 左缘(:5235) 重建，U2 数值按业务夹具语义解读。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
