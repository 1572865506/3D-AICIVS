"""Actor-Learner 异步解耦：pending_models 验收队列与 GPU learner 状态机测试。"""
import hashlib
import json
from pathlib import Path

from backend.solver_v2.rsi import pending_accept
from backend.solver_v2.rsi.registry import OperatorRegistry

import scripts.rsi_gpu_learner as gpu_learner


class _FakeDistiller:
    """替身：只验证队列/晋升编排，不跑真实三道门禁求解。"""

    calls = []
    result = {"model_id": "m1", "promoted_niches": ["general_standard"], "details": {}}
    boom = False

    def __init__(self, archive, registry, ledger, *, data_dir=None):
        self.data_dir = data_dir
        type(self).calls.append(("init", str(data_dir)))

    def evaluate_and_promote_pruner(self, model_id, *, niches=(), max_steps=0,
                                    bind_field="value_pruner_id", **_kw):
        if type(self).boom:
            raise RuntimeError("gate exploded")
        type(self).calls.append(("gate", model_id, tuple(niches), bind_field, max_steps))
        return dict(type(self).result)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pend(tmp_path: Path, model_id: str = "m1", *, sha_ok: bool = True,
          acc: float = 0.5, mae: float = 10.0) -> Path:
    models = tmp_path / "models"
    models.mkdir(parents=True, exist_ok=True)
    npz = models / f"{model_id}.npz"
    npz.write_bytes(b"fake-weights")
    pending = tmp_path / "pending_models"
    pending.mkdir(parents=True, exist_ok=True)
    payload = {
        "model_id": model_id, "npz_path": str(npz),
        "npz_sha256": _sha(npz) if sha_ok else "0" * 64,
        "metrics": {"policy_acc": acc, "value_mae": mae},
        "niches": ["general_standard"],
    }
    path = pending / f"{model_id}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _ctx(tmp_path: Path):
    registry = OperatorRegistry(data_dir=tmp_path)
    return object(), registry, object()  # archive / registry / ledger 仅透传


def test_accept_pending_models_promotes_and_archives(tmp_path, monkeypatch):
    monkeypatch.setattr(pending_accept, "ValueDistiller", _FakeDistiller)
    _FakeDistiller.calls = []
    _FakeDistiller.result = {"model_id": "m1", "promoted_niches": ["general_standard"], "details": {}}
    _FakeDistiller.boom = False
    path = _pend(tmp_path)
    report = pending_accept.accept_pending_models(*_ctx(tmp_path), niches=("general_standard",),
                                                  max_steps=8000, limit=1)
    assert report["checked"] == 1
    assert report["promoted"] == [{"model_id": "m1", "niches": ["general_standard"]}]
    assert not path.exists()
    assert (tmp_path / "pending_models" / "_done" / "gated_m1.json").exists()
    gated = json.loads((tmp_path / "reports" / "last_gated_model.json").read_text())
    assert gated["model_id"] == "m1" and gated["promoted_niches"] == ["general_standard"]
    gate_calls = [c for c in _FakeDistiller.calls if c[0] == "gate"]
    assert gate_calls and gate_calls[0][3] == "policy_id"  # 必须走策略先验门禁绑定


def test_accept_pending_models_rejects_bad_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(pending_accept, "ValueDistiller", _FakeDistiller)
    _FakeDistiller.calls = []
    path = _pend(tmp_path, model_id="m2", sha_ok=False)
    report = pending_accept.accept_pending_models(*_ctx(tmp_path), niches=("general_standard",))
    assert report["errors"][0]["error"] == "MODEL_HASH_MISMATCH"
    assert not path.exists()
    assert (tmp_path / "pending_models" / "_done" / "bad_model_m2.json").exists()
    assert [c for c in _FakeDistiller.calls if c[0] == "gate"] == []


def test_accept_pending_models_skips_no_gain(tmp_path, monkeypatch):
    monkeypatch.setattr(pending_accept, "ValueDistiller", _FakeDistiller)
    _FakeDistiller.calls = []
    reports = tmp_path / "reports"
    reports.mkdir(parents=True)
    (reports / "last_gated_model.json").write_text(
        json.dumps({"model_id": "m0", "policy_acc": 0.60, "value_mae": 5.0}), encoding="utf-8")
    path = _pend(tmp_path, model_id="m3", acc=0.55, mae=6.0)
    report = pending_accept.accept_pending_models(*_ctx(tmp_path), niches=("general_standard",))
    assert report["skipped"] == [{"model_id": "m3", "reason": "NO_MODEL_GAIN"}]
    assert not path.exists()
    assert [c for c in _FakeDistiller.calls if c[0] == "gate"] == []


def test_accept_pending_models_retries_on_gate_exception(tmp_path, monkeypatch):
    monkeypatch.setattr(pending_accept, "ValueDistiller", _FakeDistiller)
    _FakeDistiller.boom = True
    try:
        path = _pend(tmp_path, model_id="m4")
        report = pending_accept.accept_pending_models(*_ctx(tmp_path), niches=("general_standard",))
        assert report["errors"] and "gate exploded" in report["errors"][0]["error"]
        assert path.exists(), "评测异常必须保留队列，等待下一周期重试"
    finally:
        _FakeDistiller.boom = False


def test_gpu_learner_state_machine_and_atomic_write(tmp_path):
    assert gpu_learner._improved({}, 0.4, 10.0) is True
    assert gpu_learner._improved({"best": {"policy_acc": 0.4, "value_mae": 9.0}}, 0.41, 9.0) is True
    assert gpu_learner._improved({"best": {"policy_acc": 0.4, "value_mae": 9.0}}, 0.39, 9.5) is False

    target = tmp_path / "reports" / "state.json"
    gpu_learner._atomic_write_json(target, {"a": 1})
    assert json.loads(target.read_text()) == {"a": 1}
    assert not (target.parent / "state.json.tmp").exists()

    gen = tmp_path / "selfplay" / "gen_0001" / "general_standard"
    gen.mkdir(parents=True)
    (gen / "case1.npz").write_bytes(b"x")
    assert gpu_learner._count_shards(tmp_path / "selfplay") == 1
    assert gpu_learner._collect_niches(tmp_path / "selfplay") == ["general_standard"]


def test_accept_pending_models_skips_below_quality_floor(tmp_path, monkeypatch):
    """policy_acc 低于准入下限的模型不应浪费六场景门禁算力。"""
    monkeypatch.setattr(pending_accept, "ValueDistiller", _FakeDistiller)
    _FakeDistiller.calls = []
    path = _pend(tmp_path, model_id="m5", acc=0.10, mae=9.0)
    report = pending_accept.accept_pending_models(*_ctx(tmp_path), niches=("general_standard",))
    assert report["skipped"] == [{"model_id": "m5", "reason": "BELOW_QUALITY_FLOOR",
                                  "policy_acc": 0.10}]
    assert not path.exists()
    assert (tmp_path / "pending_models" / "_done" / "low_quality_m5.json").exists()
    assert [c for c in _FakeDistiller.calls if c[0] == "gate"] == []


def test_accept_pending_models_skips_when_frozen(tmp_path, monkeypatch):
    """W0 冻结期：pending 模型直接归档，不再跑六场景门禁。"""
    monkeypatch.setattr(pending_accept, "ValueDistiller", _FakeDistiller)
    _FakeDistiller.calls = []
    monkeypatch.setenv("RSI_PROMOTION_FREEZE", "1")
    path = _pend(tmp_path, model_id="m6", acc=0.60, mae=1.0)
    report = pending_accept.accept_pending_models(*_ctx(tmp_path), niches=("general_standard",))
    assert report["skipped"] == [{"model_id": "m6", "reason": "PROMOTION_FROZEN"}]
    assert not path.exists()
    assert (tmp_path / "pending_models" / "_done" / "frozen_m6.json").exists()
    assert [c for c in _FakeDistiller.calls if c[0] == "gate"] == []
