"""
虚拟货单池（Virtual Order Pool）：训练/盲测共用同一份考题目录。

用途：
- 把客户视角生成的货单**落盘成稳定题库**，训练 dev 与盲测都从这里取，保证
  "训练看到的"和"验收看到的"来自同一分布、但种子区间严格互斥；
- 提供 `catalog()` 给训练工作台展示：一共有哪些考题、各场景/发货方画像各多少、
  参数覆盖度如何，避免"题目是什么"只能靠翻代码。

设计要点：
- 生成侧**不按场景配平**（见 order_factory 的方法论红线）。本模块只做一件事：
  按客户画像大量生成，然后用官方分类器分桶，把每个场景攒够 target_per_niche 道；
- 池子落盘为 JSONL + manifest（记录种子区间、生成时间、各桶数量），
  目录变化可追溯，也不怕重启后重新生成导致题目漂移；
- 种子区间：train 用 TRAIN_SEED_RANGE，blind 用 BLIND_SEED_RANGE，禁止交叉。

输入/输出：
- 输入：data_dir、每个场景目标题数
- 输出：`data/rsi/virtual_orders/{train,blind}.jsonl` + `manifest.json`；`catalog()` 摘要

被谁调用：
- backend/solver_v2/rsi/curriculum.py（dev 题池）
- backend/api/rsi_admin_api.py（训练工作台考题展示）
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.solver_v2.rsi.order_factory import (
    BLIND_SEED_RANGE,
    TRAIN_SEED_RANGE,
    coverage_report,
    generate_batch,
    score_case,
)

POOL_DIR = "virtual_orders"
DEFAULT_PER_NICHE = int(os.environ.get("RSI_VOF_PER_NICHE") or 48)
# 攒够题数所需的总量受真实分布限制：multistop 只占 7% 左右，硬性配平会让生成量爆炸
MAX_GENERATE = int(os.environ.get("RSI_VOF_MAX_GENERATE") or 4000)
BATCH = 200


def pool_dir(data_dir: Path) -> Path:
    return Path(data_dir) / POOL_DIR


def pool_path(data_dir: Path, split: str = "train") -> Path:
    return pool_dir(data_dir) / f"{split}.jsonl"


def manifest_path(data_dir: Path) -> Path:
    return pool_dir(data_dir) / "manifest.json"


def _seed_span(split: str):
    return BLIND_SEED_RANGE if split == "blind" else TRAIN_SEED_RANGE


def read_pool(data_dir: Path, split: str = "train") -> List[Dict[str, Any]]:
    """读取已落盘的货单池（不存在返回空列表）。"""
    path = pool_path(data_dir, split)
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def bin_by_niche(cases: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """按官方分类器分桶（分类器是唯一裁判）。"""
    bins: Dict[str, List[Dict[str, Any]]] = {}
    for case in cases:
        bins.setdefault(score_case(case)["niche"], []).append(case)
    return bins


def ensure_pool(data_dir: Path, *, split: str = "train",
                per_niche: int = DEFAULT_PER_NICHE,
                force: bool = False) -> Dict[str, Any]:
    """保证池子存在且每个场景达到目标题数；返回 manifest。

    已有池子够用就直接复用，绝不重新生成——否则同一份"考题"会随重启漂移，
    历史评测结果失去可比性。
    """
    data_dir = Path(data_dir)
    manifest_file = manifest_path(data_dir)
    existing = read_pool(data_dir, split)
    if existing and not force:
        bins = bin_by_niche(existing)
        if all(len(v) >= per_niche for v in bins.values()) and len(bins) >= 6:
            return json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.exists() else {
                "split": split, "cases": len(existing),
                "per_niche": {k: len(v) for k, v in bins.items()},
            }

    span = _seed_span(split)
    collected: List[Dict[str, Any]] = []
    seen: set = set()
    cursor = span[0]
    while cursor < span[1] and len(collected) < MAX_GENERATE:
        batch = generate_batch(min(BATCH, span[1] - cursor + 1), seed_base=cursor, span=span)
        for case in batch:
            cid = str(case.get("case_id"))
            if cid in seen:
                continue
            seen.add(cid)
            collected.append(case)
        cursor += BATCH
        bins = bin_by_niche(collected)
        if len(bins) >= 6 and all(len(v) >= per_niche for v in bins.values()):
            break

    bins = bin_by_niche(collected)
    # 截断必须按**生成顺序**（即 seed 顺序），不能按 case_id 字母序——
    # 后者会让 consumer_goods 之类的画像因为字母靠前而挤掉电商小件，造成画像系统性偏斜
    kept: List[Dict[str, Any]] = []
    for niche in sorted(bins):
        kept.extend(sorted(bins[niche], key=lambda c: int(c.get("seed", 0)))[:per_niche])
    kept.sort(key=lambda c: str(c.get("case_id")))

    target = pool_dir(data_dir)
    target.mkdir(parents=True, exist_ok=True)
    path = pool_path(data_dir, split)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in kept) + "\n", encoding="utf-8")
    os.replace(tmp, path)

    manifest = {
        "split": split,
        "seed_range": list(span),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cases": len(kept),
        "per_niche": {k: len(v) for k, v in sorted(bins.items())},
        "per_niche_kept": {n: min(len(v), per_niche) for n, v in sorted(bins.items())},
        "coverage": coverage_report(kept),
    }
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def catalog(data_dir: Path, split: str = "train", *, sample_limit: int = 40) -> Dict[str, Any]:
    """给训练工作台用的考题目录：数量、分布、覆盖度与抽样展示。"""
    cases = read_pool(data_dir, split)
    if not cases:
        return {"available": False, "split": split, "cases": 0,
                "hint": "池子尚未生成，运行 python scripts/rsi_virtual_pool.py --build"}
    scored = [score_case(c) for c in cases]
    by_niche: Dict[str, int] = {}
    by_profile: Dict[str, int] = {}
    by_binding: Dict[str, int] = {}
    for s in scored:
        by_niche[s["niche"]] = by_niche.get(s["niche"], 0) + 1
        by_profile[str(s["profile"])] = by_profile.get(str(s["profile"]), 0) + 1
        by_binding[s["binding"]] = by_binding.get(s["binding"], 0) + 1

    samples = []
    for case, s in list(zip(cases, scored))[:max(1, int(sample_limit))]:
        samples.append({
            "case_id": case.get("case_id"),
            "niche": s["niche"],
            "profile": s["profile"],
            "container": (case.get("container") or {}).get("code"),
            "sku_count": s["sku_count"],
            "volume_ratio": s["volume_ratio"],
            "density_kg_m3": s["density_kg_m3"],
            "elastic_ratio": s["elastic_ratio"],
            "payload_ratio": s["payload_ratio"],
            "ub_util_pct": s["ub_util_pct"],
            "binding": s["binding"],
        })
    manifest: Dict[str, Any] = {}
    if manifest_path(data_dir).exists():
        try:
            manifest = json.loads(manifest_path(data_dir).read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    return {
        "available": True,
        "split": split,
        "cases": len(cases),
        "seed_range": manifest.get("seed_range"),
        "generated_at": manifest.get("generated_at"),
        "per_niche": dict(sorted(by_niche.items())),
        "per_profile": dict(sorted(by_profile.items())),
        "per_binding": dict(sorted(by_binding.items())),
        "coverage": coverage_report(cases),
        "samples": samples,
        "sample_limit": sample_limit,
    }
