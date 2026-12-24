"""
配对统计工具（北极星评测与统计显著性门禁共用，W2.1）。

用途：
- `paired_deltas`：逐题配对差值（候选 − 基线），比赛口径统一；
- `bootstrap_ci`：确定性配对 bootstrap 95% 置信区间（(mean, lo, hi)）；
- `sign_test_p`：剔除平局后的单侧精确二项检验 p 值（H1：候选更好）。

输入/输出：
- 输入：等长的候选/基线逐题指标序列；或差值序列
- 输出：差值列表 / (mean, lo, hi) / p 值

被谁调用：
- scripts/rsi_north_star.py、backend/solver_v2/rsi/gates.py（gate_decision_v2）
"""
import math
import random
from typing import List, Sequence, Tuple


def paired_deltas(cand: Sequence[float], base: Sequence[float]) -> List[float]:
    """逐题配对差值 cand[i] - base[i]；长度不一致直接报错。"""
    if len(cand) != len(base):
        raise ValueError(f"配对长度不一致: cand={len(cand)} base={len(base)}")
    return [float(c) - float(b) for c, b in zip(cand, base)]


def bootstrap_ci(
    deltas: Sequence[float],
    *,
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 20261212,
) -> Tuple[float, float, float]:
    """确定性配对 bootstrap：返回 (mean, lo, hi)，全零序列返回 (0,0,0)。"""
    values = [float(d) for d in deltas]
    if not values:
        return (0.0, 0.0, 0.0)
    mean = sum(values) / len(values)
    if all(abs(v) < 1e-15 for v in values):
        return (0.0, 0.0, 0.0)
    rng = random.Random(int(seed))
    n = len(values)
    means: List[float] = []
    for _ in range(max(1, int(n_boot))):
        acc = 0.0
        for _ in range(n):
            acc += values[rng.randrange(n)]
        means.append(acc / n)
    means.sort()
    lo_idx = max(0, min(len(means) - 1, int((alpha / 2.0) * len(means))))
    hi_idx = max(0, min(len(means) - 1, int((1.0 - alpha / 2.0) * len(means))))
    return (round(mean, 6), round(means[lo_idx], 6), round(means[hi_idx], 6))


def sign_test_p(deltas: Sequence[float], *, tie_eps: float = 0.05) -> float:
    """单侧符号检验：H1 候选更好；|Δ| < tie_eps 视为平局剔除。"""
    decisive = [float(d) for d in deltas if abs(float(d)) >= float(tie_eps)]
    n = len(decisive)
    if n == 0:
        return 1.0
    wins = sum(1 for d in decisive if d > 0)
    tail = sum(math.comb(n, i) for i in range(wins, n + 1))
    return min(1.0, tail / float(2 ** n))
