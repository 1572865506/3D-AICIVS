"""
Policy-Value 网络状态特征 v2/v4（离线自博弈用）与候选块动作特征。

用途：
- **状态特征 v2（68 维）**：原 10 维残局统计 + 粗粒度顶面高度图（X 向 12 段 × Y 向 4 段 = 48）
  + EMS 体积分布直方图（6 桶）+ 剩余货物体积/刚性/顶帽/落地占比（4 维）；
- **状态特征 v4（74 维）**：v2 的 68 维末尾再拼接 6 维 Niche One-Hot，
  让单一网络区分薄板封门/多站点/易碎压底等截然不同的策略偏好；
- **动作特征（16 维/候选块）**：归一化 dx/dy/dz、EMSFill、yz_fit、刚性/顶帽/落地标志、
  stop_key、单位重量、复合标志、倾覆安全、易碎/重货标志、剩余余量；
- 全部为纯 Python 标量运算（无 numpy 依赖），单次提取 < 0.2ms，且**逐位可复现**。

输入/输出：
- 输入：`PlacementState`、`ContainerSpec`、`sku_map`、`EMS`、`CandidateBlock`、niche
- 输出：定长 `List[float]`（v2 状态 68 维 / v4 状态 74 维 / 动作 16 维）

被谁调用：
- backend/solver_v2/rsi/selfplay.py、nn_infer.py、training/rsi_torch/dataset.py、
  tests/test_rsi_selfplay_nn_infer.py
"""
from typing import Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec
from backend.solver_v2.engine.blocks import CandidateBlock
from backend.solver_v2.engine.construct import PlacementState
from backend.solver_v2.engine.ems import EMS
from backend.solver_v2.rsi.genome import NICHES
from backend.solver_v2.rsi.trajectory import extract_state_vector

GRID_X = 12
GRID_Y = 4
EMS_BINS = 6
HIST_BINS = 4
BASE_DIM = 10
HEIGHT_DIM = GRID_X * GRID_Y
STATE_DIM = BASE_DIM + HEIGHT_DIM + EMS_BINS + HIST_BINS
ACTION_DIM = 16
FEATURE_VERSION = 2
FEATURE_VERSION_V4 = 3
NICHE_DIM = len(NICHES)
STATE_DIM_V4 = STATE_DIM + NICHE_DIM

STATE_FEATURE_NAMES = tuple(
    [f"base_{i}" for i in range(BASE_DIM)]
    + [f"height_{i}_{j}" for i in range(GRID_X) for j in range(GRID_Y)]
    + [f"ems_bin_{i}" for i in range(EMS_BINS)]
    + ["rem_vol_rigid_ratio", "rem_vol_topcap_ratio", "rem_vol_floor_ratio", "rem_sku_coverage"]
)
STATE_FEATURE_NAMES_V4 = STATE_FEATURE_NAMES + tuple(f"niche_{name}" for name in NICHES)
ACTION_FEATURE_NAMES = (
    "dx_ratio", "dy_ratio", "dz_ratio", "ems_fill", "block_fill", "yz_fit",
    "is_rigid", "is_top_cap", "is_floor_only", "stop_key", "unit_weight_ratio",
    "is_composite", "tipping_safe", "has_fragile", "has_heavy", "min_dim_slack",
)
assert len(STATE_FEATURE_NAMES) == STATE_DIM and len(ACTION_FEATURE_NAMES) == ACTION_DIM
assert len(STATE_FEATURE_NAMES_V4) == STATE_DIM_V4


def _height_map(state: PlacementState, container: ContainerSpec) -> List[float]:
    """把顶面高度压成 GRID_X × GRID_Y 的粗粒度高度图（按 Lz 归一化）。"""
    grid = [0.0] * HEIGHT_DIM
    lx = max(float(container.Lx), 1e-6)
    ly = max(float(container.Ly), 1e-6)
    lz = max(float(container.Lz), 1e-6)
    cw, ch = lx / GRID_X, ly / GRID_Y
    for p in state.placements:
        i0 = max(0, min(GRID_X - 1, int(p.min_x / cw)))
        i1 = max(0, min(GRID_X - 1, int(max(p.min_x, p.max_x - 1e-9) / cw)))
        j0 = max(0, min(GRID_Y - 1, int(p.min_y / ch)))
        j1 = max(0, min(GRID_Y - 1, int(max(p.min_y, p.max_y - 1e-9) / ch)))
        top = min(1.0, max(0.0, float(p.max_z) / lz))
        for i in range(i0, i1 + 1):
            base = i * GRID_Y
            for j in range(j0, j1 + 1):
                if top > grid[base + j]:
                    grid[base + j] = top
    return grid


def _ems_histogram(state: PlacementState, container: ContainerSpec) -> List[float]:
    """按体积占比把当前极大空闲空间分到 6 个对数桶（归一化为占比）。"""
    hist = [0.0] * EMS_BINS
    spaces = list(getattr(state.ems, "spaces", []))
    if not spaces:
        return hist
    c_vol = max(float(container.volume), 1e-9)
    for space in spaces:
        ratio = max(0.0, float(space.volume) / c_vol)
        idx = min(EMS_BINS - 1, max(0, int((ratio ** 0.5) * EMS_BINS)))
        hist[idx] += 1.0
    total = float(len(spaces))
    return [round(v / total, 6) for v in hist]


def _remaining_stats(state: PlacementState, sku_map: Dict[str, CargoSKU],
                     container: ContainerSpec) -> List[float]:
    """剩余货量结构：刚性体积占比、顶帽体积占比、必须落地体积占比、SKU 覆盖。"""
    c_vol = max(float(container.volume), 1e-9)
    rigid = topcap = floor_only = 0.0
    covered = 0
    for sid, qty in state.remaining.items():
        if qty <= 0:
            continue
        sku = sku_map.get(sid)
        if sku is None:
            continue
        covered += 1
        vol = float(sku.box.volume) * int(qty)
        if not sku.quantity.is_elastic:
            rigid += vol
        stk = sku.stacking_policy
        if stk.must_be_on_floor:
            floor_only += vol
        elif (not stk.allow_stacking_on_top) or (
            stk.max_bearing_kg is not None and sku.weight_kg > 1e-6 and stk.max_bearing_kg < sku.weight_kg * 1.5
        ):
            topcap += vol
    return [
        round(rigid / c_vol, 6),
        round(topcap / c_vol, 6),
        round(floor_only / c_vol, 6),
        round(covered / max(1, len(sku_map)), 6),
    ]


def extract_state_features_v2(
    state: PlacementState,
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
) -> List[float]:
    """提取 68 维状态特征（10 base + 48 高度图 + 6 EMS 直方图 + 4 剩余结构）。"""
    base = list(extract_state_vector(state, container, sku_map))
    return base + _height_map(state, container) + _ems_histogram(state, container) + _remaining_stats(state, sku_map, container)


def niche_one_hot(niche: Optional[str]) -> List[float]:
    """6 维 Niche One-Hot；未知/空场景返回全零（网络退化为通用先验）。"""
    hot = [0.0] * NICHE_DIM
    if niche in NICHES:
        hot[NICHES.index(niche)] = 1.0
    return hot


def extract_state_features_v4(
    state: PlacementState,
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
    niche: Optional[str],
) -> List[float]:
    """提取 74 维状态特征（v2 的 68 维 + 6 维 Niche One-Hot）。"""
    return extract_state_features_v2(state, container, sku_map) + niche_one_hot(niche)


def _stop_key_norm(block: CandidateBlock, sku_map: Dict[str, CargoSKU]) -> float:
    max_stop = 0
    for sku in sku_map.values():
        if sku.unload_stop is not None and int(sku.unload_stop) > max_stop:
            max_stop = int(sku.unload_stop)
    return float(block.stop_key) / float(max(1, max_stop))


def extract_action_features(state: PlacementState, ems: EMS, block: CandidateBlock) -> List[float]:
    """提取单候选块的 16 维动作特征（全部归一化到 [0,1] 量级）。"""
    container = state.container
    lx = max(float(container.Lx), 1e-6)
    ly = max(float(container.Ly), 1e-6)
    lz = max(float(container.Lz), 1e-6)
    max_pay = max(float(container.max_payload_kg), 1e-6)
    ems_vol = max(float(ems.volume), 1e-9)
    block_min = min(float(block.dx), float(block.dy), float(block.dz))
    ems_min = max(float(ems.min_dim), 1e-9)
    return [
        min(1.0, float(block.dx) / lx),
        min(1.0, float(block.dy) / ly),
        min(1.0, float(block.dz) / lz),
        min(1.0, float(block.volume) / ems_vol),
        min(1.0, max(0.0, float(block.fill_ratio))),
        min(1.0, min(float(block.dy) / max(float(ems.dy), 1e-9), float(block.dz) / max(float(ems.dz), 1e-9))),
        1.0 if block.has_rigid else 0.0,
        1.0 if block.is_top_cap else 0.0,
        1.0 if block.is_floor_only else 0.0,
        _stop_key_norm(block, state.sku_map),
        min(1.0, float(block.unit_weight_kg) / max_pay),
        1.0 if block.is_composite else 0.0,
        1.0 if block.tipping_safe else 0.0,
        1.0 if block.has_fragile else 0.0,
        1.0 if block.has_heavy else 0.0,
        max(0.0, min(1.0, (ems_min - block_min) / ems_min)),
    ]


def extract_action_matrix(
    state: PlacementState, ems: EMS, blocks: Sequence[CandidateBlock],
) -> List[List[float]]:
    """批量提取候选块动作特征矩阵（供策略头打分）。"""
    return [extract_action_features(state, ems, blk) for blk in blocks]
