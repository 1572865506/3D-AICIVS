"""
两阶段托盘化引擎（M4: Box -> Pallet -> Container）端到端测试套件。

覆盖：
1. EUR_EPAL / US_GMA / ISO_1100 三种国际标准托盘规格与端到端装柜；
2. 单品整托与奇偶层 90° 旋转交错咬合；
3. 尾数混托（重货在下、轻货在上、防倒压）；
4. 整托 90° 水平旋转后的局部坐标精确还原；
5. 双层叠托（allow_double_stack=True）高度自适应与二层托盘落位；
6. 端到端几何一致性：零碰撞、零越界、托盘底座与箱底严丝合缝。
"""
from __future__ import annotations

import pytest

from backend.solver_v2.domain.models import (
    BoxDim,
    CargoSKU,
    ContainerSpec,
    Orientation3D,
    Placement,
    PlacementContext,
    Point3D,
    QuantityPlan,
    StackingPolicy,
)
from backend.solver_v2.palletization import (
    STANDARD_PALLETS,
    build_pallets,
    compute_effective_max_height,
    solve_palletized,
    unwrap_pallet_placement,
)

EPS = 1e-4


def _make_sku(
    sku_id: str,
    lx: float,
    ly: float,
    lz: float,
    weight_kg: float,
    qty: int,
    *,
    max_stack_layers: int | None = None,
    allow_stacking_on_top: bool = True,
) -> CargoSKU:
    return CargoSKU(
        sku_id=sku_id,
        name=f"SKU-{sku_id}",
        box=BoxDim(lx, ly, lz),
        weight_kg=weight_kg,
        quantity=QuantityPlan(required=qty),
        stacking_policy=StackingPolicy(
            max_stack_layers=max_stack_layers,
            allow_stacking_on_top=allow_stacking_on_top,
        ),
    )


def _container_40hq() -> ContainerSpec:
    return ContainerSpec(
        code="40HQ",
        inner_dim=BoxDim(12.024, 2.350, 2.690),
        max_payload_kg=26000.0,
    )


def _assert_clean_geometry(result) -> None:
    """独立校验：展开后的原箱零越界、零碰撞，且与托盘底座顶面严丝合缝。"""
    c = result.container
    assert result.unwrapped_issues == [], f"展开几何核验失败: {result.unwrapped_issues}"
    assert result.pallet_count == len(result.pallet_bases) > 0
    assert len(result.placements) > 0

    base_map = {b["pallet_id"]: b for b in result.pallet_bases}
    lowest_z_by_pallet: dict[str, float] = {}

    for b in result.pallet_bases:
        assert b["isPalletBase"] is True
        assert b["x"] >= -EPS and b["y"] >= -EPS and b["z"] >= -EPS
        assert b["x"] + b["dx"] <= c.Lx + EPS
        assert b["y"] + b["dy"] <= c.Ly + EPS
        assert b["z"] + b["dz"] <= c.Lz + EPS

    for p in result.placements:
        assert p.min_x >= -EPS and p.min_y >= -EPS and p.min_z >= -EPS
        assert p.max_x <= c.Lx + EPS
        assert p.max_y <= c.Ly + EPS
        assert p.max_z <= c.Lz + EPS
        pid = p.placement_id.rsplit("_B", 1)[0]
        base = base_map[pid]
        base_top = base["z"] + base["dz"]
        assert p.min_z + EPS >= base_top
        if pid not in lowest_z_by_pallet or p.min_z < lowest_z_by_pallet[pid]:
            lowest_z_by_pallet[pid] = p.min_z

    # 每个托盘最底层箱底必须与托盘顶面严丝合缝
    for pid, min_box_z in lowest_z_by_pallet.items():
        base = base_map[pid]
        assert abs(min_box_z - (base["z"] + base["dz"])) <= 1e-4

    # 独立 O(N^2) 原箱两两零碰撞断言
    n = len(result.placements)
    for i in range(n):
        a = result.placements[i]
        for j in range(i + 1, n):
            b = result.placements[j]
            ox = min(a.max_x, b.max_x) - max(a.min_x, b.min_x)
            oy = min(a.max_y, b.max_y) - max(a.min_y, b.min_y)
            oz = min(a.max_z, b.max_z) - max(a.min_z, b.min_z)
            assert not (ox > EPS and oy > EPS and oz > EPS), f"碰撞: {a.placement_id} vs {b.placement_id}"


def test_standard_pallet_specs() -> None:
    """验证三种国际标准托盘参数准确无误。"""
    eur = STANDARD_PALLETS["EUR_EPAL"]
    us = STANDARD_PALLETS["US_GMA"]
    iso = STANDARD_PALLETS["ISO_1100"]
    assert (eur.length_m, eur.width_m, eur.base_height_m, eur.tare_weight_kg) == (1.20, 0.80, 0.144, 25.0)
    assert (us.length_m, us.width_m, us.base_height_m, us.tare_weight_kg) == (1.219, 1.016, 0.140, 22.0)
    assert (iso.length_m, iso.width_m, iso.base_height_m, iso.tare_weight_kg) == (1.10, 1.10, 0.140, 20.0)


def test_homogeneous_pallet_interlocking_odd_even_layers() -> None:
    """验证单品整托奇偶层自动 90° 水平旋转交错，且严守重量/高度/层数限制。"""
    # 0.40 x 0.20 在 EUR_EPAL (1.20 x 0.80) 上：0° 为 3x4=12，90° 为 6x2=12，完美交错
    sku = _make_sku("INTERLOCK", 0.40, 0.20, 0.25, weight_kg=10.0, qty=48, max_stack_layers=4)
    pallets, virtual_skus, unplaced = build_pallets(
        [sku], STANDARD_PALLETS["EUR_EPAL"], container_spec=_container_40hq(), allow_double_stack=True
    )
    assert unplaced == {}
    assert len(pallets) == 1 and len(virtual_skus) == 1
    plt = pallets[0]
    assert plt.is_homogeneous is True
    assert len(plt.local_placements) == 48
    assert plt.gross_weight_kg == pytest.approx(25.0 + 480.0)
    assert plt.gross_height_m <= compute_effective_max_height(STANDARD_PALLETS["EUR_EPAL"], _container_40hq(), True) + EPS

    layer_oris = {
        l_idx: {lp.orientation_name for lp in plt.local_placements if lp.layer_index == l_idx}
        for l_idx in range(4)
    }
    assert layer_oris[0] != layer_oris[1], "奇偶层应自动 90° 交错"
    assert layer_oris[0] == layer_oris[2]
    assert layer_oris[1] == layer_oris[3]


def test_mixed_residual_pallet_heavy_bottom_light_top() -> None:
    """验证尾数混托：重货铺下层、轻货铺上层，且不违背防倒压。"""
    heavy = _make_sku("HEAVY", 0.60, 0.40, 0.30, weight_kg=30.0, qty=4)
    light = _make_sku("LIGHT", 0.60, 0.40, 0.30, weight_kg=6.0, qty=4)
    pallets, _, unplaced = build_pallets(
        [heavy, light], STANDARD_PALLETS["EUR_EPAL"], container_spec=_container_40hq(),
        allow_double_stack=True, allow_mixed_residual=True,
    )
    assert unplaced == {}
    mix_pallets = [p for p in pallets if not p.is_homogeneous]
    assert len(mix_pallets) == 1
    mp = mix_pallets[0]
    heavy_zs = [lp.local_z for lp in mp.local_placements if lp.sku_id == "HEAVY"]
    light_zs = [lp.local_z for lp in mp.local_placements if lp.sku_id == "LIGHT"]
    assert max(heavy_zs) == pytest.approx(0.0)
    assert min(light_zs) >= 0.30 - EPS


def test_unwrap_pallet_90_degree_rotation_exact() -> None:
    """验证整托 90° 水平旋转后，原箱局部坐标精确刚体变换且无越界/碰撞。"""
    sku = _make_sku("ROT", 0.60, 0.40, 0.30, weight_kg=12.0, qty=8)
    pallets, _, _ = build_pallets([sku], STANDARD_PALLETS["EUR_EPAL"], allow_double_stack=False)
    built = pallets[0]
    assert built.gross_length_m == pytest.approx(1.20)
    assert built.gross_width_m == pytest.approx(0.80)

    # 构造一个发生 90° 旋转的整托 Placement（dx=0.80, dy=1.20）
    rotated_pl = Placement(
        placement_id="P_ROT_1",
        instance_id="I_ROT_1",
        sku_id=built.pallet_id,
        position=Point3D(x=1.50, y=0.50, z=0.0),
        orientation=Orientation3D(dx=0.80, dy=1.20, dz=built.gross_height_m, name="UPRIGHT_ROTATED", is_upright=True),
        weight_kg=built.gross_weight_kg,
        context=PlacementContext.MAIN_WALL,
        step_index=1,
    )
    boxes, base = unwrap_pallet_placement(rotated_pl, built, step_start=1)
    assert base["rotated_90"] is True
    assert base["isPalletBase"] is True
    assert (base["dx"], base["dy"], base["dz"]) == (0.80, 1.20, 0.144)
    assert len(boxes) == 8

    for b in boxes:
        assert b.min_x >= 1.50 - EPS and b.max_x <= 2.30 + EPS
        assert b.min_y >= 0.50 - EPS and b.max_y <= 1.70 + EPS
        assert b.min_z >= 0.144 - EPS and b.max_z <= built.gross_height_m + EPS
        assert (b.orientation.dx, b.orientation.dy) == (0.40, 0.60)


@pytest.mark.parametrize("pallet_code", ["EUR_EPAL", "US_GMA", "ISO_1100"])
def test_e2e_solve_palletized_three_standards(pallet_code: str) -> None:
    """端到端校验 EUR_EPAL / US_GMA / ISO_1100 完整装柜与几何零缺陷。"""
    container = _container_40hq()
    skus = [
        _make_sku("SKU_A", 0.50, 0.40, 0.30, weight_kg=15.0, qty=48),
        _make_sku("SKU_B", 0.35, 0.35, 0.25, weight_kg=8.0, qty=30),
        _make_sku("SKU_C", 0.40, 0.30, 0.25, weight_kg=5.0, qty=5),
    ]
    res = solve_palletized(
        container_spec=container,
        cargo_skus=skus,
        pallet_code=pallet_code,
        options={"time_budget_sec": 8.0},
        allow_double_stack=True,
        allow_mixed_residual=True,
    )
    assert res.pallet_spec.code == pallet_code
    assert res.utilization > 0.0
    assert res.validation_result is not None
    assert len(res.validation_result.bounds_violations) == 0
    assert len(res.validation_result.overlap_violations) == 0
    _assert_clean_geometry(res)


def test_e2e_double_stack_pallets_in_40hq() -> None:
    """端到端校验双层叠托：托高自动适配 <= 1.295m，且柜内实际产生第二层托盘。"""
    container = _container_40hq()
    # 构造足够多的标准轻中货托盘（EUR_EPAL 40HQ 单层最多约 24 托，36 托必须双层叠放）
    skus = [_make_sku("STACK_SKU", 0.40, 0.40, 0.35, weight_kg=10.0, qty=36 * 18)]
    res = solve_palletized(
        container_spec=container,
        cargo_skus=skus,
        pallet_code="EUR_EPAL",
        options={"time_budget_sec": 10.0},
        allow_double_stack=True,
        allow_mixed_residual=True,
    )
    _assert_clean_geometry(res)
    upper_pallets = [b for b in res.pallet_bases if b["z"] > 0.5]
    assert len(upper_pallets) > 0, "allow_double_stack=True 时 40HQ 应产生双层叠放托盘"
    for b in res.pallet_bases:
        assert b["gross_height_m"] <= (container.Lz - 0.10) / 2.0 + EPS
