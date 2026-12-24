"""生产级线程安全异步求解作业队列。

用途：替代单并发全局锁 SolveGate，提供可配置并发度、有界排队、
Idempotency-Key 幂等去重、生命周期状态机与已完成任务 TTL 自动清理。

输入/输出：
- submit(fn, job_id=..., idempotency_key=...) -> (JobRecord, deduplicated)
- submit_and_wait(fn, ...) -> JobRecord
- get_job(job_id) -> Optional[dict]（含状态、排队位置、耗时与 result_url）
- stats() -> dict（当前队列与并发度快照）

被谁调用：backend/server.py、tests/test_async_job_queue.py。
"""

from collections import deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
import multiprocessing
import os
import pickle
import threading
import time
from typing import Any, Callable, Deque, Dict, Optional, Tuple

STATUS_QUEUED = "QUEUED"
STATUS_RUNNING = "RUNNING"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_FAILED)


class QueueFullError(RuntimeError):
    """作业排队深度达到上限时抛出，由 API 层映射为 HTTP 429。"""


def default_max_workers() -> int:
    """默认并发工作线程/进程数：优先环境变量，否则 clamp(cpu_count, 2, 4)。"""
    raw = (os.environ.get("AICIVS_JOB_MAX_WORKERS") or "").strip()
    if raw.isdigit():
        return max(1, int(raw))
    return max(2, min(4, os.cpu_count() or 2))


def default_executor_mode() -> str:
    """求解执行器模式：AICIVS_SOLVE_EXECUTOR=thread|process（默认 process 解耦 GIL）。"""
    raw = (os.environ.get("AICIVS_SOLVE_EXECUTOR") or "process").strip().lower()
    return "thread" if raw == "thread" else "process"


def _invoke_task(fn: Callable[..., Any], args: Tuple[Any, ...]) -> Any:
    """顶层可 pickle 调用包装器，供 ProcessPoolExecutor spawn 子进程执行。"""
    return fn(*args)


def _is_picklable(fn: Any, args: Tuple[Any, ...]) -> bool:
    """探测任务函数与参数是否可 pickle；闭包/mock 自动安全回退线程池。"""
    try:
        pickle.dumps((fn, args))
        return True
    except Exception:  # noqa: BLE001
        return False


class SolveSlotPool:
    """跨异步队列、同步单柜与多柜订单求解的统一并发槽位池。"""

    def __init__(self, max_slots: int) -> None:
        self.max_slots = max(1, int(max_slots))
        self._sem = threading.BoundedSemaphore(self.max_slots)
        self._lock = threading.Lock()
        self._in_use = 0

    def acquire(self) -> None:
        self._sem.acquire()
        with self._lock: self._in_use += 1

    def try_acquire(self) -> bool:
        if not self._sem.acquire(blocking=False): return False
        with self._lock: self._in_use += 1
        return True

    def release(self) -> None:
        with self._lock: self._in_use = max(0, self._in_use - 1)
        self._sem.release()

    def in_use(self) -> int:
        with self._lock: return self._in_use


class UnifiedSolveGate:
    """共享 SolveSlotPool 的统一求解并发闸门（兼容 SolveGate 接口）。"""

    def __init__(self, slot_pool: SolveSlotPool, max_concurrent: Optional[int] = None) -> None:
        self._slot_pool = slot_pool
        if max_concurrent is None:
            try: max_concurrent = int(os.environ.get("AICIVS_MAX_CONCURRENT_SOLVES", "1"))
            except ValueError: max_concurrent = 1
        self.max_concurrent = max(1, min(slot_pool.max_slots, int(max_concurrent)))
        self._gate_sem = threading.BoundedSemaphore(self.max_concurrent)

    def try_acquire(self) -> bool:
        if not self._gate_sem.acquire(blocking=False): return False
        if not self._slot_pool.try_acquire():
            self._gate_sem.release(); return False
        return True

    def release(self) -> None:
        try: self._slot_pool.release()
        finally: self._gate_sem.release()


@dataclass
class JobRecord:
    """单个异步求解作业的生命周期状态记录。"""

    job_id: str
    status: str = STATUS_QUEUED
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    idempotency_key: Optional[str] = None
    result: Any = None
    error: Optional[str] = None
    _done: threading.Event = field(default_factory=threading.Event, repr=False)
    _exception: Optional[BaseException] = field(default=None, repr=False)

    def wait(self, timeout: Optional[float] = None) -> bool:
        """阻塞等待作业进入终态（COMPLETED 或 FAILED）。"""
        return self._done.wait(timeout=timeout)

    def elapsed_ms(self, now: Optional[float] = None) -> float:
        """计算作业执行耗时（毫秒）；排队中返回 0.0。"""
        if self.started_at is None:
            return 0.0
        end = self.finished_at if self.finished_at is not None else (now or time.time())
        return round(max(0.0, (end - self.started_at) * 1000.0), 2)

    def to_dict(self, queue_position: int = 0) -> Dict[str, Any]:
        """序列化为面向 API 的状态字典。"""
        data: Dict[str, Any] = {
            "job_id": self.job_id, "status": self.status,
            "queue_position": int(queue_position),
            "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "elapsed_ms": self.elapsed_ms(),
            "status_url": f"/api/v1/jobs/{self.job_id}",
            "result_url": f"/api/v1/loading/{self.job_id}", "error": self.error,
        }
        if self.status == STATUS_COMPLETED and self.result is not None:
            data["result"] = self.result
        return data


class AsyncSolveQueue:
    """线程安全的有界异步求解作业队列。

    支持可配置并发度 max_workers、最大排队深度 max_queue_size=64、
    Idempotency-Key 幂等去重、QUEUED->RUNNING->COMPLETED/FAILED 状态机、
    以及已完成历史任务自动 TTL/容量清理（默认保留最近 200 条）。
    """

    def __init__(
        self, max_workers: Optional[int] = None, max_queue_size: int = 64,
        max_completed_history: int = 200, completed_ttl_sec: float = 3600.0,
        executor_mode: Optional[str] = None,
        slot_pool: Optional[SolveSlotPool] = None,
    ) -> None:
        self.max_workers = default_max_workers() if max_workers is None else max(1, int(max_workers))
        self.max_queue_size = max(1, int(max_queue_size))
        self.max_completed_history = max(1, int(max_completed_history))
        self.completed_ttl_sec = max(1.0, float(completed_ttl_sec))
        self._executor_mode = executor_mode
        self.slot_pool = slot_pool or SolveSlotPool(self.max_workers)
        self._lock = threading.RLock()
        self._jobs: Dict[str, JobRecord] = {}
        self._pending_ids: Deque[str] = deque()
        self._completed_ids: Deque[str] = deque()
        self._idempotency_map: Dict[str, str] = {}
        self._running_count = 0
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="aicivs-solve-q",
        )
        self._process_pool: Optional[ProcessPoolExecutor] = None

    def _resolve_executor_mode(self) -> str:
        if self._executor_mode is not None:
            return "thread" if str(self._executor_mode).strip().lower() == "thread" else "process"
        return default_executor_mode()

    def _get_process_pool(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._process_pool is None:
                self._process_pool = ProcessPoolExecutor(
                    max_workers=self.max_workers,
                    mp_context=multiprocessing.get_context("spawn"),
                )
            return self._process_pool

    @staticmethod
    def _normalize_idem_key(key: Optional[str]) -> Optional[str]:
        cleaned = str(key).strip() if key is not None else ""
        return cleaned or None

    @staticmethod
    def generate_job_id() -> str:
        """生成全局唯一作业 ID。"""
        return f"sol_{int(time.time() * 1000)}_{os.urandom(4).hex()}"

    def _evict_locked(self, now: float) -> None:
        """清理超龄或超过最大历史上限的终态任务，同步回收幂等索引。"""
        while self._completed_ids:
            oldest_id = self._completed_ids[0]
            rec = self._jobs.get(oldest_id)
            if rec is None:
                self._completed_ids.popleft()
                continue
            expired = rec.finished_at is not None and (now - rec.finished_at) > self.completed_ttl_sec
            if not expired and len(self._completed_ids) <= self.max_completed_history:
                break
            self._completed_ids.popleft()
            self._jobs.pop(oldest_id, None)
            if rec.idempotency_key and self._idempotency_map.get(rec.idempotency_key) == oldest_id:
                self._idempotency_map.pop(rec.idempotency_key, None)

    def _queue_position_locked(self, job_id: str) -> int:
        try:
            return list(self._pending_ids).index(job_id) + 1
        except ValueError:
            return 0

    def _run_job(
        self, record: JobRecord, fn: Callable[..., Any], args: Tuple[Any, ...],
        on_result: Optional[Callable[[str, Any], Any]],
        on_error: Optional[Callable[[str, BaseException], None]],
    ) -> None:
        use_process = self._resolve_executor_mode() == "process" and _is_picklable(fn, args)
        self.slot_pool.acquire()
        with self._lock:
            try: self._pending_ids.remove(record.job_id)
            except ValueError: pass
            record.status, record.started_at = STATUS_RUNNING, time.time()
            self._running_count += 1

        result: Any = None
        exc_caught: Optional[BaseException] = None
        try:
            if use_process:
                result = self._get_process_pool().submit(_invoke_task, fn, args).result()
            else:
                result = fn(*args)
        except BaseException as exc:  # noqa: BLE001
            exc_caught = exc
        finally:
            self.slot_pool.release()

        if exc_caught is None and on_result is not None:
            try: result = on_result(record.job_id, result)
            except BaseException as exc: exc_caught = exc  # noqa: BLE001
        if exc_caught is not None and on_error is not None:
            try: on_error(record.job_id, exc_caught)
            except BaseException: pass  # noqa: BLE001

        finished = time.time()
        with self._lock:
            self._running_count = max(0, self._running_count - 1)
            record.finished_at = finished
            if exc_caught is None:
                record.status, record.result = STATUS_COMPLETED, result
            else:
                record.status, record.error, record._exception = STATUS_FAILED, str(exc_caught), exc_caught
            self._completed_ids.append(record.job_id)
            self._evict_locked(finished)
            record._done.set()

    def submit(
        self, fn: Callable[..., Any], *args: Any, job_id: Optional[str] = None,
        idempotency_key: Optional[str] = None, on_accepted: Optional[Callable[[str], None]] = None,
        on_result: Optional[Callable[[str, Any], Any]] = None,
        on_error: Optional[Callable[[str, BaseException], None]] = None,
    ) -> Tuple[JobRecord, bool]:
        """提交异步求解作业，返回 (record, deduplicated)；满队抛出 QueueFullError。"""
        idem = self._normalize_idem_key(idempotency_key)
        now = time.time()
        with self._lock:
            self._evict_locked(now)
            if idem is not None:
                existing_id = self._idempotency_map.get(idem)
                if existing_id and existing_id in self._jobs:
                    return self._jobs[existing_id], True
            if len(self._pending_ids) >= self.max_queue_size:
                raise QueueFullError(f"作业队列已满（最大排队深度 {self.max_queue_size}），请稍后重试")
            jid = job_id or self.generate_job_id()
            record = JobRecord(job_id=jid, created_at=now, idempotency_key=idem)
            self._jobs[jid] = record
            self._pending_ids.append(jid)
            if idem is not None:
                self._idempotency_map[idem] = jid
            if on_accepted is not None:
                on_accepted(jid)
            self._executor.submit(self._run_job, record, fn, args, on_result, on_error)
            return record, False

    def submit_and_wait(
        self, fn: Callable[..., Any], *args: Any, job_id: Optional[str] = None,
        idempotency_key: Optional[str] = None, timeout: Optional[float] = None,
    ) -> JobRecord:
        """入队并同步阻塞等待作业完成，供同步兼容接口复用并发队列。"""
        record, _ = self.submit(fn, *args, job_id=job_id, idempotency_key=idempotency_key)
        if not record.wait(timeout=timeout):
            raise TimeoutError(f"作业 {record.job_id} 等待超时")
        if record._exception is not None:
            raise record._exception
        return record

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """查询单个作业的状态、排队位置、耗时及结果链接。"""
        with self._lock:
            self._evict_locked(time.time())
            record = self._jobs.get(job_id)
            if record is None:
                return None
            pos = self._queue_position_locked(job_id) if record.status == STATUS_QUEUED else 0
            return record.to_dict(queue_position=pos)

    def stats(self) -> Dict[str, Any]:
        """返回队列当前运行态统计快照。"""
        with self._lock:
            self._evict_locked(time.time())
            return {
                "max_workers": self.max_workers, "max_queue_size": self.max_queue_size,
                "queued": len(self._pending_ids), "running": self._running_count,
                "tracked": len(self._jobs), "active_slots": self.slot_pool.in_use(),
                "max_slots": self.slot_pool.max_slots, "executor_mode": self._resolve_executor_mode(),
            }

    def shutdown(self, wait: bool = False) -> None:
        """关闭后台线程池与进程池。"""
        self._executor.shutdown(wait=wait)
        with self._lock:
            pool = self._process_pool
            self._process_pool = None
        if pool is not None:
            pool.shutdown(wait=wait)


__all__ = [
    "AsyncSolveQueue", "JobRecord", "QueueFullError", "SolveSlotPool", "UnifiedSolveGate",
    "STATUS_QUEUED", "STATUS_RUNNING", "STATUS_COMPLETED", "STATUS_FAILED", "TERMINAL_STATUSES",
    "default_executor_mode", "default_max_workers",
]
