"""运营后台「算法进化舱」HTTP API、鉴权、异步任务、快照回滚与审计日志测试。"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any, Dict, Optional, Tuple
import urllib.error
import urllib.request

import pytest

from backend.saas import AdminStore, hash_password


def _http(
    base: str,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    token: str = "",
) -> Tuple[int, Dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.fixture()
def rsi_admin_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import backend.api.rsi_admin_api as rsi_api
    import backend.server as srv

    rsi_dir = tmp_path / "rsi_data"
    orig_ctx = rsi_api._make_rsi_ctx
    monkeypatch.setattr(rsi_api, "_make_rsi_ctx", lambda data_dir=None: orig_ctx(data_dir=rsi_dir))

    db_path = tmp_path / "admin_rsi_test.db"
    monkeypatch.setenv("AICIVS_SAAS_MODE", "1")
    monkeypatch.setenv("AICIVS_SAAS_DB", str(db_path))
    monkeypatch.setenv("AICIVS_JWT_SECRET", "rsi-admin-test-secret")
    monkeypatch.delenv("AICIVS_API_TOKEN", raising=False)

    store = AdminStore(db_path)
    store.ensure_admin("admin@example.com", hash_password("AdminPass123", iterations=1_000))
    store.create_user("member@example.com", hash_password("MemberPass123", iterations=1_000))
    monkeypatch.setattr(srv, "SAAS_STORE", store)

    httpd = srv.ThreadedHTTPServer(("127.0.0.1", 0), srv.AICIVSRequestHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{port}", store, rsi_dir
    finally:
        httpd.shutdown()
        httpd.server_close()
        store.close()


def _login(base: str, email: str, password: str) -> str:
    st, data = _http(base, "POST", "/api/v1/auth/login", {"email": email, "password": password})
    assert st == 200
    return data["token"]


def test_rsi_admin_dashboard_auth_async_job_and_rollback(rsi_admin_server):
    base, store, _ = rsi_admin_server
    # 未授权与普通用户拦截
    st_anon, _ = _http(base, "GET", "/api/v1/admin/rsi/dashboard")
    assert st_anon == 401
    user_tok = _login(base, "member@example.com", "MemberPass123")
    st_user, _ = _http(base, "GET", "/api/v1/admin/rsi/dashboard", token=user_tok)
    assert st_user == 403

    admin_tok = _login(base, "admin@example.com", "AdminPass123")
    st, dash = _http(base, "GET", "/api/v1/admin/rsi/dashboard", token=admin_tok)
    assert st == 200
    assert dash["success"] is True
    assert len(dash["elites"]) == 6
    assert dash["active_snapshot_id"] == "snap_gen0_seed"

    # 触发异步对抗找茬任务并轮询等待完成
    st_job, job_res = _http(
        base, "POST", "/api/v1/admin/rsi/jobs",
        {"job_type": "mine", "niche": "all", "iters": 2},
        token=admin_tok,
    )
    assert st_job == 202
    job_id = job_res["job"]["job_id"]

    deadline = time.time() + 30.0
    finished = False
    while time.time() < deadline:
        _, d2 = _http(base, "GET", "/api/v1/admin/rsi/dashboard", token=admin_tok)
        matched = [j for j in d2["recent_jobs"] if j["job_id"] == job_id]
        if matched and matched[0]["status"] in ("completed", "failed", "cancelled"):
            assert matched[0]["status"] == "completed"
            finished = True
            break
        time.sleep(0.3)
    assert finished, "异步 RSI 任务未在 30 秒内完成"

    # 测试一键回滚快照并写入审计日志
    st_rb, rb_res = _http(
        base, "POST", "/api/v1/admin/rsi/rollback",
        {"snapshot_id": "snap_gen0_seed"},
        token=admin_tok,
    )
    assert st_rb == 200
    assert rb_res["rollback"]["active_snapshot_id"] == "snap_gen0_seed"

    audits = store.list_audit(page=1, page_size=10)["items"]
    actions = [a["action"] for a in audits]
    assert "rsi_start_mine" in actions
    assert "rsi_rollback" in actions


class _FakeTestManager:
    """替身：避免在单元测试里真的跑 5 分钟测试流水线。"""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.running = False
        self.run_id = "20260101T000000"

    def status(self):
        if self.running:
            return {"running": True, "run_id": self.run_id, "profile": "smoke", "status": "running",
                    "stage": "health 健康检查", "stage_index": 1, "total_stages": 7, "pct": 14.0,
                    "elapsed_s": 3.0, "lines": ["[1/7] ▶ health 健康检查 ..."], "summary": None}
        return {"running": False, "run_id": self.run_id, "profile": "smoke", "status": "passed",
                "stage": "", "stage_index": 7, "total_stages": 7, "pct": 100.0, "elapsed_s": 12.5,
                "lines": ["[done] 7 passed / 0 failed / 0 skipped，总耗时 12.5s"],
                "summary": {"passed": 7, "failed": 0, "skipped": 0, "seconds": 12.5}}

    def list_runs(self, limit: int = 8):
        return [{"run_id": self.run_id, "profile": "smoke", "passed": 7, "failed": 0, "skipped": 0,
                 "seconds": 12.5, "status": "passed", "host": "lab",
                 "report_url": f"/api/v1/admin/rsi/tests/{self.run_id}/report.html"}][:limit]

    def start(self, profile: str = "smoke", **kwargs):
        if self.running:
            raise RuntimeError("JOB_ALREADY_RUNNING")
        self.running = True
        return {"run_id": self.run_id, "profile": profile, "status": "running"}

    def stop(self):
        self.running = False
        return {"stopped": True, "run_id": self.run_id}

    def get_run(self, run_id: str):
        if run_id != self.run_id:
            raise FileNotFoundError(run_id)
        return {
            "run_id": run_id, "profile": "smoke", "passed": 7, "failed": 0, "skipped": 0,
            "seconds": 12.5, "host": "lab", "platform": "Linux-x86_64",
            "results": [{"name": "health 健康检查", "status": "PASS", "seconds": 1.0,
                         "metrics": {"constitution": "OK", "accel": "rust(aicivs_core 0.1.0)"},
                         "log": ["宪法指纹: OK"]}],
            "console_tail": ["[1/7] ▶ health 健康检查 ...", "[1/7] ✅ health 健康检查 1.0s"],
            "report_url": f"/api/v1/admin/rsi/tests/{run_id}/report.html",
        }

    def report_path(self, run_id: str):
        path = self.root / "reports" / run_id / "report.html"
        return path if path.exists() else None


def test_rsi_test_driver_admin_endpoints(rsi_admin_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import backend.api.rsi_admin_api as rsi_api

    base, store, rsi_dir = rsi_admin_server
    fake = _FakeTestManager(rsi_dir)
    report_dir = Path(rsi_dir) / "reports" / fake.run_id
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.html").write_text("<html><body>RSI 测试报告</body></html>", encoding="utf-8")
    monkeypatch.setattr(rsi_api, "get_manager", lambda data_dir=None: fake)

    token = _login(base, "admin@example.com", "AdminPass123")

    # dashboard 聚合测试状态
    st, dash = _http(base, "GET", "/api/v1/admin/rsi/dashboard", token=token)
    assert st == 200 and "tests" in dash
    assert dash["tests"]["active"]["running"] is False
    assert dash["tests"]["runs"][0]["run_id"] == fake.run_id

    # 启动 → 202，重复启动 → 409
    st, started = _http(base, "POST", "/api/v1/admin/rsi/tests/run", {"profile": "smoke"}, token=token)
    assert st == 202 and started["test"]["run_id"] == fake.run_id
    st, dup = _http(base, "POST", "/api/v1/admin/rsi/tests/run", {"profile": "smoke"}, token=token)
    assert st == 409 and dup["code"] == "TEST_ALREADY_RUNNING"

    # 列表 / 详情 / HTML 报告 / 停止
    st, listing = _http(base, "GET", "/api/v1/admin/rsi/tests", token=token)
    assert st == 200 and listing["active"]["running"] is True and listing["runs"]
    st, detail = _http(base, "GET", f"/api/v1/admin/rsi/tests/{fake.run_id}", token=token)
    assert st == 200 and detail["run"]["results"][0]["status"] == "PASS"
    st, missing = _http(base, "GET", "/api/v1/admin/rsi/tests/nope", token=token)
    assert st == 404

    req = urllib.request.Request(
        f"{base}/api/v1/admin/rsi/tests/{fake.run_id}/report.html",
        headers={"Authorization": f"Bearer {token}"}, method="GET",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        assert resp.status == 200
        assert "text/html" in resp.headers.get("Content-Type", "")
        assert "RSI 测试报告" in resp.read().decode("utf-8")

    st, stopped = _http(base, "POST", "/api/v1/admin/rsi/tests/stop", {}, token=token)
    assert st == 200 and stopped["stop"]["stopped"] is True
    st, _ = _http(base, "POST", "/api/v1/admin/rsi/tests/run", {"profile": "bogus"}, token=token)
    assert st == 400


class _FakePerfCollector:
    def collect(self, force: bool = False):
        return {
            "ok": True, "source": "wsl2", "label": "WSL2 练功房（test:2222）",
            "sampled_at": "2026-12-09T11:32:49+00:00",
            "metrics": {
                "host": "DESKTOP-TEST", "cpu": {"total_pct": 12.5, "cores": [10.0, 15.0], "count": 2, "load": [0.4, 0.3, 0.2]},
                "mem": {"total_gb": 31.31, "used_gb": 2.1, "used_pct": 6.7},
                "gpu": {"name": "RTX 3070 Ti", "util_pct": 42.0, "mem_used_mb": 1024.0,
                        "mem_total_mb": 8192.0, "temp_c": 55.0, "power_w": 120.0},
                "disk": {"free_gb": 950.0, "total_gb": 1007.0, "used_pct": 5.6},
                "procs": 28,
                "rsi": {"daemon": {"cycle": 3, "status": "finished"}, "reports": 2,
                        "last_run": {"run_id": "r1", "passed": 7, "failed": 0, "seconds": 12.5},
                        "operators": 1, "snapshots": 3},
            },
        }


def test_rsi_perf_endpoint(rsi_admin_server, monkeypatch: pytest.MonkeyPatch):
    import backend.api.rsi_admin_api as rsi_api

    base, _store, _ = rsi_admin_server
    monkeypatch.setattr(rsi_api, "get_collector", lambda: _FakePerfCollector())
    token = _login(base, "admin@example.com", "AdminPass123")

    st, data = _http(base, "GET", "/api/v1/admin/rsi/perf", token=token)
    assert st == 200 and data["success"] is True
    perf = data["perf"]
    assert perf["ok"] is True and perf["source"] == "wsl2"
    assert perf["metrics"]["cpu"]["count"] == 2
    assert perf["metrics"]["gpu"]["util_pct"] == 42.0
    assert perf["metrics"]["rsi"]["daemon"]["cycle"] == 3

    # 未授权必须 401
    st_anon, _ = _http(base, "GET", "/api/v1/admin/rsi/perf")
    assert st_anon == 401


def test_rsi_snapshots_asset_integrity_check(rsi_admin_server):
    """快照列表应标记本地算子/模型资产完整性，避免误回滚缺资产历史快照。"""
    from backend.solver_v2.rsi.archive import MAPElitesArchive
    from backend.solver_v2.rsi.ledger import RSILedger

    base, _store, rsi_dir = rsi_admin_server
    token = _login(base, "admin@example.com", "AdminPass123")

    # 1. 初始种子快照应完整
    st, dash = _http(base, "GET", "/api/v1/admin/rsi/dashboard", token=token)
    assert st == 200
    seed_snap = next(s for s in dash["snapshots"] if s["snapshot_id"] == "snap_gen0_seed")
    assert seed_snap["assets_complete"] is True
    assert seed_snap["missing_assets"] == []

    # 2. 写入一个引用缺失算子与缺失模型的历史快照
    ledger = RSILedger(Path(rsi_dir) / "rsi_ledger.db")
    archive = MAPElitesArchive(data_dir=Path(rsi_dir), ledger=ledger)
    broken_state = json.loads(json.dumps(archive.get_active_state()))
    broken_state["elites"]["door_thin_seal"]["genome"]["operators"]["scorer_op_id"] = "missing_scorer_v9"
    broken_state["elites"]["door_thin_seal"]["genome"]["operators"]["policy_id"] = "missing_pv_v9"
    archive.write_state_snapshot(broken_state, "snap_broken_assets", "missing assets test")
    ledger.save_snapshot_meta("snap_broken_assets", 9, "door_thin_seal", "missing assets test", 50.0, 10.0, broken_state)
    ledger.close()

    st2, dash2 = _http(base, "GET", "/api/v1/admin/rsi/dashboard", token=token)
    assert st2 == 200
    broken_snap = next(s for s in dash2["snapshots"] if s["snapshot_id"] == "snap_broken_assets")
    assert broken_snap["assets_complete"] is False
    assert "scorer:missing_scorer_v9" in broken_snap["missing_assets"]
    assert "policy:missing_pv_v9" in broken_snap["missing_assets"]
