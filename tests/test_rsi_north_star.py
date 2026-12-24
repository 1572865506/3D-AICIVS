"""W2 北极星：题集构造/统计汇总/管理端最新报告路由。"""
import json
from pathlib import Path

from scripts.rsi_north_star import _build_cases, _rigid_pct, _summarize


def _row(group, profile="p1", niche="general_standard", util=70.0, gap=20.0, rigid=99.0,
         valid=True, hard=0, zero=False, case_id="c0"):
    return {"group": group, "budget": "train", "profile": profile, "niche": niche,
            "case_id": case_id, "util": util, "gap": gap, "rigid": rigid,
            "valid": valid, "hard": hard, "zero": zero}


def test_build_cases_sizes_and_determinism():
    fixed = _build_cases("2026-12-12", fixed_only=True)
    assert len(fixed) == 180
    full = _build_cases("2026-12-12")
    assert len(full) == 240
    again = _build_cases("2026-12-12")
    assert [c["case_id"] for c in full] == [c["case_id"] for c in again]
    assert [c["case_id"] for c in _build_cases("2026-12-13")] != [c["case_id"] for c in full]


def test_summarize_paired_deltas_and_ci():
    rows = []
    for i in range(10):
        rows.append(_row("champion", util=80.0 + i * 0.1, case_id=f"c{i}"))
        rows.append(_row("seed", util=70.0 + i * 0.1, case_id=f"c{i}"))
        rows.append(_row("legacy", util=60.0 + i * 0.1, case_id=f"c{i}"))
    summary = _summarize(rows)
    block = summary["overall"]["ALL"]
    util = block["vs_seed"]["util"]
    assert abs(util["delta"] - 10.0) < 1e-6
    assert util["wins"] == 10 and util["losses"] == 0
    assert util["ci"][0] > 0
    assert util["p"] < 0.01
    assert block["cases"] == 10
    assert block["champion_invalid"] == 0


def test_rigid_pct_counts_rigid_units_only():
    from types import SimpleNamespace

    skus = [SimpleNamespace(sku_id="A", quantity=SimpleNamespace(required=4, is_elastic=False)),
            SimpleNamespace(sku_id="B", quantity=SimpleNamespace(required=2, is_elastic=True))]
    placements = [SimpleNamespace(sku_id="A"), SimpleNamespace(sku_id="A"),
                  SimpleNamespace(sku_id="B")]
    assert abs(_rigid_pct(placements, skus) - 50.0) < 1e-9


def test_admin_north_star_latest_route(tmp_path: Path):
    from backend.api.rsi_admin_api import handle_rsi_admin

    report_dir = tmp_path / "reports" / "north_star"
    report_dir.mkdir(parents=True)
    payload = {"date": "2026-12-12", "cases": 240, "summary": {}}
    (report_dir / "2026-12-12.json").write_text(json.dumps(payload), encoding="utf-8")

    class _Handler:
        code = None
        body = None

        def _send_json(self, code, body):
            self.code, self.body = code, body

    handler = _Handler()
    consumed = handle_rsi_admin(handler, "GET", ["north_star", "latest"], {},
                                store=None, admin={"id": 1}, locale="zh",
                                data_dir=tmp_path)
    assert consumed is True
    assert handler.code == 200 and handler.body["report"]["date"] == "2026-12-12"


def test_summarize_pairs_by_case_id_with_failures():
    """单侧失败的题不会让配对错位或抛长度不一致。"""
    from scripts.rsi_north_star import _summarize

    rows = []
    for i in range(10):
        rows.append(_row("champion", util=80.0))
        rows.append(_row("seed", util=70.0))
        rows.append(_row("legacy", util=60.0))
    for r in rows:
        r["case_id"] = f"case_{len(rows)}_{id(r)}"
    # 重新按 case 配对：给同一 case 三个组
    rows = []
    for i in range(10):
        for group, util in (("champion", 80.0), ("seed", 70.0), ("legacy", 60.0)):
            row = _row(group, util=util)
            row["case_id"] = f"case_{i}"
            rows.append(row)
    rows = [r for r in rows if not (r["group"] == "seed" and r["case_id"] == "case_3")]
    summary = _summarize(rows)
    block = summary["overall"]["ALL"]
    assert block["cases"] == 9
    assert block["vs_seed"]["util"]["wins"] == 9


def test_load_real_holdout_jsonl(tmp_path):
    from scripts.rsi_north_star import _load_real_holdout
    base = tmp_path / "real_holdout"
    base.mkdir()
    (base / "cases.jsonl").write_text('{"case_id": "r1"}\n{"case_id": "r2"}\n', encoding="utf-8")
    assert [c["case_id"] for c in _load_real_holdout(tmp_path)] == ["r1", "r2"]
    assert _load_real_holdout(tmp_path / "missing") == []


def test_export_real_holdout_from_ledger(tmp_path):
    from backend.solver_v2.rsi.ledger import RSILedger
    from scripts.rsi_export_real_holdout import export

    ledger = RSILedger(tmp_path / "rsi_ledger.db")
    for i in range(2):
        ledger.upsert_hard_case({
            "case_id": f"online_{i}", "niche": "general_standard",
            "source": "online_anonymized", "container_code": "20GP", "sku_count": 2,
            "ub_util_pct": 90.0, "achieved_util_pct": 60.0, "gap_to_ub_pct": 30.0,
            "rigid_pct": 50.0, "binding": "volume",
            "case_data": {"case_id": f"online_{i}", "container": {"code": "20GP"},
                          "manifest": [], "meta": {"source": "online_anonymized"}},
        })
    ledger.close()
    result = export(tmp_path, source="online_anonymized")
    assert result["cases"] == 2
    lines = (tmp_path / "real_holdout" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["meta"]["real_order"] is True


def _metric(delta, ci, p):
    return {"delta": delta, "ci": ci, "wins": 6, "ties": 1, "losses": 3, "p": p}


def _block(cases=10):
    seed = {"util": _metric(2.5, [0.4, 4.8], 0.01),
            "gap": _metric(-2.5, [-4.8, -0.4], 0.01),
            "rigid": _metric(1.2, [0.1, 2.1], 0.02)}
    legacy = {"util": _metric(12.0, [8.0, 16.0], 0.0001),
              "gap": _metric(-12.0, [-16.0, -8.0], 0.0001),
              "rigid": _metric(3.0, [1.0, 5.0], 0.01)}
    return {"cases": cases, "vs_seed": seed, "vs_legacy": legacy,
            "champion_invalid": 0, "champion_hard": 0, "champion_zero": 0}


def test_compact_north_star_view_and_route(tmp_path: Path):
    from backend.api.rsi_admin_api import handle_rsi_admin
    from backend.solver_v2.rsi.north_star_report import build_north_star_view

    report_dir = tmp_path / "reports" / "north_star"
    report_dir.mkdir(parents=True)
    payload = {
        "date": "2026-12-13", "generated_at": "2026-12-13T00:00:00Z",
        "cases": 10, "fixed": 10, "rotating": 0,
        "budgets": {"train_steps": 1000, "prod_steps": 900, "prod_budget_s": 3.0},
        "red_flags": [],
        "summary": {
            "train": {"overall": {"ALL": _block()}, "profiles": {"glass_panel": _block(4)}, "niches": {"dense_thin_panel": _block(6)}},
            "prod": {"overall": {"ALL": _block()}, "profiles": {"glass_panel": _block(4)}, "niches": {"dense_thin_panel": _block(6)}},
        },
        "real_holdout": {"cases": 4, "summary": {"overall": {"ALL": _block(4)}}},
        "rows": [{"case_id": "huge-payload"}],
    }
    (report_dir / "2026-12-13.json").write_text(json.dumps(payload), encoding="utf-8")

    view = build_north_star_view(tmp_path)
    report = view["report"]
    assert report["file"] == "2026-12-13.json"
    assert report["cases"] == 10 and report["fixed"] == 10
    assert "rows" not in report
    assert report["verdict"]["status"] == "win"
    assert report["summary"]["train"]["overall"]["vs_seed"]["util"]["significant"] is True
    assert report["summary"]["train"]["profiles"]["glass_panel"]["cases"] == 4
    assert report["real_holdout"]["cases"] == 4
    assert view["history"][0]["latest"] is True

    class _Handler:
        code = None
        body = None

        def _send_json(self, code, body):
            self.code, self.body = code, body

    handler = _Handler()
    consumed = handle_rsi_admin(handler, "GET", ["north_star"], {},
                                store=None, admin={"id": 1}, locale="zh",
                                data_dir=tmp_path)
    assert consumed is True
    assert handler.code == 200 and handler.body["report"]["verdict"]["status"] == "win"


def test_report_dir_falls_back_when_lab_mirror_has_no_north_star(tmp_path: Path, monkeypatch):
    """练功房镜像目录没有 reports/north_star 时，应回退本机 data/rsi 而不是误报空。"""
    from backend.solver_v2.rsi import north_star_report as nsr

    mirror = tmp_path / "mirror"
    mirror.mkdir()
    default = tmp_path / "rsi"
    report_dir = default / "reports" / "north_star"
    report_dir.mkdir(parents=True)
    payload = {"date": "2026-12-13", "cases": 1,
               "summary": {"train": {"overall": {"ALL": _block(1)}},
                           "prod": {"overall": {"ALL": _block(1)}}}}
    (report_dir / "2026-12-13.json").write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setenv("RSI_LAB_DATA_DIR", str(mirror))
    monkeypatch.delenv("RSI_DATA_DIR", raising=False)
    monkeypatch.setattr(nsr, "DEFAULT_RSI_DATA_DIR", default)

    view = nsr.build_north_star_view()
    assert view["report"]["file"] == "2026-12-13.json"
    assert view["report"]["verdict"]["status"] == "win"
