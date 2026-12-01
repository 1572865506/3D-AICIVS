"""
R1 实例级物理紧上界与 60 例冻结盲测集（frozen_v2）专项单测。

覆盖项：
1. compute_bounds 对 4 类瓶颈（volume / weight / floor / orient）的精确数值与 binding 断言；
2. compute_bounds 确定性、Bounds 不可变性及 top_forklift_clearance_m 生效验证；
3. frozen_v2_suite.json 共 60 例、7 场景族配比精确、横跨 4 柜型、SHA-256 锁定且种子零重叠；
4. bench/run_bench.py 支持 --suite frozen_v2 并输出 ub_util_pct / binding / gap_to_ub_pct 等字段。
"""
from collections import Counter
from dataclasses import FrozenInstanceError
import hashlib
import json
from pathlib import Path

import pytest

from backend.solver_v2.domain.models import (
    BoxDim,
    CargoSKU,
    ContainerSpec,
    OrientationPolicy,
    QuantityPlan,
    StackingPolicy,
)
from backend.solver_v2.engine import Bounds, compute_bounds
from bench.run_bench import evaluate_suite, parse_args

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUITES_DIR = PROJECT_ROOT / "bench" / "suites"


def _make_container(
    lx: float = 10.0, ly: float = 2.0, lz: float = 2.0,
    max_payload_kg: float = 20000.0, top_clearance: float = 0.0,
) -> ContainerSpec:
    """构造测试用标准集装箱（默认容积 40.0 m³、底面积 20.0 m²）。"""
    return ContainerSpec(
        code="TEST", inner_dim=BoxDim(lx, ly, lz),
        max_payload_kg=max_payload_kg, top_forklift_clearance_m=top_clearance,
    )


def _make_sku(
    item_id: str, x: float, y: float, z: float, weight_kg: float, qty: int, *,
    allow_upright: bool = True, allow_flat: bool = False, allow_side: bool = False,
    must_be_on_floor: bool = False, allow_stacking_on_top: bool = True,
) -> CargoSKU:
    """构造测试用通用货物项。"""
    return CargoSKU(
        sku_id=item_id, name=item_id, box=BoxDim(x, y, z), weight_kg=weight_kg,
        quantity=QuantityPlan(required=qty),
        orientation_policy=OrientationPolicy(
            allow_upright=allow_upright, allow_flat=allow_flat, allow_side=allow_side,
        ),
        stacking_policy=StackingPolicy(
            must_be_on_floor=must_be_on_floor, allow_stacking_on_top=allow_stacking_on_top,
        ),
    )


def test_bounds_volume_binding_and_immutability() -> None:
    """欠载轻货场景：binding='volume'，且 Bounds 不可变、调用 100% 确定性。"""
    c = _make_container()
    skus = [_make_sku("ITEM-A", 1.0, 1.0, 1.0, weight_kg=100.0, qty=30)]
    b1 = compute_bounds(c, skus)
    b2 = compute_bounds(c, skus)
    assert isinstance(b1, Bounds) and b1 == b2
    assert b1.binding == "volume"
    assert b1.ub_util_pct == pytest.approx(75.0, abs=1e-4)
    assert b1.volume_ub_pct == pytest.approx(75.0, abs=1e-4)
    assert b1.feasible_cargo_volume == pytest.approx(30.0, abs=1e-6)
    assert b1.container_volume == pytest.approx(40.0, abs=1e-6)
    with pytest.raises(FrozenInstanceError):
        b1.ub_util_pct = 99.0  # type: ignore[misc]


def test_bounds_weight_binding_continuous_knapsack() -> None:
    """超重混装场景：按密度升序做连续背包 LP，binding='weight'。"""
    c = _make_container(max_payload_kg=10000.0)
    # 轻货 10 m³ (5000 kg) + 重货按剩重 5000 kg 装 5 m³ = 15 m³ / 40 m³ = 37.5%
    skus = [
        _make_sku("HEAVY", 1.0, 1.0, 1.0, weight_kg=1000.0, qty=30),
        _make_sku("LIGHT", 1.0, 1.0, 1.0, weight_kg=500.0, qty=10),
    ]
    b = compute_bounds(c, skus)
    assert b.binding == "weight"
    assert b.weight_ub_pct == pytest.approx(37.5, abs=1e-4)
    assert b.ub_util_pct == pytest.approx(37.5, abs=1e-4)
    assert b.volume_ub_pct == pytest.approx(100.0, abs=1e-4)


def test_bounds_floor_binding_under_and_over_floor_area() -> None:
    """立柱锁定件（must_be_on_floor 且不可顶叠）：含未超底面积与超底面积两种截断。"""
    c = _make_container()  # floor=20 m², Lz=2, V=40 m³
    # 未超底面积：10 m² 立柱高 1m（死空间 10 m³），普通件 40 m³ -> 可达 30/40 = 75%
    b1 = compute_bounds(c, [
        _make_sku("COL-1", 1.0, 1.0, 1.0, 50.0, 10, must_be_on_floor=True, allow_stacking_on_top=False),
        _make_sku("NORM", 1.0, 1.0, 1.0, 50.0, 40),
    ])
    assert b1.binding == "floor"
    assert b1.floor_ub_pct == pytest.approx(75.0, abs=1e-4)
    assert b1.ub_util_pct == pytest.approx(75.0, abs=1e-4)

    # 超底面积：25 m² > 20 m²（10 个高 1.5m + 15 个高 0.5m）-> 截断得 10*1.5 + 10*0.5 = 20 m³ (50%)
    b2 = compute_bounds(c, [
        _make_sku("COL-TALL", 1.0, 1.0, 1.5, 50.0, 10, must_be_on_floor=True, allow_stacking_on_top=False),
        _make_sku("COL-SHORT", 1.0, 1.0, 0.5, 50.0, 15, must_be_on_floor=True, allow_stacking_on_top=False),
    ])
    assert b2.binding == "floor"
    assert b2.floor_ub_pct == pytest.approx(50.0, abs=1e-4)
    assert b2.ub_util_pct == pytest.approx(50.0, abs=1e-4)


def test_bounds_orient_binding_with_forklift_clearance() -> None:
    """不可装朝向与 top_forklift_clearance_m 截断场景：binding='orient'。"""
    c = _make_container(top_clearance=0.3)  # 有效高度 1.7m
    skus = [
        _make_sku("TOO-TALL", 1.0, 1.0, 1.8, 50.0, 20, allow_flat=False),
        _make_sku("FIT", 1.0, 1.0, 1.0, 50.0, 20),
    ]
    b = compute_bounds(c, skus)
    assert b.binding == "orient"
    assert b.orient_ub_pct == pytest.approx(50.0, abs=1e-4)
    assert b.ub_util_pct == pytest.approx(50.0, abs=1e-4)
    assert b.feasible_cargo_volume == pytest.approx(20.0, abs=1e-6)


def test_frozen_v2_suite_integrity_distribution_and_seed_isolation() -> None:
    """校验 frozen_v2_suite.json 共 60 例、SHA-256 锁定且种子与旧套件零重叠。"""
    suite_path = SUITES_DIR / "frozen_v2_suite.json"
    sha_path = SUITES_DIR / "frozen_v2_suite.sha256"
    assert suite_path.exists() and sha_path.exists()
    expected_sha = sha_path.read_text(encoding="utf-8").strip().split()[0]
    assert hashlib.sha256(suite_path.read_bytes()).hexdigest() == expected_sha

    v2 = json.loads(suite_path.read_text(encoding="utf-8"))
    assert v2["count"] == 60 and len(v2["cases"]) == 60
    assert Counter(c["family"] for c in v2["cases"]) == {
        "br_low": 10, "br_mid": 10, "br_high": 10, "br_extreme": 10,
        "industrial_mixed": 10, "multistop_and_long": 5, "underfilled_rigid": 5,
    }
    assert {c["container"]["code"] for c in v2["cases"]} == {"20GP", "40GP", "40HQ", "45HQ"}

    v2_seeds = {c["seed"] for c in v2["cases"]}
    assert len(v2_seeds) == 60 and min(v2_seeds) >= 20000
    for old_name in ("dev_suite.json", "val_suite.json", "frozen_test_suite.json"):
        old_seeds = {c["seed"] for c in json.loads((SUITES_DIR / old_name).read_text(encoding="utf-8"))["cases"]}
        assert v2_seeds.isdisjoint(old_seeds), f"frozen_v2 与 {old_name} 存在种子重叠"


def test_run_bench_supports_frozen_v2_and_bounds_metrics() -> None:
    """bench/run_bench.py 支持 --suite frozen_v2 并输出完整上界差距字段。"""
    args = parse_args(["--suite", "frozen_v2", "--engine", "v2", "--limit", "1"])
    assert args.suite == "frozen_v2"
    report = evaluate_suite("frozen_v2", engine="v2", budget_s=1.5, limit=1, seed=42)
    summary = report["summary"]
    assert summary["suite"] == "frozen_v2" and summary["case_count"] == 1
    assert "avg_gap_to_ub_pct" in summary and summary["worst_gap_to_ub"] is not None
    rec = report["cases"][0]
    assert rec["binding"] in ("volume", "weight", "floor", "orient")
    assert 0.0 <= rec["ub_util_pct"] <= 100.0
    assert rec["gap_to_ub_pct"] == pytest.approx(
        max(0.0, rec["ub_util_pct"] - rec["utilization_pct"]), abs=1e-4
    )
