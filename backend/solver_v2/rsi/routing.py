"""
W5.2 全局冠军路由：把 6 个训练场景合并为 3 个路由组，生产默认使用单个全局冠军。

用途：
- `RSI_ROUTING_MODE=global`（默认）时，生产/北极星请求统一解析到 `global_champion`；
  仅在缺少全局冠军时回退到各场景专家（向后兼容）；
- 允许 `data/rsi/routing_overrides.json` 按合并组覆盖 **≤3 个** SearchHyperParams 关键项；
- 训练侧仍保留 MAP-Elites 六场景档案作为多样性与回滚来源，不参与生产路由。

输入/输出：
- 输入：archive、niche、data_dir、可选 mode
- 输出：解析后的 SolverGenome（含可选覆盖）

被谁调用：
- backend/solver_v2/rsi/facade.py、scripts/rsi_set_global_champion.py、测试
"""
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Optional

from backend.solver_v2.rsi.archive import MAPElitesArchive
from backend.solver_v2.rsi.constitution import FitnessScore
from backend.solver_v2.rsi.genome import SolverGenome
from backend.solver_v2.rsi.registry import BUILTIN_OPERATOR_IDS

# 6 个训练场景 → 3 个合并路由组（方案 W5.2）
MERGED_GROUPS: Dict[str, tuple] = {
    "standard_mixed": ("general_standard", "high_hetero_mixed"),
    "fragile_door": ("fragile_top_cap", "door_thin_seal"),
    "dense_multi": ("dense_thin_panel", "multistop_lifo"),
}
NICHE_TO_GROUP: Dict[str, str] = {
    niche: group for group, niches in MERGED_GROUPS.items() for niche in niches
}
# 只允许覆盖 ≤3 个关键项，避免把路由变成第二套进化系统
ALLOWED_OVERRIDE_KEYS = ("beam_widths", "rollout_max_steps", "lns_iters")


def routing_mode(mode: Optional[str] = None) -> str:
    """当前路由模式：global（默认）或 experts（旧口径，可 env 回滚）。"""
    value = str(mode or os.environ.get("RSI_ROUTING_MODE") or "global").strip().lower()
    return value if value in ("global", "experts") else "global"


def _load_overrides(data_dir: Any) -> Dict[str, Any]:
    try:
        payload = json.loads((Path(data_dir) / "routing_overrides.json").read_text(encoding="utf-8"))
        groups = payload.get("groups") or {}
        return groups if isinstance(groups, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _apply_overrides(genome: SolverGenome, group: Optional[str], data_dir: Any) -> SolverGenome:
    if not group:
        return genome
    raw = _load_overrides(data_dir).get(group) or {}
    if not isinstance(raw, dict):
        return genome
    allowed = {k: v for k, v in raw.items() if k in ALLOWED_OVERRIDE_KEYS[:3]}
    if not allowed:
        return genome
    if "beam_widths" in allowed and isinstance(allowed["beam_widths"], (list, tuple)):
        allowed["beam_widths"] = tuple(int(x) for x in allowed["beam_widths"])
    try:
        return replace(genome, search=replace(genome.search, **allowed))
    except TypeError:
        return genome


# 兜底挑选通用精英时的场景优先级（严禁跨不同考卷硬比 fitness 分数）
_FALLBACK_NICHE_ORDER: tuple = (
    "general_standard",
    "fragile_top_cap",
    "door_thin_seal",
    "multistop_lifo",
    "dense_thin_panel",
    "high_hetero_mixed",
)


def is_healthy_global_candidate(genome: SolverGenome, *, strict_penalty: bool = True) -> bool:
    """判定基因组是否满足通用全局冠军的健康结构约束。"""
    if not (genome.search.enable_composite and genome.search.enable_floor_first):
        return False
    if int(genome.search.lns_iters) < 8:
        return False
    if strict_penalty and float(genome.weights.top_cap_floor_penalty) < 16.0:
        return False
    return True


def _best_elite(archive: MAPElitesArchive) -> Optional[SolverGenome]:
    """global_champion 缺失时的安全回退：严禁跨不同考卷硬比分数，按健康度与通用优先级选取。"""
    elites = archive.get_active_state().get("elites") or {}
    parsed: list[tuple[str, SolverGenome, Optional[FitnessScore]]] = []
    ordered_niches = list(_FALLBACK_NICHE_ORDER) + [n for n in elites if n not in _FALLBACK_NICHE_ORDER]
    for niche in ordered_niches:
        entry = elites.get(niche) or {}
        g_dict = entry.get("genome")
        if not g_dict:
            continue
        try:
            genome = SolverGenome.from_dict(g_dict)
        except Exception:  # noqa: BLE001 - 坏档案不影响回退
            continue
        u_fit = None
        if entry.get("unified_fitness"):
            try:
                u_fit = FitnessScore.from_dict(entry["unified_fitness"])
            except Exception:  # noqa: BLE001
                u_fit = None
        parsed.append((niche, genome, u_fit))
    if not parsed:
        return None
    # 若存在同考卷统一评估分（unified_fitness），仅在健康候选中按同考卷分择优
    healthy_strict = [(n, g, uf) for n, g, uf in parsed if is_healthy_global_candidate(g, strict_penalty=True)]
    healthy_struct = [(n, g, uf) for n, g, uf in parsed if is_healthy_global_candidate(g, strict_penalty=False)]
    pool = healthy_strict or healthy_struct or parsed
    with_unified = [(uf.sort_key(), g) for _, g, uf in pool if uf is not None]
    if with_unified:
        return max(with_unified, key=lambda item: item[0])[1]
    return pool[0][1]


def resolve_genome(archive: MAPElitesArchive, niche: str, *, mode: Optional[str] = None,
                   data_dir: Any = None) -> SolverGenome:
    """按路由模式解析基因组；global 缺省时安全回退到该场景专家。"""
    if routing_mode(mode) == "experts":
        return archive.get_genome_for_niche(niche)
    state = archive.get_active_state()
    g_dict = state.get("global_champion")
    genome = SolverGenome.from_dict(g_dict) if g_dict else _best_elite(archive)
    if genome is None:
        return archive.get_genome_for_niche(niche)
    base_dir = data_dir if data_dir is not None else getattr(archive, "data_dir", None)
    return _apply_overrides(genome, NICHE_TO_GROUP.get(niche), base_dir)


def merge_group(niche: str) -> str:
    return NICHE_TO_GROUP.get(niche, "standard_mixed")


def check_snapshot_assets(data_dir: Any, snapshot_id: str) -> Dict[str, Any]:
    """校验历史快照引用的本地算子与模型文件是否完整，避免误回滚缺资产快照。"""
    base = Path(data_dir)
    snap_path = base / "snapshots" / f"{snapshot_id}.json"
    if not snap_path.exists():
        return {"assets_complete": False, "missing_assets": [f"snapshot:{snapshot_id}.json"]}
    try:
        payload = json.loads(snap_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"assets_complete": False, "missing_assets": [f"snapshot_corrupt:{snapshot_id}.json"]}

    genomes = [
        entry.get("genome")
        for entry in (payload.get("elites") or {}).values()
        if isinstance(entry, dict) and entry.get("genome")
    ]
    if isinstance(payload.get("global_champion"), dict):
        genomes.append(payload["global_champion"])

    missing: set[str] = set()
    for g in genomes:
        ops = g.get("operators") or {}
        for field_name, op_type in (("block_op_id", "block"), ("scorer_op_id", "scorer"), ("lns_op_id", "lns")):
            op_id = ops.get(field_name)
            if op_id and op_id != BUILTIN_OPERATOR_IDS[op_type]:
                if not (base / "operators" / op_type / f"{op_id}.py").exists():
                    missing.add(f"{op_type}:{op_id}")
        policy_id = ops.get("policy_id")
        if policy_id:
            if not (base / "models" / f"{policy_id}.json").exists() or not (base / "models" / f"{policy_id}.npz").exists():
                missing.add(f"policy:{policy_id}")
        pruner_id = ops.get("value_pruner_id")
        if pruner_id and not (base / "models" / f"{pruner_id}.json").exists():
            missing.add(f"pruner:{pruner_id}")

    ordered = sorted(missing)
    return {"assets_complete": len(ordered) == 0, "missing_assets": ordered}
