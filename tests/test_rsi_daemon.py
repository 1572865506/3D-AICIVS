"""P1 7×24 daemon：心跳/断点续跑/加权轮转/优雅停止测试（重活全部打桩以保持秒级）。"""
from pathlib import Path

from backend.solver_v2.rsi import daemon as daemon_mod
from backend.solver_v2.rsi.daemon import RSIDaemon, read_daemon_status
from backend.solver_v2.rsi.genome import NICHES
from backend.solver_v2.rsi.gp_evolver import GPEvolver
from backend.solver_v2.rsi.offline_config import OfflineConfig
from backend.solver_v2.rsi.tuner import HyperParamTuner


def _make_daemon(tmp_path: Path) -> RSIDaemon:
    cfg = OfflineConfig(workers=1, data_dir=tmp_path, max_steps=1500, budget_s=1.0)
    return RSIDaemon(cfg, audit_every_cycles=50)


def test_daemon_cycle_heartbeat_and_resume(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(daemon_mod, "mine_adversarial_cases",
                        lambda *a, **k: {"evaluated": 0, "mined_hard_cases": 0})
    monkeypatch.setattr(HyperParamTuner, "tune_niche_cmaes",
                        lambda self, niche, **k: {"niche": niche, "promotions": ["snap_x"], "history": []})
    monkeypatch.setattr(GPEvolver, "evolve",
                        lambda self, niche, **k: {"niche": niche, "promotion": {"promoted": True}, "history": []})

    d = _make_daemon(tmp_path)
    monkeypatch.setattr(d, "_selfplay", lambda niche, cycle=None: {"skipped": True})
    report = d.run_cycle(mine_count=1)
    assert report["cycle"] == 1 and report["niche"] in NICHES
    state = read_daemon_status(tmp_path)["state"]
    assert state["cycle"] == 1
    assert state["per_niche"][report["niche"]]["cmaes_promotions"] == 1
    assert state["per_niche"][report["niche"]]["gp_promotions"] == 1

    resumed = _make_daemon(tmp_path)
    assert resumed.state["cycle"] == 1
    assert resumed.run_cycle()["cycle"] == 2


def test_daemon_weighted_rotation_is_deterministic(tmp_path: Path):
    d = _make_daemon(tmp_path)
    for idx, niche in enumerate(NICHES):
        d.state["per_niche"][niche]["gap"] = float(idx + 1) * 5.0
        d.state["per_niche"][niche]["last_cycle"] = 0
    d2 = _make_daemon(tmp_path)
    for idx, niche in enumerate(NICHES):
        d2.state["per_niche"][niche]["gap"] = float(idx + 1) * 5.0
        d2.state["per_niche"][niche]["last_cycle"] = 0
    picks_a = [d.pick_niche(c) for c in range(1, 31)]
    picks_b = [d2.pick_niche(c) for c in range(1, 31)]
    assert picks_a == picks_b
    assert set(picks_a) <= set(NICHES)
    # 差距最大的场景应获得更多轮转机会
    assert picks_a.count(NICHES[-1]) >= picks_a.count(NICHES[0])


def test_daemon_stop_flag_breaks_loop(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(daemon_mod, "mine_adversarial_cases",
                        lambda *a, **k: {"evaluated": 0, "mined_hard_cases": 0})
    monkeypatch.setattr(HyperParamTuner, "tune_niche_cmaes",
                        lambda self, niche, **k: {"niche": niche, "promotions": [], "history": []})
    monkeypatch.setattr(GPEvolver, "evolve",
                        lambda self, niche, **k: {"niche": niche, "promotion": None, "history": []})
    d = _make_daemon(tmp_path)
    monkeypatch.setattr(d, "_selfplay", lambda niche, cycle=None: None)
    flag = tmp_path / "daemon" / "stop.flag"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text("stop", encoding="utf-8")
    res = d.run(cycles=3, sleep_s=0.01)
    assert res["cycles_run"] == 0
    assert res["status"] == "stopped"
