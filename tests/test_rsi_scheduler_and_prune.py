"""
T5 / T8 / T9 验收测试：阶段冷却、模型进步筛选、权重清理。

全部使用 tmp_path 隔离，不触碰生产 data/rsi。
"""
import json
from pathlib import Path

from backend.solver_v2.rsi import scheduler_stats
from backend.solver_v2.rsi.ledger import RSILedger
from backend.solver_v2.rsi.selfplay_loop import _load_prev_gated, _model_improved, _prune_old_models


def _ledger(tmp_path: Path) -> RSILedger:
    return RSILedger(tmp_path / "ledger.db")


def _record(ledger, niche="door_thin_seal", mutation="distill", promoted=False, delta=0.0):
    ledger.record_generation({
        "gen_uid": f"g{ledger.count_true_promotions()}-{delta}-{promoted}", "niche": niche,
        "mutation_type": mutation, "op_type": "policy", "op_id": "m",
        "promoted": promoted, "reject_reason": "" if promoted else "NO_DEV_IMPROVEMENT",
        "dev_util": 79.0, "val_util": 70.0, "frozen_util": 71.0, "gap_to_ub": 21.0,
        "rigid_pct": 95.0, "delta_util": delta, "diff_summary": "t", "metrics": {},
    })


def test_should_skip_phase_after_zero_promotions(tmp_path: Path):
    scheduler_stats.reset_cooldowns()
    ledger = _ledger(tmp_path)
    for _ in range(20):
        _record(ledger)
    assert scheduler_stats.should_skip_phase(ledger, "door_thin_seal", "distill") is True


def test_should_not_skip_after_new_promotion(tmp_path: Path):
    scheduler_stats.reset_cooldowns()
    ledger = _ledger(tmp_path)
    for _ in range(20):
        _record(ledger)
    _record(ledger, promoted=True, delta=0.4)
    assert scheduler_stats.should_skip_phase(ledger, "door_thin_seal", "distill") is False


def test_niche_progress_factor(tmp_path: Path):
    ledger = _ledger(tmp_path)
    for _ in range(5):
        _record(ledger, niche="general_standard")
    assert scheduler_stats.niche_progress_factor(ledger, "general_standard") == 0.3


def test_model_improved_rules():
    assert _model_improved({}, None, None) is True
    prev = {"policy_acc": 0.30, "value_mae": 12.0}
    assert _model_improved(prev, 0.31, 12.0) is True
    assert _model_improved(prev, 0.30, 11.0) is True
    assert _model_improved(prev, 0.29, 12.5) is False


def test_load_prev_gated_tolerates_missing(tmp_path: Path):
    assert _load_prev_gated(tmp_path / "nope.json") == {}


def _make_model(models_dir: Path, name: str, mtime: float) -> Path:
    models_dir.mkdir(parents=True, exist_ok=True)
    npz = models_dir / f"{name}.npz"
    js = models_dir / f"{name}.json"
    npz.write_bytes(b"x")
    js.write_text("{}", encoding="utf-8")
    import os
    os.utime(npz, (mtime, mtime))
    os.utime(js, (mtime, mtime))
    return npz


def test_prune_old_models_keeps_keep_plus_protected(tmp_path: Path):
    """T9：保留最近 keep 份 + 被激活/最近快照引用的模型，其余进 _trash。"""
    data_dir = tmp_path
    models_dir = data_dir / "models"
    snaps = data_dir / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)
    import time
    base = time.time() - 1000.0  # 近期时间戳，避免被 3 天清理规则立即删除
    names = [f"pv_net_v3_20260101_{i:06d}" for i in range(100)]
    for i, name in enumerate(names):
        _make_model(models_dir, name, base + i)
    protected = [names[0], names[1], names[2]]
    state = {"elites": {}}
    for i, name in enumerate(protected):
        state["elites"][f"n{i}"] = {"genome": {"operators": {"policy_id": name}}}
    (data_dir / "active_champion.json").write_text(json.dumps(state), encoding="utf-8")
    _prune_old_models(models_dir, keep=20)
    remaining = {p.stem for p in models_dir.glob("pv_net_v3_*.npz")}
    assert len(remaining) == 20 + 3
    for name in protected:
        assert name in remaining
    assert any((models_dir / "_trash").glob("*.npz"))
