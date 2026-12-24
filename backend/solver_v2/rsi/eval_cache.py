"""
确定性基线评测缓存（DeterministicEvalCache）。

用途：
- 为 RSI 练功房确定性评测（deterministic=True）的**基线**（现任冠军、已晋升冠军、
  rebaseline 全场景重测）提供逐题评测记录缓存，避免同一基因组在同一题集上重复求解；
- 缓存键覆盖全部结果决定性因子：基因组、算子源码、模型权重、题集内容与顺序、
  评测环境快照（max_steps / RSI_EVAL_STEP_FLOOR / budget_s / seed / wall_factor /
  case_timeout_s / 加速后端）以及评测路径代码指纹（engine/*.py、engine/_accel/*.py
  与 curriculum / genome / nn_infer / pruner_models / features_v2 / trajectory）；
- 每条缓存附带 payload_sha256 完整性校验，篡改、截断或损坏一律视为 miss 并剔除脏条目；
- 硬性信任边界：只有 role="baseline" 的查询可以命中；候选个体的正式门禁判定永不读缓存，
  deterministic=False 时读/写全部拒绝（防止墙钟截断导致的不可复现结果混入）。

输入/输出：
- 输入：data_dir、SolverGenome、OperatorRegistry、套件名、有序题目列表、评测参数
- 输出：SHA-256 缓存键字符串、逐题记录列表（命中）或 None（未命中）

被谁调用：
- backend/solver_v2/rsi/tuner_cmaes.py（基线三套件读写、晋升后写入新冠军成绩）
- backend/solver_v2/rsi/champion_rebaseline.py（每 50 周期全场景重测）
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Sequence

from backend.solver_v2.rsi.constitution import PROJECT_ROOT

_CACHE_VERSION = 1
_DEFAULT_MAX_ENTRIES = 800
_DEFAULT_MAX_BYTES = 32 * 1024 * 1024
_STEP_FLOOR_DEFAULT = 48000
# 逐题摆放明细体积大且门禁/聚合不需要（SuiteStats / FitnessScore 只用标量字段）
_SLIM_DROP_FIELDS = ("placements",)
_CODE_FINGERPRINT_FILES = (
    "backend/solver_v2/rsi/curriculum.py",
    "backend/solver_v2/rsi/genome.py",
    "backend/solver_v2/rsi/nn_infer.py",
    "backend/solver_v2/rsi/pruner_models.py",
    "backend/solver_v2/rsi/features_v2.py",
    "backend/solver_v2/rsi/trajectory.py",
)
_OPERATOR_TYPES = ("block", "scorer", "lns")
_MODEL_FIELDS = ("value_pruner_id", "policy_id")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical(obj: Any) -> str:
    """规范化 JSON（排序键 + 无空格），保证同内容必然同哈希。"""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def _step_floor() -> int:
    """当前评测步数下限（与 curriculum.eval_step_floor 口径一致：env → 标定 → 48000）。"""
    raw = os.environ.get("RSI_EVAL_STEP_FLOOR")
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except (TypeError, ValueError):
            pass
    try:
        payload = json.loads(
            (PROJECT_ROOT / "data" / "rsi" / "budget_calibration.json").read_text(encoding="utf-8"))
        value = int(payload.get("prod_equiv_steps") or 0)
        if value > 0:
            return value
    except (OSError, ValueError, TypeError):
        pass
    return _STEP_FLOOR_DEFAULT


def _accel_backend() -> str:
    """当前原生加速后端描述；不可用时退化为 python（不抛异常）。"""
    try:
        from backend.solver_v2.engine._accel import backend_name

        return str(backend_name())
    except Exception:  # noqa: BLE001 - 加速核缺失属预期路径
        return "python(unavailable)"


class DeterministicEvalCache:
    """确定性基线评测缓存（进程内加锁、JSON 原子落盘、LRU 淘汰、校验和防污染）。"""

    def __init__(
        self,
        data_dir: Path,
        *,
        max_entries: int = _DEFAULT_MAX_ENTRIES,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        enabled: Optional[bool] = None,
        path: Optional[Path] = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.path = Path(path) if path is not None else self.data_dir / "cache" / "eval_cache.json"
        if enabled is None:
            raw = os.environ.get("RSI_EVAL_CACHE")
            enabled = raw is None or raw.strip().lower() not in {"0", "false", "no", "off"}
        self.enabled = bool(enabled)
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = threading.Lock()
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._sizes: Dict[str, int] = {}
        self._total = 0
        self._code_fp: Optional[Dict[str, str]] = None
        self._load()

    # ---------------- 落盘与淘汰 ----------------
    def _load(self) -> None:
        if not self.enabled or not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            entries = payload.get("entries") if isinstance(payload, dict) else None
            if not isinstance(entries, dict):
                return
            for key, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                records = entry.get("records")
                if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
                    continue
                size = entry.get("size")
                if not isinstance(size, int) or size <= 0:
                    size = len(_canonical(entry))
                self._entries[str(key)] = entry
                self._sizes[str(key)] = size
                self._total += size
        except (OSError, ValueError):
            self._entries, self._sizes, self._total = {}, {}, 0

    def _flush(self) -> None:
        if not self.enabled:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": _CACHE_VERSION, "entries": self._entries}
            text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def _drop(self, key: str) -> None:
        if key in self._entries:
            self._entries.pop(key, None)
            self._total -= self._sizes.pop(key, 0)

    def _evict(self) -> None:
        while self._entries and (len(self._entries) > self.max_entries or self._total > self.max_bytes):
            oldest = min(self._entries, key=lambda k: str(self._entries[k].get("last_used_at") or ""))
            self._drop(oldest)

    @staticmethod
    def _payload_sha(key: str, records: Sequence[Dict[str, Any]]) -> str:
        return _sha256_bytes(_canonical({"key": key, "records": list(records)}).encode("utf-8"))

    @staticmethod
    def _slim_record(record: Dict[str, Any]) -> Dict[str, Any]:
        """压缩单题记录：丢弃摆放明细（体积大且聚合不需要），保留计数字段。"""
        slim = {k: v for k, v in record.items() if k not in _SLIM_DROP_FIELDS}
        if isinstance(record.get("placements"), list):
            slim["placements_count"] = len(record["placements"])
        return slim

    # ---------------- 指纹计算 ----------------
    def _code_fingerprint(self) -> Dict[str, str]:
        """评测路径代码指纹；测试可注入 `_code_fp` 模拟代码变更。"""
        if self._code_fp is not None:
            return self._code_fp
        fp: Dict[str, str] = {}
        engine_dir = PROJECT_ROOT / "backend" / "solver_v2" / "engine"
        for path in sorted(engine_dir.glob("*.py")):
            fp[f"engine/{path.name}"] = _sha256_file(path)
        for path in sorted((engine_dir / "_accel").glob("*.py")):
            fp[f"engine/_accel/{path.name}"] = _sha256_file(path)
        for rel in _CODE_FINGERPRINT_FILES:
            target = PROJECT_ROOT / rel
            fp[rel] = _sha256_file(target) if target.exists() else "missing"
        self._code_fp = fp
        return fp

    @staticmethod
    def _operator_fingerprint(registry: Any, op_type: str, op_id: Optional[str]) -> str:
        if not op_id:
            return "none"
        path = registry.operator_path(op_type, op_id)
        return _sha256_file(path) if Path(path).exists() else f"builtin:{op_id}"

    @staticmethod
    def _model_fingerprint(data_dir: Path, model_id: Optional[str]) -> str:
        if not model_id:
            return "none"
        path = Path(data_dir) / "models" / f"{model_id}.json"
        if not path.exists():
            return f"missing:{model_id}"
        parts: Dict[str, str] = {"json": _sha256_file(path)}
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            npz = meta.get("npz_path")
            if npz:
                npz_path = Path(str(npz))
                parts["npz"] = _sha256_file(npz_path) if npz_path.exists() else "missing"
        except (OSError, ValueError):
            parts["meta"] = "unparseable"
        return _sha256_bytes(_canonical(parts).encode("utf-8"))

    @staticmethod
    def _case_fingerprint(case: Dict[str, Any]) -> str:
        try:
            return _sha256_bytes(_canonical(case).encode("utf-8"))
        except (TypeError, ValueError):
            return _sha256_bytes(repr(case).encode("utf-8"))

    # ---------------- 对外接口 ----------------
    def make_key(
        self,
        genome: Any,
        registry: Any,
        suite: str,
        cases: Sequence[Dict[str, Any]],
        *,
        max_steps: int,
        budget_s: float,
        seed: int,
        deterministic: bool = True,
        wall_factor: float = 10.0,
        case_timeout_s: float = 180.0,
    ) -> str:
        """构造覆盖全部结果决定性因子的缓存键（SHA-256 hex）。"""
        data_dir = Path(getattr(registry, "data_dir", self.data_dir))
        parts: Dict[str, Any] = {
            "version": _CACHE_VERSION,
            "genome": _canonical(genome.to_dict()),
            "suite": str(suite),
            "cases": [self._case_fingerprint(c) for c in cases],
            "operators": {
                op_type: self._operator_fingerprint(
                    registry, op_type, getattr(genome.operators, f"{op_type}_op_id", None))
                for op_type in _OPERATOR_TYPES
            },
            "models": {
                field: self._model_fingerprint(data_dir, getattr(genome.operators, field, None))
                for field in _MODEL_FIELDS
            },
            "env": {
                "max_steps": int(max_steps),
                "step_floor": _step_floor(),
                "prod_equiv_steps": _step_floor(),
                "budget_s": round(float(budget_s), 6),
                "seed": int(seed),
                "deterministic": bool(deterministic),
                "wall_factor": round(float(wall_factor), 6),
                "case_timeout_s": round(float(case_timeout_s), 6),
                "accel_backend": _accel_backend(),
            },
            "code": self._code_fingerprint(),
        }
        return _sha256_bytes(_canonical(parts).encode("utf-8"))

    def get(
        self,
        key: Optional[str],
        *,
        role: str = "candidate",
        deterministic: bool = True,
    ) -> Optional[List[Dict[str, Any]]]:
        """读取基线缓存；非 baseline 角色/非确定性/校验失败一律返回 None。"""
        if not self.enabled or role != "baseline" or not deterministic or not key:
            return None
        with self._lock:
            entry = self._entries.get(str(key))
            if entry is None:
                return None
            records = entry.get("records")
            if (not isinstance(records, list) or not records
                    or not all(isinstance(r, dict) for r in records)
                    or entry.get("payload_sha256") != self._payload_sha(str(key), records)):
                self._drop(str(key))
                self._flush()
                return None
            entry["last_used_at"] = _utc_now()
            self._flush()
            return [dict(r) for r in records]

    def put(
        self,
        key: Optional[str],
        records: Sequence[Dict[str, Any]],
        *,
        role: str = "baseline",
        deterministic: bool = True,
    ) -> None:
        """写入基线缓存（仅 role="baseline" 且确定性模式生效）。"""
        if not self.enabled or role != "baseline" or not deterministic or not key:
            return
        slim = [self._slim_record(r) for r in records if isinstance(r, dict)]
        if not slim:
            return
        now = _utc_now()
        entry: Dict[str, Any] = {
            "created_at": now,
            "last_used_at": now,
            "payload_sha256": self._payload_sha(str(key), slim),
            "records": slim,
        }
        entry["size"] = len(_canonical(entry))
        with self._lock:
            self._drop(str(key))
            self._entries[str(key)] = entry
            self._sizes[str(key)] = entry["size"]
            self._total += int(entry["size"])
            self._evict()
            self._flush()

    def stats(self) -> Dict[str, int]:
        """缓存运行状态（供账本/后台审计展示）。"""
        return {"entries": len(self._entries), "bytes": int(self._total),
                "max_entries": int(self.max_entries), "max_bytes": int(self.max_bytes)}
