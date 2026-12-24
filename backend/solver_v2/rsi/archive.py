"""
MAP-Elites 6 大场景特种兵冠军库与 1 秒原子快照时间机（Archive & Snapshot Rollback）。

用途：
- 维护 6 大货单场景各自当前最强冠军基因组（SolverGenome）与适应度指标；
- 每次晋升自动保存不可变快照文件，原子切换 active_champion.json 指针；
- 支持毫秒级按 mtime 缓存加载激活战队与 1 秒热回滚至任意历史快照。

输入/输出：
- 输入：niche, SolverGenome, FitnessScore, snapshot_id
- 输出：激活战队状态字典、各场景冠军基因组、回滚结果

被谁调用：
- backend/solver_v2/rsi/facade.py、tuner.py、evolver.py、
  scripts/rsi_cli.py、backend/api/rsi_admin_api.py
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

from backend.solver_v2.rsi.constitution import FitnessScore
from backend.solver_v2.rsi.genome import NICHES, SolverGenome, build_seed_genomes
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.registry import DEFAULT_RSI_DATA_DIR


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class MAPElitesArchive:
    """6 大场景特种兵精英档案馆 + 快照时间机。"""

    def __init__(
        self,
        data_dir: Optional[Path] = None,
        ledger: Optional[RSILedger] = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else DEFAULT_RSI_DATA_DIR
        self.snapshots_dir = self.data_dir / "snapshots"
        self.active_path = self.data_dir / "active_champion.json"
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.ledger = ledger or RSILedger(self.data_dir / "rsi_ledger.db")
        self._cache_mtime: Optional[float] = None
        self._cache_state: Optional[Dict[str, Any]] = None
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self.active_path.exists():
            return
        seeds = build_seed_genomes()
        elites: Dict[str, Any] = {}
        for niche, genome in seeds.items():
            elites[niche] = {
                "genome": genome.to_dict(),
                "fitness": None,
                "legacy_baseline_util": None,
                "updated_at": _utc_now(),
            }
        snap_id = "snap_gen0_seed"
        payload = {
            "active_snapshot_id": snap_id,
            "generation_num": 0,
            "trigger_niche": "all",
            "summary": "Gen-0 6大场景特种兵初始种子战队",
            "updated_at": _utc_now(),
            "elites": elites,
        }
        _atomic_write_json(self.snapshots_dir / f"{snap_id}.json", payload)
        _atomic_write_json(self.active_path, payload)
        self.ledger.save_snapshot_meta(snap_id, 0, "all", payload["summary"], 0.0, 0.0, payload)

    def get_active_state(self) -> Dict[str, Any]:
        """按文件 mtime 缓存读取当前激活战队状态（回滚后毫秒级立即刷新）。"""
        self._ensure_initialized()
        mtime = self.active_path.stat().st_mtime
        if self._cache_state is not None and self._cache_mtime == mtime:
            return self._cache_state
        data = json.loads(self.active_path.read_text(encoding="utf-8"))
        self._cache_mtime = mtime
        self._cache_state = data
        return data

    def get_genome_for_niche(self, niche: str) -> SolverGenome:
        """获取指定场景当前的冠军 SolverGenome；未知场景回退 general_standard。"""
        state = self.get_active_state()
        elites = state.get("elites") or {}
        key = niche if niche in elites else "general_standard"
        entry = elites.get(key) or {}
        g_dict = entry.get("genome")
        if g_dict:
            return SolverGenome.from_dict(g_dict)
        return build_seed_genomes()[key if key in NICHES else "general_standard"]

    def get_elite_record(self, niche: str) -> Dict[str, Any]:
        state = self.get_active_state()
        return dict((state.get("elites") or {}).get(niche) or {})

    @staticmethod
    def _aggregate_avg_metrics(elites: Dict[str, Any]) -> tuple[float, float]:
        utils, gaps = [], []
        for entry in elites.values():
            fit = entry.get("fitness") or {}
            if fit.get("case_count", 0) > 0:
                utils.append(float(fit.get("avg_utilization_pct", 0.0)))
                gaps.append(float(fit.get("avg_gap_to_ub_pct", 0.0)))
        if not utils:
            return 0.0, 0.0
        return round(sum(utils) / len(utils), 4), round(sum(gaps) / len(gaps), 4)

    def update_baseline_metrics(
        self,
        niche: str,
        fitness: FitnessScore,
        legacy_util: Optional[float] = None,
    ) -> None:
        """在不递增代数的情况下补全某个场景的基线实测战力分与守门员对照值。"""
        state = json.loads(json.dumps(self.get_active_state()))
        elites = state.setdefault("elites", {})
        entry = elites.setdefault(niche, {"genome": build_seed_genomes()[niche].to_dict()})
        entry["fitness"] = fitness.to_dict()
        if legacy_util is not None:
            entry["legacy_baseline_util"] = round(float(legacy_util), 4)
        entry["updated_at"] = _utc_now()
        _atomic_write_json(self.active_path, state)
        snap_id = state.get("active_snapshot_id") or "snap_gen0_seed"
        snap_file = self.snapshots_dir / f"{snap_id}.json"
        if snap_file.exists():
            _atomic_write_json(snap_file, state)
        avg_u, avg_g = self._aggregate_avg_metrics(elites)
        self.ledger.save_snapshot_meta(
            snap_id,
            int(state.get("generation_num", 0)),
            str(state.get("trigger_niche") or "all"),
            str(state.get("summary") or ""),
            avg_u,
            avg_g,
            state,
        )
        self._cache_state = None

    def promote_elite(
        self,
        niche: str,
        genome: SolverGenome,
        fitness: FitnessScore,
        *,
        mutation_type: str,
        diff_summary: str,
        op_type: Optional[str] = None,
        legacy_util: Optional[float] = None,
        frozen_util: Optional[float] = None,
        val_util: Optional[float] = None,
        op_id: Optional[str] = None,
        base_fitness: Optional[FitnessScore] = None,
        extra_metrics: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """晋升新冠军基因组，生成不可变快照并原子切换 active_champion.json。

        base_fitness：当场重测的基线（而不是上一版快照的 fitness），保证 delta 口径一致（P2/T4）；
        op_id：显式指定账本 op_id（distill 应记录 model_id，而不是 scorer_op_id）；
        extra_metrics：门禁明细（gate/val/frozen），写进 metrics_json 便于审计；
        RSI_PROMOTION_FREEZE=1 时只记「PROMOTION_FROZEN」账本、不切冠军并返回 None（W0 冻结期）。
        """
        if str(os.environ.get("RSI_PROMOTION_FREEZE") or "0").strip().lower() in ("1", "true", "yes", "on"):
            return self._record_frozen_candidate(
                niche, genome, fitness, mutation_type=mutation_type, diff_summary=diff_summary,
                op_type=op_type, val_util=val_util, frozen_util=frozen_util, op_id=op_id,
                base_fitness=base_fitness, extra_metrics=extra_metrics,
            )
        state = json.loads(json.dumps(self.get_active_state()))
        prev_entry = (state.get("elites") or {}).get(niche) or {}
        prev_fit = prev_entry.get("fitness") or {}
        prev_util = float(prev_fit.get("avg_utilization_pct", fitness.avg_utilization_pct))
        new_gen_num = int(state.get("generation_num", 0)) + 1
        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        snap_id = f"snap_gen{new_gen_num}_{niche[:6]}_{ts_tag}"

        promoted_genome = SolverGenome(
            genome_id=genome.genome_id,
            niche=niche,
            generation=new_gen_num,
            parent_id=genome.parent_id or (prev_entry.get("genome") or {}).get("genome_id"),
            weights=genome.weights,
            search=genome.search,
            operators=genome.operators,
            notes=genome.notes or diff_summary,
        )
        elites = state.setdefault("elites", {})
        elites[niche] = {
            "genome": promoted_genome.to_dict(),
            "fitness": fitness.to_dict(),
            "legacy_baseline_util": (
                round(float(legacy_util), 4)
                if legacy_util is not None
                else prev_entry.get("legacy_baseline_util")
            ),
            "updated_at": _utc_now(),
        }
        avg_u, avg_g = self._aggregate_avg_metrics(elites)
        summary = f"Gen-{new_gen_num} [{niche}] {diff_summary}"
        new_state = {
            "active_snapshot_id": snap_id,
            "generation_num": new_gen_num,
            "trigger_niche": niche,
            "summary": summary,
            "updated_at": _utc_now(),
            "elites": elites,
        }
        if state.get("global_champion"):
            new_state["global_champion"] = state["global_champion"]
        _atomic_write_json(self.snapshots_dir / f"{snap_id}.json", new_state)
        _atomic_write_json(self.active_path, new_state)
        self.ledger.save_snapshot_meta(snap_id, new_gen_num, niche, summary, avg_u, avg_g, new_state)
        resolved_op_type = op_type or ("scorer" if mutation_type == "code" else "params")
        if op_id is None:
            op_id = (
                getattr(promoted_genome.operators, f"{resolved_op_type}_op_id", None)
                if mutation_type == "code" else promoted_genome.operators.scorer_op_id
            )
        base_fit = base_fitness
        base_util = float(base_fit.avg_utilization_pct) if base_fit is not None else prev_util
        base_gap = float(base_fit.avg_gap_to_ub_pct) if base_fit is not None else float(prev_fit.get("avg_gap_to_ub_pct", 0.0))
        base_rigid = float(base_fit.avg_rigid_fulfillment_pct) if base_fit is not None else float(prev_fit.get("avg_rigid_fulfillment_pct", 0.0))
        metrics = dict(fitness.to_dict())
        metrics.update({
            "delta_gap": round(fitness.avg_gap_to_ub_pct - base_gap, 4),
            "delta_rigid": round(fitness.avg_rigid_fulfillment_pct - base_rigid, 4),
            "base_util": round(base_util, 4),
        })
        if extra_metrics:
            metrics.update(extra_metrics)
        self.ledger.record_generation({
            "gen_uid": snap_id,
            "niche": niche,
            "mutation_type": mutation_type,
            "parent_genome_id": promoted_genome.parent_id,
            "candidate_genome_id": promoted_genome.genome_id,
            "op_type": resolved_op_type,
            "op_id": op_id,
            "promoted": True,
            "reject_reason": "",
            "dev_util": fitness.avg_utilization_pct,
            "val_util": float(val_util if val_util is not None else fitness.avg_utilization_pct),
            "frozen_util": float(frozen_util if frozen_util is not None else fitness.avg_utilization_pct),
            "gap_to_ub": fitness.avg_gap_to_ub_pct,
            "rigid_pct": fitness.avg_rigid_fulfillment_pct,
            "delta_util": round(fitness.avg_utilization_pct - base_util, 4),
            "diff_summary": diff_summary,
            "metrics": metrics,
        })
        self._cache_state = None
        return snap_id

    def _record_frozen_candidate(
        self,
        niche: str,
        genome: SolverGenome,
        fitness: FitnessScore,
        *,
        mutation_type: str,
        diff_summary: str,
        op_type: Optional[str] = None,
        val_util: Optional[float] = None,
        frozen_util: Optional[float] = None,
        op_id: Optional[str] = None,
        base_fitness: Optional[FitnessScore] = None,
        extra_metrics: Optional[Dict[str, Any]] = None,
    ) -> None:
        """冻结期：只把候选完整指标写入账本（promoted=0 / PROMOTION_FROZEN），不切冠军。"""
        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
        resolved_op_type = op_type or ("scorer" if mutation_type == "code" else "params")
        resolved_op_id = op_id or (
            getattr(genome.operators, f"{resolved_op_type}_op_id", None)
            if mutation_type == "code" else genome.operators.scorer_op_id
        )
        base_util = float(base_fitness.avg_utilization_pct) if base_fitness is not None else float(fitness.avg_utilization_pct)
        metrics = dict(fitness.to_dict())
        metrics["frozen"] = True
        metrics["base_util"] = round(base_util, 4)
        if extra_metrics:
            metrics.update(extra_metrics)
        self.ledger.record_generation({
            "gen_uid": f"frozen_{niche[:6]}_{ts_tag}",
            "niche": niche,
            "mutation_type": mutation_type,
            "parent_genome_id": genome.parent_id,
            "candidate_genome_id": genome.genome_id,
            "op_type": resolved_op_type,
            "op_id": resolved_op_id,
            "promoted": False,
            "reject_reason": "PROMOTION_FROZEN",
            "dev_util": fitness.avg_utilization_pct,
            "val_util": float(val_util if val_util is not None else fitness.avg_utilization_pct),
            "frozen_util": float(frozen_util if frozen_util is not None else fitness.avg_utilization_pct),
            "gap_to_ub": fitness.avg_gap_to_ub_pct,
            "rigid_pct": fitness.avg_rigid_fulfillment_pct,
            "delta_util": round(fitness.avg_utilization_pct - base_util, 4),
            "diff_summary": diff_summary,
            "metrics": metrics,
        })
        return None

    def write_state_snapshot(self, state: Dict[str, Any], snap_id: str, summary: str) -> str:
        """写入快照并切换激活指针（用于 rebaseline 这类"只更新度量、不换基因组"的写回）。"""
        payload = dict(state)
        payload["active_snapshot_id"] = snap_id
        payload["summary"] = summary
        payload["updated_at"] = _utc_now()
        _atomic_write_json(self.snapshots_dir / f"{snap_id}.json", payload)
        _atomic_write_json(self.active_path, payload)
        self._cache_state = None
        return snap_id

    def rollback(self, snapshot_id: str) -> Dict[str, Any]:
        """1 秒原子回滚激活战队指针至指定历史快照。"""
        snap_file = self.snapshots_dir / f"{snapshot_id}.json"
        if not snap_file.exists():
            raise FileNotFoundError(f"快照不存在: {snapshot_id}")
        payload = json.loads(snap_file.read_text(encoding="utf-8"))
        payload["active_snapshot_id"] = snapshot_id
        payload["updated_at"] = _utc_now()
        _atomic_write_json(self.active_path, payload)
        self._cache_state = None
        return {
            "active_snapshot_id": snapshot_id,
            "generation_num": int(payload.get("generation_num", 0)),
            "summary": payload.get("summary") or "",
        }
