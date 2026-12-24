"""
RSI 统一门禁（T1/T2）：全项目**唯一**的题集配置与晋升判定入口。

用途：
- 消除各调用方（CMA-ES / GP / distiller / bundle 导入）题数与阈值漂移导致
  "冠军在两种解之间来回切换"的 P1/P2 问题；
- val/frozen 不再比较绝对利用率，而是**逐题比较 gap_to_ub**，并把"基线已贴 UB"
  的中性题排除，避免一道装不满的题锁死整个套件（P8/P9/P10）；
- 晋升必须满足最小涨幅（P3）：刚性档位提升 / 刚性 +0.3 / gap 降 0.10 / p10 升 0.2。

输入/输出：
- 输入：`niche` + 可选 `ledger`（dev 套件需要从错题本取题）、候选与基线的三套件评测记录
- 输出：`GateResult(promoted, reason, deltas, ...)`，reason 取值见 `REASONS`

被谁调用：
- backend/solver_v2/rsi/{tuner, tuner_cmaes, gp_evolver, distiller, evolver,sync_bundle,bundle_import}.py
"""
from dataclasses import dataclass, field
import os
import zlib
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.solver_v2.rsi.constitution import FitnessScore, compute_suite_fitness
from backend.solver_v2.rsi.stats import bootstrap_ci

# 唯一题集配置：所有门禁路径都必须用这一份（P1）
# dev 从 4 道扩到 40 道（客户视角虚拟货单池），这是压掉"一半训练增益是过拟合"的根因修复；
# val / frozen_v2 保持冻结套件，盲测口径不变。
# 沙盒路径（GP 种群筛选、代码晋升）是**单进程串行**跑题，40 道会把单次评测拖到十分钟级，
# 因此单独给 SANDBOX_DEV_LIMIT，只用于"能不能进决赛"的初筛。
GATE_SUITE_LIMITS: Tuple[Tuple[str, int], ...] = (
    ("dev", int(os.environ.get("RSI_DEV_LIMIT") or 40)),
    ("val", 3),
    ("frozen_v2", 6),
)
SANDBOX_DEV_LIMIT = int(os.environ.get("RSI_SANDBOX_DEV_LIMIT") or 12)

# 容忍度：宪法层要求不得放宽，这里只做命名统一
GATE_VAL_TOLERANCE = 0.15
GATE_RIGID_TOLERANCE = 0.5

# 中性题：基线与候选的 gap 都贴住 UB 时，这道题不参与 val/frozen 判定（P8/P9）
NEUTRAL_GAP = 0.05

# W3：统计显著性门禁（v3 套件）。阈值全部可 env 覆盖。
def gate_v3_suite_limits() -> Tuple[Tuple[str, int], ...]:
    """v3 四套件题量（每次调用读 env，便于测试与练功房调参）。"""
    return (
        ("dev_select", int(os.environ.get("RSI_DEV_SELECT_LIMIT") or 48)),
        ("dev_confirm", int(os.environ.get("RSI_DEV_CONFIRM_LIMIT") or 48)),
        ("val_v3", int(os.environ.get("RSI_VAL_LIMIT") or 30)),
        ("frozen_v3", int(os.environ.get("RSI_FROZEN_LIMIT") or 30)),
    )


GATE_V3_SUITE_LIMITS: Tuple[Tuple[str, int], ...] = gate_v3_suite_limits()
GATE_ALPHA = float(os.environ.get("RSI_GATE_ALPHA") or 0.05)
GATE_NONINF_UTIL = float(os.environ.get("RSI_GATE_NONINF_UTIL") or 0.5)
GATE_NONINF_RIGID = float(os.environ.get("RSI_GATE_NONINF_RIGID") or 0.5)
GATE_NONINF_RIGID_UTIL = float(os.environ.get("RSI_GATE_NONINF_RIGID_UTIL") or 0.3)

# 最小涨幅阈值（T2，可用环境变量覆盖）
MIN_GAP_GAIN = float(os.environ.get("RSI_MIN_GAP_GAIN") or 0.10)
MIN_RIGID_GAIN = float(os.environ.get("RSI_MIN_RIGID_GAIN") or 0.30)
MIN_P10_GAIN = 0.20

REASONS = ("PROMOTED", "INVALID_HARD_RULE", "NO_DEV_IMPROVEMENT",
           "BELOW_MIN_GAIN", "GENERALIZATION_GUARD_FAIL")


@dataclass(frozen=True)
class SuiteStats:
    """一个套件的逐题统计（保留逐题数组，供"按题比 gap"和中性题排除使用）。"""

    suite: str
    case_ids: Tuple[str, ...]
    utils: Tuple[float, ...]
    gaps: Tuple[float, ...]
    rigids: Tuple[float, ...]
    valid_cases: int
    case_count: int
    hard_violations: int
    starved_cases: int
    inversion_cases: int

    @classmethod
    def from_records(cls, suite: str, records: Sequence[Dict[str, Any]]) -> "SuiteStats":
        recs = list(records or [])
        return cls(
            suite=suite,
            case_ids=tuple(str(r.get("case_id", "")) for r in recs),
            utils=tuple(float(r.get("utilization_pct", 0.0)) for r in recs),
            gaps=tuple(float(r.get("gap_to_ub_pct", 100.0)) for r in recs),
            rigids=tuple(float(r.get("rigid_fulfillment_pct", 100.0)) for r in recs),
            valid_cases=sum(1 for r in recs if r.get("is_valid")),
            case_count=len(recs),
            hard_violations=sum(int(r.get("hard_violations", 0)) for r in recs),
            starved_cases=sum(1 for r in recs if int(r.get("starved_rigid_count", 0)) > 0),
            inversion_cases=sum(1 for r in recs if bool(r.get("priority_inversion", False))),
        )

    @property
    def util(self) -> float:
        return sum(self.utils) / len(self.utils) if self.utils else 0.0

    @property
    def gap(self) -> float:
        return sum(self.gaps) / len(self.gaps) if self.gaps else 100.0

    @property
    def rigid(self) -> float:
        return sum(self.rigids) / len(self.rigids) if self.rigids else 0.0

    @property
    def p10(self) -> float:
        vals = sorted(self.utils)
        if not vals:
            return 0.0
        return vals[max(0, int(len(vals) * 0.1) - (1 if len(vals) >= 10 else 0))]

    @property
    def is_valid(self) -> bool:
        return (self.case_count > 0 and self.valid_cases == self.case_count
                and self.hard_violations == 0 and self.starved_cases == 0
                and self.inversion_cases == 0)

    @property
    def rigid_tier(self) -> int:
        r = self.rigid
        for tier, threshold in ((6, 99.0), (5, 97.0), (4, 95.0), (3, 90.0), (2, 80.0), (1, 70.0)):
            if r >= threshold:
                return tier
        return 0

    def fitness(self) -> FitnessScore:
        """与 FitnessScore 兼容的聚合（归档/快照继续用它）。"""
        records = [
            {"utilization_pct": u, "gap_to_ub_pct": g, "rigid_fulfillment_pct": r,
             "is_valid": i < self.valid_cases, "hard_violations": 0,
             "starved_rigid_count": 0, "priority_inversion": False, "runtime_s": 0.0}
            for i, (u, g, r) in enumerate(zip(self.utils, self.gaps, self.rigids))
        ]
        return compute_suite_fitness(records)


@dataclass(frozen=True)
class GateResult:
    promoted: bool
    reason: str
    dev_gain: str = ""
    dev_delta_util: float = 0.0
    val_gap_delta: float = 0.0
    frozen_gap_delta: float = 0.0
    dev_rigid_delta: float = 0.0
    informative: Dict[str, int] = field(default_factory=dict)
    ci: Dict[str, Any] = field(default_factory=dict)
    n_informative: Dict[str, int] = field(default_factory=dict)
    stage_failed: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "promoted": self.promoted, "reason": self.reason, "dev_gain": self.dev_gain,
            "dev_delta_util": round(self.dev_delta_util, 4),
            "val_gap_delta": round(self.val_gap_delta, 4),
            "frozen_gap_delta": round(self.frozen_gap_delta, 4),
            "dev_rigid_delta": round(self.dev_rigid_delta, 4),
            "informative": dict(self.informative),
            "ci": self.ci, "n_informative": dict(self.n_informative),
            "stage_failed": self.stage_failed,
        }


def stats_from_fitness(fit: FitnessScore, suite: str) -> SuiteStats:
    """没有逐题记录时的降级构造（只保留聚合值，按题 gap 逻辑退化为比较平均值）。"""
    return SuiteStats(
        suite=suite, case_ids=("__aggregate__",),
        utils=(float(fit.avg_utilization_pct),), gaps=(float(fit.avg_gap_to_ub_pct),),
        rigids=(float(fit.avg_rigid_fulfillment_pct),),
        valid_cases=int(fit.valid_cases), case_count=int(fit.case_count),
        hard_violations=int(fit.total_hard_violations),
        starved_cases=int(fit.starved_rigid_cases), inversion_cases=int(fit.priority_inversion_cases),
    )


def gate_cases(niche: str, ledger: Any = None) -> Dict[str, List[Dict[str, Any]]]:
    """按 GATE_SUITE_LIMITS 取三套件题集（唯一入口）。"""
    from backend.solver_v2.rsi.curriculum import load_cases_for_niche

    out: Dict[str, List[Dict[str, Any]]] = {}
    for suite, limit in GATE_SUITE_LIMITS:
        out[suite] = load_cases_for_niche(suite, niche, limit=limit,
                                          ledger=ledger if suite == "dev" else None)
    return out


def _informative_gap(cand: SuiteStats, base: SuiteStats) -> Tuple[float, int]:
    """按题比较 gap：基线已贴 UB 且候选也贴 UB 的题视为中性，排除后再取候选平均 gap。"""
    cand_gaps, base_gaps = [], []
    for cg, bg in zip(cand.gaps, base.gaps):
        if cg < NEUTRAL_GAP and bg < NEUTRAL_GAP:
            continue
        cand_gaps.append(cg)
        base_gaps.append(bg)
    if not cand_gaps:
        return 0.0, 0
    return sum(cand_gaps) / len(cand_gaps), len(cand_gaps)


def dev_gain_ok(cand: SuiteStats, base: SuiteStats) -> Tuple[bool, str]:
    """T2：dev 必须"严格更好"且达到最小涨幅，防止 +0.01 的噪声晋升。"""
    if not cand.is_valid:
        return False, "CAND_INVALID"
    if cand.rigid < base.rigid - GATE_RIGID_TOLERANCE:
        return False, "RIGID_REGRESS"
    if (cand.rigid_tier, cand.rigid, -cand.gap, cand.p10, cand.util) <= \
       (base.rigid_tier, base.rigid, -base.gap, base.p10, base.util):
        return False, "NOT_STRICTLY_BETTER"
    if cand.rigid_tier > base.rigid_tier:
        return True, "RIGID_TIER_UP"
    if cand.rigid >= base.rigid + MIN_RIGID_GAIN:
        return True, "RIGID_UP"
    if cand.rigid >= base.rigid - 0.05 and cand.gap <= base.gap - MIN_GAP_GAIN:
        return True, "GAP_DOWN"
    if (cand.rigid >= base.rigid - 0.05 and cand.gap <= base.gap + 1e-9
            and cand.p10 >= base.p10 + MIN_P10_GAIN):
        return True, "P10_UP"
    return False, "BELOW_MIN_GAIN"


def gate_decision(cand: Dict[str, SuiteStats], base: Dict[str, SuiteStats]) -> GateResult:
    """三道盲测门禁的唯一判定实现。"""
    d, b = cand["dev"], base["dev"]
    val, bval = cand["val"], base["val"]
    frz, bfrz = cand["frozen_v2"], base["frozen_v2"]
    val_gap, val_n = _informative_gap(val, bval)
    frz_gap, frz_n = _informative_gap(frz, bfrz)
    base_val_gap, _ = _informative_gap(bval, bval)
    base_frz_gap, _ = _informative_gap(bfrz, bfrz)
    info = {"val": val_n, "frozen_v2": frz_n}
    deltas = dict(
        dev_delta_util=d.util - b.util,
        val_gap_delta=val_gap - base_val_gap,
        frozen_gap_delta=frz_gap - base_frz_gap,
        dev_rigid_delta=d.rigid - b.rigid,
    )

    if not (d.is_valid and val.is_valid and frz.is_valid):
        return GateResult(False, "INVALID_HARD_RULE", informative=info, **deltas)
    if d.rigid < b.rigid - GATE_RIGID_TOLERANCE or d.util < b.util - 1e-9 and d.rigid < b.rigid:
        return GateResult(False, "NO_DEV_IMPROVEMENT", informative=info, **deltas)
    ok, why = dev_gain_ok(d, b)
    if not ok:
        reason = "NO_DEV_IMPROVEMENT" if why in ("CAND_INVALID", "RIGID_REGRESS", "NOT_STRICTLY_BETTER") \
            else "BELOW_MIN_GAIN"
        return GateResult(False, reason, dev_gain=why, informative=info, **deltas)
    general_ok = (val_gap - base_val_gap <= GATE_VAL_TOLERANCE
                  and frz_gap - base_frz_gap <= GATE_VAL_TOLERANCE
                  and val.rigid >= bval.rigid - GATE_RIGID_TOLERANCE
                  and frz.rigid >= bfrz.rigid - GATE_RIGID_TOLERANCE)
    if not general_ok:
        return GateResult(False, "GENERALIZATION_GUARD_FAIL", dev_gain=why, informative=info, **deltas)
    return GateResult(True, "PROMOTED", dev_gain=why, informative=info, **deltas)


def scalarize_fitness(fit: FitnessScore) -> float:
    """把帕累托 FitnessScore 压成 CMA-ES 可用标量（与 sort_key 完全同序）。"""
    return (
        (1e12 if fit.is_valid else 0.0)
        + fit.rigid_tier() * 1e8
        + fit.avg_rigid_fulfillment_pct * 1e5
        - fit.avg_gap_to_ub_pct * 1e3
        + fit.p10_utilization_pct * 1e0
        + fit.avg_utilization_pct * 1e-3
    )


def gate_passed(cand_dev: FitnessScore, cand_val: FitnessScore, cand_frozen: FitnessScore,
                base_dev: FitnessScore, base_val: FitnessScore, base_frozen: FitnessScore) -> bool:
    """兼容旧调用：仅凭 FitnessScore 的快速判定（不含逐题 gap，正式路径请用 gate_decision）。"""
    rigid_ok = cand_dev.avg_rigid_fulfillment_pct >= base_dev.avg_rigid_fulfillment_pct - GATE_RIGID_TOLERANCE
    dev_ok = cand_dev.is_valid and rigid_ok and cand_dev.sort_key() > base_dev.sort_key()
    val_ok = cand_val.is_valid and cand_val.avg_utilization_pct >= base_val.avg_utilization_pct - GATE_VAL_TOLERANCE
    frozen_ok = cand_frozen.is_valid and cand_frozen.avg_utilization_pct >= base_frozen.avg_utilization_pct - GATE_VAL_TOLERANCE
    return bool(dev_ok and val_ok and frozen_ok)


# ---------------------------------------------------------------- W3：v3 统计门禁
def gate_cases_v3(niche: str, ledger: Any = None) -> Dict[str, List[Dict[str, Any]]]:
    """四套件取题：dev 池按 case_id crc32 奇偶确定性拆成 dev_select / dev_confirm。"""
    from backend.solver_v2.rsi.curriculum import load_cases_for_niche

    limits = dict(gate_v3_suite_limits())
    dev_pool = load_cases_for_niche("dev", niche,
                                    limit=limits["dev_select"] + limits["dev_confirm"],
                                    ledger=ledger)
    select: List[Dict[str, Any]] = []
    confirm: List[Dict[str, Any]] = []
    for case in dev_pool:
        cid = str(case.get("case_id"))
        (select if (zlib.crc32(cid.encode("utf-8")) & 1) == 0 else confirm).append(case)
    return {
        "dev_select": select[: limits["dev_select"]],
        "dev_confirm": confirm[: limits["dev_confirm"]],
        "val_v3": load_cases_for_niche("val_v3", niche, limit=limits["val_v3"]),
        "frozen_v3": load_cases_for_niche("frozen_v3", niche, limit=limits["frozen_v3"]),
    }


def _paired_ci(cand: SuiteStats, base: SuiteStats, metric: str, *,
               alpha: float = GATE_ALPHA, neutral: float = NEUTRAL_GAP):
    """逐题配对（剔除双方都贴 UB 的中性题）并返回 (mean, lo, hi), n。

    metric 方向统一为「越大越好」：util=cand-base，gap=base-cand，rigid=cand-base。
    """
    if len(cand.case_ids) != len(base.case_ids):
        raise ValueError(f"配对题数不一致: cand={len(cand.case_ids)} base={len(base.case_ids)}")
    deltas: List[float] = []
    for cg, bg, cu, bu, cr, br in zip(cand.gaps, base.gaps, cand.utils, base.utils,
                                      cand.rigids, base.rigids):
        if cg < neutral and bg < neutral:
            continue
        if metric == "gap":
            deltas.append(float(bg) - float(cg))
        elif metric == "util":
            deltas.append(float(cu) - float(bu))
        else:
            deltas.append(float(cr) - float(br))
    if not deltas:
        return (0.0, 0.0, 0.0), 0
    mean, lo, hi = bootstrap_ci(deltas, alpha=alpha)
    return (mean, lo, hi), len(deltas)


def gate_decision_v2(cand: Dict[str, SuiteStats], base: Dict[str, SuiteStats]) -> GateResult:
    """W3 统计显著性门禁：dev_select 显著 → dev_confirm 复核 → val_v3/frozen_v3 非劣效。"""
    names = ("dev_select", "dev_confirm", "val_v3", "frozen_v3")
    ci: Dict[str, Any] = {}
    n_inf: Dict[str, int] = {}

    def _ci(suite: str, metric: str):
        pair, n = _paired_ci(cand[suite], base[suite], metric)
        ci.setdefault(suite, {})[metric] = {"mean": pair[0], "lo": pair[1], "hi": pair[2]}
        n_inf[suite] = max(n_inf.get(suite, 0), n)
        return pair

    for suite in names:
        if not cand[suite].is_valid:
            return GateResult(False, "INVALID_HARD_RULE", stage_failed=suite,
                              ci=ci, n_informative=n_inf,
                              informative={k: n_inf.get(k, 0) for k in names})

    sel = {m: _ci("dev_select", m) for m in ("util", "gap", "rigid")}
    base_delta = dict(
        dev_delta_util=round(sel["util"][0], 4),
        dev_rigid_delta=round(sel["rigid"][0], 4),
    )
    repaired_select = not base["dev_select"].is_valid
    gap_ok = sel["gap"][1] > 0.0 and sel["rigid"][1] > -GATE_NONINF_RIGID
    rigid_ok = sel["rigid"][1] > 0.0 and sel["util"][1] > -GATE_NONINF_RIGID_UTIL
    if not (repaired_select or gap_ok or rigid_ok):
        return GateResult(False, "NO_SIGNIFICANT_GAIN", stage_failed="dev_select",
                          ci=ci, n_informative=n_inf, informative={k: n_inf.get(k, 0) for k in names},
                          **base_delta)

    conf = {m: _ci("dev_confirm", m) for m in ("util", "gap", "rigid")}
    repaired_confirm = not base["dev_confirm"].is_valid
    conf_gap_ok = conf["gap"][1] > 0.0 and conf["rigid"][1] > -GATE_NONINF_RIGID
    conf_rigid_ok = conf["rigid"][1] > 0.0 and conf["util"][1] > -GATE_NONINF_RIGID_UTIL
    if repaired_select and repaired_confirm:
        confirm_ok, gain = True, "REPAIR_VALID"
    elif gap_ok and rigid_ok:
        confirm_ok = conf_gap_ok or conf_rigid_ok
        gain = "GAP_CI" if conf_gap_ok else "RIGID_CI"
    elif gap_ok:
        confirm_ok, gain = conf_gap_ok, "GAP_CI"
    elif rigid_ok:
        confirm_ok, gain = conf_rigid_ok, "RIGID_CI"
    else:
        # 仅 dev_select 修复了基线违规而 dev_confirm 基线原本合法：要求非劣效
        confirm_ok = (conf["util"][1] >= -GATE_NONINF_UTIL and conf["rigid"][1] >= -GATE_NONINF_RIGID)
        gain = "REPAIR_VALID"
    if not confirm_ok:
        return GateResult(False, "CONFIRM_FAIL", stage_failed="dev_confirm", dev_gain=gain,
                          ci=ci, n_informative=n_inf, informative={k: n_inf.get(k, 0) for k in names},
                          **base_delta)

    val_gap_old = 0.0
    frozen_gap_old = 0.0
    for suite in ("val_v3", "frozen_v3"):
        vals = {m: _ci(suite, m) for m in ("util", "gap", "rigid")}
        if suite == "val_v3":
            val_gap_old = round(-vals["gap"][0], 4)
        else:
            frozen_gap_old = round(-vals["gap"][0], 4)
        if not base[suite].is_valid:
            continue
        if vals["util"][1] < -GATE_NONINF_UTIL or vals["rigid"][1] < -GATE_NONINF_RIGID:
            return GateResult(False, "GENERALIZATION_GUARD_FAIL", stage_failed=suite,
                              dev_gain=gain, val_gap_delta=val_gap_old,
                              frozen_gap_delta=frozen_gap_old,
                              ci=ci, n_informative=n_inf,
                              informative={k: n_inf.get(k, 0) for k in names}, **base_delta)

    return GateResult(True, "PROMOTED", dev_gain=gain, val_gap_delta=val_gap_old,
                      frozen_gap_delta=frozen_gap_old, ci=ci, n_informative=n_inf,
                      informative={k: n_inf.get(k, 0) for k in names}, **base_delta)


def select_gain_branch(cand: SuiteStats, base: SuiteStats) -> Tuple[Optional[str], Dict[str, Any]]:
    """dev_select 阶段：返回命中的增益分支（GAP_CI / RIGID_CI / None）与各指标 CI。"""
    cis: Dict[str, Any] = {}
    for metric in ("util", "gap", "rigid"):
        pair, n = _paired_ci(cand, base, metric)
        cis[metric] = {"mean": pair[0], "lo": pair[1], "hi": pair[2], "n": n}
    gap_ok = cis["gap"]["lo"] > 0.0 and cis["rigid"]["lo"] > -GATE_NONINF_RIGID
    rigid_ok = cis["rigid"]["lo"] > 0.0 and cis["util"]["lo"] > -GATE_NONINF_RIGID_UTIL
    branch = "GAP_CI" if gap_ok else ("RIGID_CI" if rigid_ok else None)
    return branch, cis


def confirm_significant(branch: str, cand: SuiteStats, base: SuiteStats) -> Tuple[bool, Dict[str, Any]]:
    """dev_confirm 复核：同一增益分支必须再次成立（抵消赢家诅咒）。"""
    cis: Dict[str, Any] = {}
    for metric in ("util", "gap", "rigid"):
        pair, n = _paired_ci(cand, base, metric)
        cis[metric] = {"mean": pair[0], "lo": pair[1], "hi": pair[2], "n": n}
    if branch == "GAP_CI":
        ok = cis["gap"]["lo"] > 0.0 and cis["rigid"]["lo"] > -GATE_NONINF_RIGID
    else:
        ok = cis["rigid"]["lo"] > 0.0 and cis["util"]["lo"] > -GATE_NONINF_RIGID_UTIL
    return ok, cis
