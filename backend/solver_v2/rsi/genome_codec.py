"""
SolverGenome ↔ 连续潜向量编解码（供 CMA-ES 等无梯度优化器使用）。

用途：
- 把 11 个 `ObjectiveWeights` 连续权重、4 个数值型 `SearchHyperParams`、
  3 个布尔开关与 3 组离散槽位（beam_widths / ems_strategy / rank_mode）
  统一编码为 `[0,1]^26` 的连续向量；
- 解码时四舍五入回合法取值域，保证任意采样点都能构造出可运行的 SolverGenome；
- 编码函数与解码函数互为近似逆（离散量解码后再编码保持稳定），支撑 CMA-ES 平滑搜索。

输入/输出：
- 输入：`SolverGenome`（编码）/ 连续向量 + 模板基因组（解码）
- 输出：`List[float]`（LATENT_DIM 维）/ 新的 `SolverGenome`

被谁调用：
- backend/solver_v2/rsi/tuner.py（cmaes 策略）、tests/test_rsi_cmaes_gp.py
"""
from dataclasses import fields
import math
from typing import Any, Dict, List, Sequence

from backend.solver_v2.engine.objective import ObjectiveWeights
from backend.solver_v2.rsi.genome import SearchHyperParams, SolverGenome

WEIGHT_FIELDS: List[str] = [f.name for f in fields(ObjectiveWeights)]
NUMERIC_FIELDS = (
    ("beam_depth", 1.0, 6.0),
    ("branch_k", 2.0, 6.0),
    ("rollout_max_steps", 120.0, 320.0),
    ("lns_iters", 2.0, 12.0),
)
BOOL_FIELDS = ("enable_composite", "enable_gap_fill", "enable_floor_first")
BEAM_WIDTH_PRESETS = ((1, 2, 4), (1, 2), (1, 4), (1,))
EMS_STRATEGIES = ("xzy", "dbl")
RANK_MODES = ("wall", "volume")

_WEIGHT_SPAN = 300.0
_WEIGHT_LOG = math.log1p(_WEIGHT_SPAN)
_SLICE_WEIGHTS = (0, len(WEIGHT_FIELDS))
_SLICE_NUMERIC = (11, 15)
_SLICE_BOOLS = (15, 18)
_SLICE_WIDTHS = (18, 22)
_SLICE_EMS = (22, 24)
_SLICE_RANK = (24, 26)

LATENT_DIM = int(_SLICE_RANK[1])
BOUNDS = (tuple(0.0 for _ in range(LATENT_DIM)), tuple(1.0 for _ in range(LATENT_DIM)))


def _clip01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else float(x))


def _argmax(vec: Sequence[float], start: int, stop: int) -> int:
    """在槽位区间内取最大分量的下标（稳定：相同值时取最小下标）。"""
    best_i, best_v = start, vec[start]
    for i in range(start + 1, stop):
        if vec[i] > best_v:
            best_i, best_v = i, vec[i]
    return best_i - start


def _one_hot(vec: List[float], start: int, stop: int, index: int) -> None:
    for i in range(start, stop):
        vec[i] = 0.0
    vec[start + max(0, min(stop - start - 1, int(index)))] = 1.0


def encode_genome(genome: SolverGenome) -> List[float]:
    """把基因组编码为 LATENT_DIM 维连续向量（每个分量均在 [0,1] 内）。"""
    vec = [0.0] * LATENT_DIM
    for i, name in enumerate(WEIGHT_FIELDS):
        value = max(0.0, float(getattr(genome.weights, name)))
        vec[i] = _clip01(math.log1p(value) / _WEIGHT_LOG)
    for offset, (name, lo, hi) in enumerate(NUMERIC_FIELDS):
        value = float(getattr(genome.search, name))
        vec[_SLICE_NUMERIC[0] + offset] = _clip01((value - lo) / max(hi - lo, 1e-9))
    for offset, name in enumerate(BOOL_FIELDS):
        vec[_SLICE_BOOLS[0] + offset] = 1.0 if bool(getattr(genome.search, name)) else 0.0
    widths = tuple(int(w) for w in genome.search.beam_widths)
    preset = widths if widths in BEAM_WIDTH_PRESETS else BEAM_WIDTH_PRESETS[0]
    _one_hot(vec, _SLICE_WIDTHS[0], _SLICE_WIDTHS[1], BEAM_WIDTH_PRESETS.index(preset))
    ems = genome.search.primary_ems_strategy if genome.search.primary_ems_strategy in EMS_STRATEGIES else EMS_STRATEGIES[0]
    _one_hot(vec, _SLICE_EMS[0], _SLICE_EMS[1], EMS_STRATEGIES.index(ems))
    rank = genome.search.primary_rank_mode if genome.search.primary_rank_mode in RANK_MODES else RANK_MODES[0]
    _one_hot(vec, _SLICE_RANK[0], _SLICE_RANK[1], RANK_MODES.index(rank))
    return vec


def _vector_suffix(vec: Sequence[float]) -> str:
    """由向量分量生成稳定短后缀，保证同代不同个体 genome_id 不冲突。"""
    import zlib

    packed = ",".join(f"{float(x):.6f}" for x in vec)
    return f"{zlib.crc32(packed.encode('utf-8')) % 10000:04d}"


def decode_vector(
    vec: Sequence[float],
    template: SolverGenome,
    *,
    notes: str = "CMA-ES 采样",
) -> SolverGenome:
    """把连续向量解码为新基因组（继承模板的 niche 与算子绑定）。"""
    if len(vec) != LATENT_DIM:
        raise ValueError(f"潜向量维度应为 {LATENT_DIM}，实际 {len(vec)}")

    weight_kwargs: Dict[str, float] = {}
    for i, name in enumerate(WEIGHT_FIELDS):
        weight_kwargs[name] = round(math.expm1(_clip01(float(vec[i])) * _WEIGHT_LOG), 4)

    search_kwargs: Dict[str, Any] = {}
    for offset, (name, lo, hi) in enumerate(NUMERIC_FIELDS):
        raw = lo + _clip01(float(vec[_SLICE_NUMERIC[0] + offset])) * (hi - lo)
        search_kwargs[name] = int(round(max(lo, min(hi, raw))))
    for offset, name in enumerate(BOOL_FIELDS):
        search_kwargs[name] = bool(float(vec[_SLICE_BOOLS[0] + offset]) > 0.5)
    search_kwargs["beam_widths"] = BEAM_WIDTH_PRESETS[
        _argmax(vec, _SLICE_WIDTHS[0], _SLICE_WIDTHS[1])
    ]
    search_kwargs["primary_ems_strategy"] = EMS_STRATEGIES[_argmax(vec, _SLICE_EMS[0], _SLICE_EMS[1])]
    search_kwargs["primary_rank_mode"] = RANK_MODES[_argmax(vec, _SLICE_RANK[0], _SLICE_RANK[1])]

    generation = int(template.generation) + 1
    return SolverGenome(
        genome_id=f"{template.niche[:8]}_cma_g{generation}_{_vector_suffix(vec)}",
        niche=template.niche,
        generation=generation,
        parent_id=template.genome_id,
        weights=ObjectiveWeights(**weight_kwargs),
        search=SearchHyperParams(**search_kwargs),
        operators=template.operators,
        notes=notes,
    )


def describe_vector(vec: Sequence[float]) -> Dict[str, Any]:
    """把潜向量反解成可读字典（写日志/账本用）。"""
    out: Dict[str, Any] = {}
    for i, name in enumerate(WEIGHT_FIELDS):
        out[name] = round(math.expm1(_clip01(float(vec[i])) * _WEIGHT_LOG), 2)
    for offset, (name, lo, hi) in enumerate(NUMERIC_FIELDS):
        raw = lo + _clip01(float(vec[_SLICE_NUMERIC[0] + offset])) * (hi - lo)
        out[name] = int(round(raw))
    return out
