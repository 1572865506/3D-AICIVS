"""
RSI 经验蒸馏轨迹总线（Teacher 慢搜索轨迹 + 人工反馈桥接）。

用途：
- 在离线大预算深度搜索（Teacher Search）中采集状态特征向量，搜索结束后回填终局得分；
- 桥接 data/feedback.db 中人工编辑会话与箱级正负样本，沉淀至 trajectories/*.jsonl；
- 为第三层轻量 ValuePruner 蒸馏提供统一、干净、无敏感信息的数值特征数据集。

输入/输出：
- 输入：PlacementState, ContainerSpec, sku_map 或 feedback.db 路径
- 输出：10 维归一化几何状态特征向量、JSONL 轨迹记录

被谁调用：
- backend/solver_v2/rsi/distiller.py、tests/test_rsi_trajectory_distill.py
"""
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from backend.solver_v2.domain.models import CargoSKU, ContainerSpec
from backend.solver_v2.engine.construct import PlacementState
from backend.solver_v2.engine.objective import _is_top_cap, _min_remaining_dim
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR

FEATURE_NAMES: tuple[str, ...] = (
    "placed_vol_ratio",
    "rigid_rem_ratio",
    "max_x_ratio",
    "ems_density",
    "dead_cavity_ratio",
    "mean_top_z_ratio",
    "std_top_z_ratio",
    "top_cap_floor_waste",
    "sku_coverage_ratio",
    "payload_ratio",
)


def extract_state_vector(
    state: PlacementState,
    container: ContainerSpec,
    sku_map: Dict[str, CargoSKU],
) -> List[float]:
    """提取 10 维纯数值归一化残局状态特征向量（<0.05ms）。"""
    c_vol = max(float(container.volume), 1e-9)
    lx = max(float(container.Lx), 1e-6)
    lz = max(float(container.Lz), 1e-6)
    max_pay = max(float(container.max_payload_kg), 1e-6)

    placed_vol = 0.0
    max_x = 0.0
    top_zs: List[float] = []
    floor_waste = 0.0
    placed_skus = set()

    for p in state.placements:
        placed_vol += p.volume
        placed_skus.add(p.sku_id)
        if p.max_x > max_x:
            max_x = p.max_x
        top_zs.append(p.max_z)
        sku = sku_map.get(p.sku_id)
        if sku is not None and p.min_z <= 1e-3 and _is_top_cap(sku):
            hr = max(0.0, lz - p.max_z)
            if hr > 0.25:
                floor_waste += (p.max_x - p.min_x) * (p.max_y - p.min_y) * hr

    rigid_rem_vol = sum(
        sku_map[sid].box.volume * qty
        for sid, qty in state.remaining.items()
        if qty > 0 and sid in sku_map and not sku_map[sid].quantity.is_elastic
    )
    min_dim = _min_remaining_dim(state.remaining, sku_map)
    dead_vol = state.ems.dead_volume(min_dim) if min_dim > 0.0 else 0.0

    n_top = len(top_zs)
    if n_top > 0:
        mean_z = sum(top_zs) / n_top
        var_z = sum((z - mean_z) ** 2 for z in top_zs) / n_top
        std_z = var_z ** 0.5
    else:
        mean_z, std_z = 0.0, 0.0

    active_skus = max(1, sum(1 for s in sku_map.values() if int(s.quantity.required) > 0))
    return [
        round(min(1.0, placed_vol / c_vol), 5),
        round(min(2.0, rigid_rem_vol / c_vol), 5),
        round(min(1.0, max_x / lx), 5),
        round(min(1.0, len(state.ems) / 128.0), 5),
        round(min(1.0, dead_vol / c_vol), 5),
        round(min(1.0, mean_z / lz), 5),
        round(min(1.0, std_z / lz), 5),
        round(min(1.0, floor_waste / c_vol), 5),
        round(min(1.0, len(placed_skus) / active_skus), 5),
        round(min(1.0, float(state.weight) / max_pay), 5),
    ]


class TrajectoryBus:
    """慢搜索轨迹采集与人工反馈统一写入总线。"""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else DEFAULT_RSI_DATA_DIR
        self.traj_dir = self.data_dir / "trajectories"
        self.traj_dir.mkdir(parents=True, exist_ok=True)
        self.traj_file = self.traj_dir / "teacher_trajectories.jsonl"

    @staticmethod
    def make_recorder(
        container: ContainerSpec,
        sku_map: Dict[str, CargoSKU],
        buffer: List[Dict[str, Any]],
        *,
        max_samples: int = 32,
    ) -> Callable[[PlacementState, PlacementState, float], None]:
        """构造挂载于 id_beam 的轻量采样钩子。"""
        def _record(child: PlacementState, roll: PlacementState, rollout_score: float) -> None:
            if len(buffer) >= max_samples:
                return
            c_vol = max(float(container.volume), 1e-9)
            roll_util = sum(p.volume for p in roll.placements) / c_vol * 100.0
            buffer.append({
                "features": extract_state_vector(child, container, sku_map),
                "roll_util_pct": round(roll_util, 4),
                "rollout_score": round(float(rollout_score), 4),
            })
        return _record

    def append_case_trajectories(
        self,
        case_id: str,
        niche: str,
        final_util_pct: float,
        samples: Sequence[Dict[str, Any]],
    ) -> int:
        """用终局结果回填轨迹价值标签并持久化追加至 JSONL。"""
        if not samples:
            return 0
        lines: List[str] = []
        for s in samples:
            # 价值目标 = 终局利用率与局部 Rollout 的加权融合残差
            target = 0.6 * float(final_util_pct) + 0.4 * float(s.get("roll_util_pct", final_util_pct))
            row = {
                "case_id": case_id,
                "niche": niche,
                "features": list(s["features"]),
                "target": round(target, 4),
            }
            lines.append(json.dumps(row, ensure_ascii=False))
        with self.traj_file.open("a", encoding="utf-8") as f:
            for ln in lines:
                f.write(ln + "\n")
        return len(lines)

    def load_trajectories(self, limit: int = 2000) -> List[Dict[str, Any]]:
        if not self.traj_file.exists():
            return []
        rows: List[Dict[str, Any]] = []
        for line in self.traj_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows[-limit:]

    @staticmethod
    def import_human_feedback_stats(feedback_db_path: Optional[Path] = None) -> Dict[str, int]:
        """统计并桥接 data/feedback.db 中的人工正向编辑会话数（只读安全检查）。"""
        if feedback_db_path is None or not Path(feedback_db_path).exists():
            return {"sessions": 0, "accepted_edits": 0}
        try:
            from backend.feedback import EditStore
            store = EditStore(str(feedback_db_path))
            try:
                sessions = store.list_edit_sessions()
                events = store.list_events()
                accepted = sum(1 for e in events if e.get("accepted"))
                return {"sessions": len(sessions), "accepted_edits": accepted}
            finally:
                store.close()
        except Exception:
            return {"sessions": 0, "accepted_edits": 0}
