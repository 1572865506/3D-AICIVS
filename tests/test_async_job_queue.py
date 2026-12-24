"""商业化异步求解作业队列与 HTTP 并发接口验收测试。"""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

import pytest

from backend import server
from backend.api.job_queue import (
    AsyncSolveQueue, QueueFullError, STATUS_COMPLETED, STATUS_QUEUED, UnifiedSolveGate,
)


def _mini_payload(seed: int = 42) -> Dict[str, Any]:
    return {
        "container": {"L": 5.898, "W": 2.352, "H": 2.393, "maxPayload": 28000},
        "manifest": [{"sku": "BOX-A", "length": 0.6, "width": 0.4, "height": 0.4, "weight": 10.0, "quantity": 4}],
        "timeBudgetSec": 2.0,
        "randomSeed": seed,
    }


def _http_json(
    port: int, method: str, path: str,
    body: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        hdrs = dict(headers or {})
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        if raw is not None:
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    finally:
        conn.close()


def _poll_until_done(port: int, url: str, terminal=("COMPLETED", "FAILED"), timeout: float = 20.0) -> Dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, data = _http_json(port, "GET", url)
        assert st == 200
        if data.get("status") in terminal:
            return data
        time.sleep(0.08)
    raise AssertionError(f"轮询超时: {url}")


@pytest.fixture(scope="module")
def live_port():
    httpd = server.ThreadedHTTPServer(("127.0.0.1", 0), server.AICIVSRequestHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def test_queue_10_concurrent_jobs_all_succeed() -> None:
    q = AsyncSolveQueue(max_workers=3, max_queue_size=64)
    try:
        recs = [q.submit(lambda i=i: (time.sleep(0.03), {"idx": i})[1])[0] for i in range(10)]
        for rec in recs:
            assert rec.wait(timeout=5.0) is True
            info = q.get_job(rec.job_id)
            assert info is not None and info["status"] == STATUS_COMPLETED
            assert info["queue_position"] == 0 and info["elapsed_ms"] >= 0.0
    finally:
        q.shutdown(wait=True)


def test_queue_idempotency_and_eviction() -> None:
    q = AsyncSolveQueue(max_workers=2, max_queue_size=16, max_completed_history=3, completed_ttl_sec=60.0)
    calls = {"n": 0}
    lock = threading.Lock()
    try:
        def _compute() -> int:
            with lock:
                calls["n"] += 1
            time.sleep(0.02)
            return 99

        first, dedup0 = q.submit(_compute, idempotency_key="same-key")
        assert dedup0 is False
        for _ in range(4):
            dup, is_dup = q.submit(_compute, idempotency_key="same-key")
            assert is_dup is True and dup.job_id == first.job_id
        assert first.wait(timeout=3.0) is True and calls["n"] == 1

        for i in range(4):
            r, _ = q.submit(lambda x=i: x)
            assert r.wait(timeout=3.0) is True
        assert q.get_job(first.job_id) is None and q.stats()["tracked"] <= 3
    finally:
        q.shutdown(wait=True)


def test_http_jobs_202_idempotency_and_status_poll(live_port: int) -> None:
    headers = {"Idempotency-Key": f"idem-http-{time.time_ns()}"}
    st1, r1 = _http_json(live_port, "POST", "/api/v1/jobs", _mini_payload(), headers=headers)
    assert st1 == 202 and r1["success"] is True and r1["status"] == STATUS_QUEUED
    assert r1["status_url"] == f"/api/v1/jobs/{r1['job_id']}"
    assert r1["result_url"] == f"/api/v1/loading/{r1['job_id']}"

    st2, r2 = _http_json(live_port, "POST", "/api/v1/jobs", _mini_payload(), headers=headers)
    assert st2 == 202 and r2["job_id"] == r1["job_id"] and r2["deduplicated"] is True

    final_info = _poll_until_done(live_port, r1["status_url"])
    assert final_info["status"] == STATUS_COMPLETED and final_info["elapsed_ms"] >= 0.0
    rst, loading_res = _http_json(live_port, "GET", final_info["result_url"])
    assert rst == 200 and loading_res.get("id") == r1["job_id"]
    assert _http_json(live_port, "GET", "/api/v1/jobs/nonexistent_job_id")[0] == 404


def test_http_10_concurrent_async_jobs_no_429(live_port: int) -> None:
    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(
            lambda i: _http_json(live_port, "POST", "/api/v1/jobs", _mini_payload(seed=100 + i)),
            range(10),
        ))
    assert all(st == 202 and b.get("success") for st, b in responses)
    for _, b in responses:
        done = _poll_until_done(live_port, b["status_url"], timeout=25.0)
        assert done["status"] == STATUS_COMPLETED, f"作业失败: {done.get('error')}"


def test_http_queue_full_returns_graceful_429(live_port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()
    small_q = AsyncSolveQueue(max_workers=1, max_queue_size=1)
    monkeypatch.setattr(server, "SOLVE_QUEUE", small_q)
    try:
        small_q.submit(lambda: gate.wait(timeout=5.0))
        deadline = time.time() + 2.0
        while time.time() < deadline and small_q.stats()["running"] < 1:
            time.sleep(0.01)
        small_q.submit(lambda: gate.wait(timeout=5.0))
        assert small_q.stats()["queued"] == 1

        st, body = _http_json(live_port, "POST", "/api/v1/jobs", _mini_payload())
        assert st == 429 and body["code"] == "QUEUE_FULL" and body["retryable"] is True
        with pytest.raises(QueueFullError):
            small_q.submit(lambda: None)
    finally:
        gate.set()
        small_q.shutdown(wait=True)


def test_legacy_loading_jobs_and_progressive_concurrent(
    live_port: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AICIVS_PROGRESSIVE_EXPERIMENT", "1")
    with ThreadPoolExecutor(max_workers=3) as pool:
        sync_res = list(pool.map(
            lambda i: _http_json(live_port, "POST", "/api/v1/loading/jobs", _mini_payload(seed=200 + i)),
            range(3),
        ))
    assert all(st == 200 and b.get("status") == "complete" and b.get("job_id") for st, b in sync_res)

    with ThreadPoolExecutor(max_workers=2) as pool:
        prog_res = list(pool.map(
            lambda i: _http_json(live_port, "POST", "/api/v1/loading/jobs/progressive", _mini_payload(seed=300 + i)),
            range(2),
        ))
    assert all(st == 200 and b.get("success") is True for st, b in prog_res)
    for _, b in prog_res:
        done = _poll_until_done(live_port, b["progress_url"], terminal=("COMPLETE", "FAILED"))
        assert done["status"] == "COMPLETE"


def _top_level_pid_task(val: int) -> Tuple[int, int]:
    return os.getpid(), val * 2


def test_process_pool_runs_in_child_and_fallbacks_on_closure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICIVS_SOLVE_EXECUTOR", "process")
    q = AsyncSolveQueue(max_workers=2, max_queue_size=16)
    try:
        rec = q.submit_and_wait(_top_level_pid_task, 21, timeout=15.0)
        pid, out = rec.result
        assert pid != os.getpid() and out == 42

        # 不可 pickle 的闭包自动安全回退到 ThreadPoolExecutor
        rec_local = q.submit_and_wait(lambda: (os.getpid(), 7), timeout=5.0)
        assert rec_local.result == (os.getpid(), 7)
    finally:
        q.shutdown(wait=True)

    monkeypatch.setenv("AICIVS_SOLVE_EXECUTOR", "thread")
    qt = AsyncSolveQueue(max_workers=2, max_queue_size=16)
    try:
        rec_t = qt.submit_and_wait(_top_level_pid_task, 5, timeout=5.0)
        assert rec_t.result == (os.getpid(), 10)
    finally:
        qt.shutdown(wait=True)


def test_unified_solve_gate_shares_slots_with_queue() -> None:
    q = AsyncSolveQueue(max_workers=2, max_queue_size=8, executor_mode="thread")
    gate = UnifiedSolveGate(q.slot_pool, max_concurrent=2)
    entered = threading.Event()
    release = threading.Event()
    try:
        # 1. 占用全部 2 个槽位后，UnifiedSolveGate 应拒绝新请求
        q.submit(lambda: (entered.set(), release.wait(timeout=5.0)))
        q.submit(lambda: release.wait(timeout=5.0))
        assert entered.wait(timeout=2.0) is True
        deadline = time.time() + 2.0
        while time.time() < deadline and q.stats()["active_slots"] < 2:
            time.sleep(0.01)
        assert q.stats()["active_slots"] == 2
        assert gate.try_acquire() is False
    finally:
        release.set()
        q.shutdown(wait=True)

    # 2. 闸门持有 1 个槽位时，队列可见 active_slots == 1
    q2 = AsyncSolveQueue(max_workers=2, max_queue_size=8, executor_mode="thread")
    gate2 = UnifiedSolveGate(q2.slot_pool, max_concurrent=1)
    try:
        assert gate2.try_acquire() is True
        assert q2.stats()["active_slots"] == 1
        assert gate2.try_acquire() is False
        gate2.release()
        assert q2.stats()["active_slots"] == 0
    finally:
        q2.shutdown(wait=True)
