"""
Composite Strip Builder for Solver V2 (OPT-01).

Core concept:
Enables multiple heterogeneous SKUs to stitch together along the container width (Y-axis)
within a given wall slice thickness (delta_x), maximizing lateral coverage from ~80% to ~92%+.
Computes stepped top surface profiles and headroom relay zones for vertical adaptation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from backend.solver_v2.domain.models import (
    BoxDim,
    CargoSKU,
    Orientation3D,
    OrientationSpec,
    Placement,
    PlacementContext,
    Point3D,
    UniversalCargoTensor,
)
from backend.solver_v2.geometry.aabb import DEFAULT_GEOM_EPSILON


@dataclass(frozen=True)
class SubColumnConfig:
    """Configuration for a single sub-column within a composite strip."""
    sku_id: str
    sku_name: str
    orientation_name: str
    dx: float
    dy: float
    dz: float
    nx: int
    ny: int
    nz: int
    total_cartons: int
    y_offset: float
    column_width: float
    column_depth: float
    column_height: float
    headroom: float
    weight_kg: float
    total_weight_kg: float
    tag: str = "MAIN_WALL"
    context: PlacementContext = PlacementContext.MAIN_WALL

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "sku_name": self.sku_name,
            "orientation_name": self.orientation_name,
            "dx": round(self.dx, 4),
            "dy": round(self.dy, 4),
            "dz": round(self.dz, 4),
            "nx": self.nx,
            "ny": self.ny,
            "nz": self.nz,
            "total_cartons": self.total_cartons,
            "y_offset": round(self.y_offset, 4),
            "column_width": round(self.column_width, 4),
            "column_depth": round(self.column_depth, 4),
            "column_height": round(self.column_height, 4),
            "headroom": round(self.headroom, 4),
            "weight_kg": round(self.weight_kg, 2),
            "total_weight_kg": round(self.total_weight_kg, 2),
            "tag": self.tag,
            "context": self.context.value if isinstance(self.context, PlacementContext) else str(self.context),
        }


@dataclass
class CompositeStripResult:
    """The constructed multi-SKU composite strip configuration."""
    columns: List[SubColumnConfig] = field(default_factory=list)
    total_width: float = 0.0
    target_width: float = 0.0
    y_coverage_ratio: float = 0.0
    delta_x: float = 0.0
    available_height: float = 0.0
    total_cartons: int = 0
    total_volume: float = 0.0
    total_weight_kg: float = 0.0
    stepped_heights: List[Tuple[float, float, float]] = field(default_factory=list)  # (y_start, y_end, height)
    headroom_profiles: List[Tuple[float, float, float]] = field(default_factory=list)  # (y_start, y_end, headroom)
    sku_counts: Dict[str, int] = field(default_factory=dict)
    is_valid: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_width": round(self.total_width, 4),
            "target_width": round(self.target_width, 4),
            "y_coverage_ratio": round(self.y_coverage_ratio, 4),
            "delta_x": round(self.delta_x, 4),
            "available_height": round(self.available_height, 4),
            "total_cartons": self.total_cartons,
            "total_volume": round(self.total_volume, 4),
            "total_weight_kg": round(self.total_weight_kg, 2),
            "stepped_heights": [
                [round(y0, 4), round(y1, 4), round(h, 4)]
                for y0, y1, h in self.stepped_heights
            ],
            "headroom_profiles": [
                [round(y0, 4), round(y1, 4), round(hr, 4)]
                for y0, y1, hr in self.headroom_profiles
            ],
            "sku_counts": dict(self.sku_counts),
            "columns": [c.to_dict() for c in self.columns],
            "is_valid": self.is_valid,
        }

    def instantiate_placements(
        self,
        start_x: float,
        start_y: float = 0.0,
        start_z: float = 0.0,
        step_offset: int = 0,
        placement_id_prefix: str = "plc",
    ) -> List[Placement]:
        """Instantiate concrete domain Placement objects for all items in the strip."""
        placements: List[Placement] = []
        step = step_offset
        for col in self.columns:
            for lz in range(col.nz):
                for rx in range(col.nx):
                    for cy in range(col.ny):
                        pos = Point3D(
                            x=round(start_x + rx * col.dx, 4),
                            y=round(start_y + col.y_offset + cy * col.dy, 4),
                            z=round(start_z + lz * col.dz, 4),
                        )
                        ori = Orientation3D(
                            dx=round(col.dx, 4),
                            dy=round(col.dy, 4),
                            dz=round(col.dz, 4),
                            name=col.orientation_name,
                            is_upright="UPRIGHT" in col.orientation_name,
                            is_flat="FLAT" in col.orientation_name,
                            is_side="SIDE" in col.orientation_name,
                        )
                        pid = f"{placement_id_prefix}_{step}_{col.sku_id}"
                        inst_id = f"inst_{col.sku_id}_{step}"
                        placements.append(
                            Placement(
                                placement_id=pid,
                                instance_id=inst_id,
                                sku_id=col.sku_id,
                                position=pos,
                                orientation=ori,
                                weight_kg=col.weight_kg,
                                context=col.context,
                                step_index=step,
                            )
                        )
                        step += 1
        return placements

    def instantiate_raw_dict(
        self,
        start_x: float,
        start_y: float = 0.0,
        start_z: float = 0.0,
        step_offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Instantiate dictionary format placements compatible with UnifiedSolver."""
        raw_list: List[Dict[str, Any]] = []
        step = step_offset
        for col in self.columns:
            for lz in range(col.nz):
                for rx in range(col.nx):
                    for cy in range(col.ny):
                        raw_list.append({
                            "sku_id": col.sku_id,
                            "x": round(start_x + rx * col.dx, 4),
                            "y": round(start_y + col.y_offset + cy * col.dy, 4),
                            "z": round(start_z + lz * col.dz, 4),
                            "dx": round(col.dx, 4),
                            "dy": round(col.dy, 4),
                            "dz": round(col.dz, 4),
                            "weight_kg": col.weight_kg,
                            "orientation": col.orientation_name,
                            "step": step,
                            "tag": col.tag,
                            "context": col.context.value if isinstance(col.context, PlacementContext) else str(col.context),
                        })
                        step += 1
        return raw_list


@dataclass(frozen=True)
class _CandidateOrientationOption:
    sku_id: str
    sku_name: str
    weight_kg: float
    dx: float
    dy: float
    dz: float
    orientation_name: str
    nx: int
    max_nz: int
    is_upright: bool
    is_flat: bool
    is_side: bool
    raw_sku: Any


class CompositeStripBuilder:
    """
    Builder engine for constructing high-coverage composite multi-SKU wall strips.
    """

    def __init__(
        self,
        geom_epsilon: float = DEFAULT_GEOM_EPSILON,
        default_margin_y: float = 0.01,
        default_margin_z: float = 0.04,
    ):
        self.geom_epsilon = geom_epsilon
        self.default_margin_y = default_margin_y
        self.default_margin_z = default_margin_z

    def build_strip(
        self,
        delta_x: float,
        target_width: float,
        available_height: float,
        cargo_pool: Sequence[Union[CargoSKU, UniversalCargoTensor]],
        remaining_qty: Optional[Dict[str, int]] = None,
        preferred_primary_sku: Optional[str] = None,
        context: PlacementContext = PlacementContext.MAIN_WALL,
        max_subcolumns: int = 8,
        allow_mixed_skus: bool = True,
    ) -> CompositeStripResult:
        """
        Builds a composite strip maximizing Y-axis coverage using Best-Fit-Decreasing
        and bounded combinatorial search.
        """
        if delta_x <= self.geom_epsilon or target_width <= self.geom_epsilon or available_height <= self.geom_epsilon:
            return CompositeStripResult(
                target_width=target_width,
                delta_x=delta_x,
                available_height=available_height,
                is_valid=False,
            )

        # 1. Normalize inventory and candidate options
        curr_rem_qty: Dict[str, int] = {}
        for c in cargo_pool:
            sku_id = getattr(c, "sku_id", "")
            if not sku_id:
                continue
            if remaining_qty is not None and sku_id in remaining_qty:
                curr_rem_qty[sku_id] = remaining_qty[sku_id]
            elif hasattr(c, "quantity") and hasattr(c.quantity, "required"):
                curr_rem_qty[sku_id] = c.quantity.required
            elif hasattr(c, "quantity_required"):
                curr_rem_qty[sku_id] = c.quantity_required
            else:
                curr_rem_qty[sku_id] = 1

        active_options = self._extract_eligible_orientations(
            cargo_pool=cargo_pool,
            delta_x=delta_x,
            target_width=target_width,
            available_height=available_height,
            remaining_qty=curr_rem_qty,
        )

        if not active_options:
            return CompositeStripResult(
                target_width=target_width,
                delta_x=delta_x,
                available_height=available_height,
                is_valid=False,
            )

        # 2. Generate candidate strip combinations
        # We try multiple strategies:
        # A. BFD Greedy with dy descending
        # B. Combinatorial beam search / subset search to find exact Y fit (>= 92% coverage)
        # C. Primary-SKU anchored BFD if preferred_primary_sku is specified
        candidates: List[CompositeStripResult] = []

        # Strategy A: BFD with standard dy-descending ordering
        cand_bfd = self._build_greedy_bfd_strip(
            options=active_options,
            target_width=target_width,
            delta_x=delta_x,
            available_height=available_height,
            inventory=curr_rem_qty,
            context=context,
            max_subcolumns=max_subcolumns,
            allow_mixed_skus=allow_mixed_skus,
        )
        if cand_bfd and cand_bfd.columns:
            candidates.append(cand_bfd)

        # Strategy A2/A3 (STAGE1-C2 条带候选多样化)：不同模数排序的 BFD 变体，
        # 让同一断面拥有"大模数占宽"与"小模数塞缝"两类可选带，由统一评分择优。
        for variant_order in ("area_desc", "dy_asc"):
            cand_variant = self._build_greedy_bfd_strip(
                options=active_options,
                target_width=target_width,
                delta_x=delta_x,
                available_height=available_height,
                inventory=curr_rem_qty,
                context=context,
                max_subcolumns=max_subcolumns,
                allow_mixed_skus=allow_mixed_skus,
                order=variant_order,
            )
            if cand_variant and cand_variant.columns:
                candidates.append(cand_variant)

        # Strategy B: Knapsack/Combinatorial optimization for near-perfect width packing
        cand_knapsack = self._build_combinatorial_strip(
            options=active_options,
            target_width=target_width,
            delta_x=delta_x,
            available_height=available_height,
            inventory=curr_rem_qty,
            context=context,
            max_subcolumns=max_subcolumns,
            allow_mixed_skus=allow_mixed_skus,
        )
        if cand_knapsack and cand_knapsack.columns:
            candidates.append(cand_knapsack)

        # Strategy C: Preferred primary SKU prioritized
        if preferred_primary_sku and allow_mixed_skus:
            cand_pref = self._build_primary_biased_strip(
                primary_sku_id=preferred_primary_sku,
                options=active_options,
                target_width=target_width,
                delta_x=delta_x,
                available_height=available_height,
                inventory=curr_rem_qty,
                context=context,
                max_subcolumns=max_subcolumns,
            )
            if cand_pref and cand_pref.columns:
                candidates.append(cand_pref)

        if not candidates:
            return CompositeStripResult(
                target_width=target_width,
                delta_x=delta_x,
                available_height=available_height,
                is_valid=False,
            )

        # Rank candidates by:
        # 1. Y-coverage ratio (highest)
        # 2. Total volume packed
        # 3. Industrial block contiguity (strongly prefer homogeneous single-SKU strips)
        def score_candidate(res: CompositeStripResult) -> float:
            cov = res.y_coverage_ratio
            vol = res.total_volume
            num_cols = len(res.columns)
            distinct_skus = len(res.sku_counts)
            homo_bonus = 35.0 if distinct_skus == 1 else 0.0
            pref_bonus = (
                20.0
                if (preferred_primary_sku and preferred_primary_sku in res.sku_counts)
                else 0.0
            )
            return cov * 1000.0 + vol * 50.0 + homo_bonus + pref_bonus - num_cols * 3.0 - distinct_skus * 12.0

        best_result = max(candidates, key=score_candidate)
        return best_result

    def _extract_eligible_orientations(
        self,
        cargo_pool: Sequence[Union[CargoSKU, UniversalCargoTensor]],
        delta_x: float,
        target_width: float,
        available_height: float,
        remaining_qty: Dict[str, int],
    ) -> List[_CandidateOrientationOption]:
        """Extract all legal orientation options satisfying bounding limits."""
        options: List[_CandidateOrientationOption] = []

        for c in cargo_pool:
            sku_id = getattr(c, "sku_id", "")
            if not sku_id or remaining_qty.get(sku_id, 0) <= 0:
                continue

            sku_name = getattr(c, "name", sku_id)
            weight_kg = getattr(c, "weight_kg", 0.0)

            # Determine max stacking layers
            max_stack = None
            if hasattr(c, "stacking_policy") and c.stacking_policy:
                max_stack = c.stacking_policy.max_stack_layers
            elif hasattr(c, "max_stack_layers"):
                max_stack = c.max_stack_layers

            must_floor = getattr(c, "must_be_on_floor", False) or getattr(getattr(c, "stacking_policy", None), "must_be_on_floor", False)
            allow_top = getattr(c, "allow_stacking_on_top", True)
            if hasattr(c, "stacking_policy") and c.stacking_policy and not c.stacking_policy.allow_stacking_on_top:
                allow_top = False

            max_bearing = getattr(c, "max_bearing_kg", None)
            if max_bearing is None and hasattr(c, "stacking_policy") and c.stacking_policy:
                max_bearing = getattr(c.stacking_policy, "max_bearing_kg", None)
            if max_bearing is not None:
                if max_bearing <= 0.0:
                    allow_top = False
                    max_stack = 1
                elif weight_kg > 0:
                    bearing_layers = 1 + int(max_bearing / max(1e-3, weight_kg))
                    max_stack = min(max_stack or 99, max(1, bearing_layers))

            if must_floor or not allow_top:
                max_stack = 1

            # Determine orientations
            oris: List[Tuple[str, float, float, float, bool, bool, bool]] = []
            if isinstance(c, UniversalCargoTensor):
                for o in c.orientations:
                    oris.append((o.name, o.dx, o.dy, o.dz, o.is_upright, o.is_flat, o.is_side))
            elif isinstance(c, CargoSKU):
                bx, by, bz = c.box.x, c.box.y, c.box.z
                policy = c.orientation_policy
                # Upright
                oris.append(("UPRIGHT_NORMAL", bx, by, bz, True, False, False))
                if abs(bx - by) > self.geom_epsilon:
                    oris.append(("UPRIGHT_ROTATED", by, bx, bz, True, False, False))
                if policy.allow_flat:
                    oris.append(("FLAT_NORMAL", bx, bz, by, False, True, False))
                    if abs(bx - bz) > self.geom_epsilon:
                        oris.append(("FLAT_ROTATED", bz, bx, by, False, True, False))
                if policy.allow_side:
                    oris.append(("SIDE_NORMAL", bz, by, bx, False, False, True))
                    if abs(bz - by) > self.geom_epsilon:
                        oris.append(("SIDE_ROTATED", by, bz, bx, False, False, True))
            else:
                # Generic object
                lx = getattr(c, "length", getattr(c, "x", 0.4))
                wy = getattr(c, "width", getattr(c, "y", 0.4))
                hz = getattr(c, "height", getattr(c, "z", 0.4))
                oris.append(("UPRIGHT_NORMAL", lx, wy, hz, True, False, False))

            for ori_name, dx, dy, dz, is_up, is_fl, is_sd in oris:
                if dx <= delta_x + self.geom_epsilon and dy <= target_width + self.geom_epsilon and dz <= available_height + self.geom_epsilon:
                    nx = max(1, int((delta_x + self.geom_epsilon) // dx))
                    max_nz = int((available_height + self.geom_epsilon) // dz)
                    if max_stack is not None and max_stack > 0:
                        max_nz = min(max_nz, max_stack)
                    max_nz = max(1, max_nz)

                    options.append(
                        _CandidateOrientationOption(
                            sku_id=sku_id,
                            sku_name=sku_name,
                            weight_kg=weight_kg,
                            dx=round(dx, 4),
                            dy=round(dy, 4),
                            dz=round(dz, 4),
                            orientation_name=ori_name,
                            nx=nx,
                            max_nz=max_nz,
                            is_upright=is_up,
                            is_flat=is_fl,
                            is_side=is_sd,
                            raw_sku=c,
                        )
                    )

        return options

    def _build_greedy_bfd_strip(
        self,
        options: List[_CandidateOrientationOption],
        target_width: float,
        delta_x: float,
        available_height: float,
        inventory: Dict[str, int],
        context: PlacementContext,
        max_subcolumns: int,
        allow_mixed_skus: bool,
        order: str = "dy_desc",
    ) -> Optional[CompositeStripResult]:
        """Greedy Best Fit Decreasing strip builder（STAGE1-C2: 可插拔排序，扩大条带候选多样性）。

        order 变体：
        - "dy_desc"   默认：大列宽优先，深度对齐次之
        - "area_desc" 大占地面积优先：优先用大模数占宽，抗碎片化
        - "dy_asc"    小列宽优先：优先塞满窄缝，减少剩余薄条
        """
        # Sort options: prioritize larger dy, then depth alignment with delta_x, then volume
        if order == "area_desc":
            sorted_opts = sorted(
                options,
                key=lambda o: (o.dx * o.dy, o.dy, (o.nx * o.dx) / delta_x, o.dx * o.dy * o.dz),
                reverse=True,
            )
        elif order == "dy_asc":
            sorted_opts = sorted(
                options,
                key=lambda o: (o.dy, -(o.dx * o.dy * o.dz)),
                reverse=False,
            )
        else:
            sorted_opts = sorted(
                options,
                key=lambda o: (o.dy, (o.nx * o.dx) / delta_x, o.dx * o.dy * o.dz),
                reverse=True,
            )

        rem_inv = dict(inventory)
        columns: List[SubColumnConfig] = []
        cur_y = 0.0
        primary_sku_id = sorted_opts[0].sku_id if sorted_opts else None

        for _ in range(max_subcolumns):
            rem_w = round(target_width - cur_y, 4)
            if rem_w <= self.geom_epsilon:
                break

            best_opt: Optional[_CandidateOrientationOption] = None
            best_ny: int = 0
            best_nz: int = 0

            for opt in sorted_opts:
                if not allow_mixed_skus and primary_sku_id and opt.sku_id != primary_sku_id:
                    continue
                avail_qty = rem_inv.get(opt.sku_id, 0)
                if avail_qty <= 0:
                    continue

                if opt.dy <= rem_w + self.geom_epsilon:
                    max_ny = int((rem_w + self.geom_epsilon) // opt.dy)
                    if max_ny < 1:
                        continue

                    # Try to fill full height or available qty
                    for ny in range(max_ny, 0, -1):
                        needed_per_layer = opt.nx * ny
                        if needed_per_layer <= 0:
                            continue
                        possible_nz = min(opt.max_nz, avail_qty // needed_per_layer)
                        if possible_nz >= 1:
                            best_opt = opt
                            best_ny = ny
                            best_nz = possible_nz
                            break
                    if best_opt:
                        break

            if not best_opt or best_ny == 0 or best_nz == 0:
                break

            total_items = best_opt.nx * best_ny * best_nz
            col_w = round(best_ny * best_opt.dy, 4)
            col_d = round(best_opt.nx * best_opt.dx, 4)
            col_h = round(best_nz * best_opt.dz, 4)
            headroom = round(max(0.0, available_height - col_h), 4)

            col = SubColumnConfig(
                sku_id=best_opt.sku_id,
                sku_name=best_opt.sku_name,
                orientation_name=best_opt.orientation_name,
                dx=best_opt.dx,
                dy=best_opt.dy,
                dz=best_opt.dz,
                nx=best_opt.nx,
                ny=best_ny,
                nz=best_nz,
                total_cartons=total_items,
                y_offset=round(cur_y, 4),
                column_width=col_w,
                column_depth=col_d,
                column_height=col_h,
                headroom=headroom,
                weight_kg=best_opt.weight_kg,
                total_weight_kg=round(total_items * best_opt.weight_kg, 2),
                tag="GAP_FILL" if best_opt.is_flat else "MAIN_WALL",
                context=context,
            )
            columns.append(col)
            rem_inv[best_opt.sku_id] -= total_items
            cur_y = round(cur_y + col_w, 4)

        return self._finalize_strip_result(columns, target_width, delta_x, available_height)

    def _build_combinatorial_strip(
        self,
        options: List[_CandidateOrientationOption],
        target_width: float,
        delta_x: float,
        available_height: float,
        inventory: Dict[str, int],
        context: PlacementContext,
        max_subcolumns: int,
        allow_mixed_skus: bool,
    ) -> Optional[CompositeStripResult]:
        """
        Combinatorial subset generation to achieve >92% (often 98-100%) Y coverage
        by finding optimal combinations of widths dy_1*ny_1 + dy_2*ny_2 + ... <= target_width.
        """
        # Deduplicate option geometries per SKU
        dedup_opts: List[_CandidateOrientationOption] = []
        seen_keys: Set[Tuple[str, float, float, float]] = set()
        for o in options:
            key = (o.sku_id, o.dx, o.dy, o.dz)
            if key not in seen_keys:
                seen_keys.add(key)
                dedup_opts.append(o)

        best_combo: List[Tuple[_CandidateOrientationOption, int, int]] = []
        best_width = 0.0
        best_volume = 0.0

        # Recursive bounded search / beam search over combinations
        # State: (current_y, combo_list, remaining_inv_dict)
        def search(
            idx: int,
            current_y: float,
            current_combo: List[Tuple[_CandidateOrientationOption, int, int]],
            rem_inv: Dict[str, int],
        ):
            nonlocal best_combo, best_width, best_volume

            rem_w = round(target_width - current_y, 4)
            if rem_w < self.geom_epsilon or len(current_combo) >= max_subcolumns or idx >= len(dedup_opts):
                # Evaluate current configuration
                cur_w = round(sum(o.dy * ny for o, ny, _ in current_combo), 4)
                cur_vol = sum((o.dx * o.nx) * (o.dy * ny) * (o.dz * nz) for o, ny, nz in current_combo)
                if cur_w > best_width + 1e-4 or (abs(cur_w - best_width) <= 1e-4 and cur_vol > best_volume):
                    best_width = cur_w
                    best_volume = cur_vol
                    best_combo = list(current_combo)
                return

            opt = dedup_opts[idx]
            avail = rem_inv.get(opt.sku_id, 0)

            # Option 1: Try skipping this option
            search(idx + 1, current_y, current_combo, rem_inv)

            # Option 2: Try using ny = 1..max_ny of this option
            if avail > 0 and opt.dy <= rem_w + self.geom_epsilon:
                max_ny = min(int((rem_w + self.geom_epsilon) // opt.dy), 10)
                for ny in range(max_ny, 0, -1):
                    needed_per_layer = opt.nx * ny
                    if needed_per_layer <= 0:
                        continue
                    nz = min(opt.max_nz, avail // needed_per_layer)
                    if nz >= 1:
                        total_needed = needed_per_layer * nz
                        new_inv = dict(rem_inv)
                        new_inv[opt.sku_id] -= total_needed
                        new_y = round(current_y + ny * opt.dy, 4)
                        
                        current_combo.append((opt, ny, nz))
                        if not allow_mixed_skus:
                            # If single SKU only, evaluate immediately
                            cur_w = round(sum(o.dy * c_ny for o, c_ny, _ in current_combo), 4)
                            cur_vol = sum((o.dx * o.nx) * (o.dy * c_ny) * (o.dz * c_nz) for o, c_ny, c_nz in current_combo)
                            if cur_w > best_width:
                                best_width = cur_w
                                best_volume = cur_vol
                                best_combo = list(current_combo)
                        else:
                            search(idx + 1, new_y, current_combo, new_inv)
                        current_combo.pop()

        search(0, 0.0, [], dict(inventory))

        if not best_combo:
            return None

        # Build columns from best combination
        columns: List[SubColumnConfig] = []
        cur_y = 0.0
        for opt, ny, nz in best_combo:
            total_items = opt.nx * ny * nz
            col_w = round(ny * opt.dy, 4)
            col_d = round(opt.nx * opt.dx, 4)
            col_h = round(nz * opt.dz, 4)
            headroom = round(max(0.0, available_height - col_h), 4)

            columns.append(
                SubColumnConfig(
                    sku_id=opt.sku_id,
                    sku_name=opt.sku_name,
                    orientation_name=opt.orientation_name,
                    dx=opt.dx,
                    dy=opt.dy,
                    dz=opt.dz,
                    nx=opt.nx,
                    ny=ny,
                    nz=nz,
                    total_cartons=total_items,
                    y_offset=round(cur_y, 4),
                    column_width=col_w,
                    column_depth=col_d,
                    column_height=col_h,
                    headroom=headroom,
                    weight_kg=opt.weight_kg,
                    total_weight_kg=round(total_items * opt.weight_kg, 2),
                    tag="GAP_FILL" if opt.is_flat else "MAIN_WALL",
                    context=context,
                )
            )
            cur_y = round(cur_y + col_w, 4)

        return self._finalize_strip_result(columns, target_width, delta_x, available_height)

    def _build_primary_biased_strip(
        self,
        primary_sku_id: str,
        options: List[_CandidateOrientationOption],
        target_width: float,
        delta_x: float,
        available_height: float,
        inventory: Dict[str, int],
        context: PlacementContext,
        max_subcolumns: int,
    ) -> Optional[CompositeStripResult]:
        """Places primary SKU first across Y, then fills remaining width with companion SKUs."""
        primary_opts = [o for o in options if o.sku_id == primary_sku_id]
        companion_opts = [o for o in options if o.sku_id != primary_sku_id]

        if not primary_opts:
            return None

        primary_opts.sort(key=lambda o: (o.dy, o.dx * o.dy * o.dz), reverse=True)
        companion_opts.sort(key=lambda o: (o.dy, o.dx * o.dy * o.dz), reverse=True)

        rem_inv = dict(inventory)
        columns: List[SubColumnConfig] = []
        cur_y = 0.0

        # Step 1: Place primary SKU
        p_opt = primary_opts[0]
        p_avail = rem_inv.get(primary_sku_id, 0)
        if p_avail > 0 and p_opt.dy <= target_width + self.geom_epsilon:
            max_ny = int((target_width + self.geom_epsilon) // p_opt.dy)
            chosen_ny = 0
            chosen_nz = 0
            for ny in range(max_ny, 0, -1):
                needed_layer = p_opt.nx * ny
                if needed_layer <= 0:
                    continue
                nz = min(p_opt.max_nz, p_avail // needed_layer)
                if nz >= 1:
                    chosen_ny = ny
                    chosen_nz = nz
                    break

            if chosen_ny > 0 and chosen_nz > 0:
                p_items = p_opt.nx * chosen_ny * chosen_nz
                p_w = round(chosen_ny * p_opt.dy, 4)
                p_d = round(p_opt.nx * p_opt.dx, 4)
                p_h = round(chosen_nz * p_opt.dz, 4)
                columns.append(
                    SubColumnConfig(
                        sku_id=p_opt.sku_id,
                        sku_name=p_opt.sku_name,
                        orientation_name=p_opt.orientation_name,
                        dx=p_opt.dx,
                        dy=p_opt.dy,
                        dz=p_opt.dz,
                        nx=p_opt.nx,
                        ny=chosen_ny,
                        nz=chosen_nz,
                        total_cartons=p_items,
                        y_offset=0.0,
                        column_width=p_w,
                        column_depth=p_d,
                        column_height=p_h,
                        headroom=round(max(0.0, available_height - p_h), 4),
                        weight_kg=p_opt.weight_kg,
                        total_weight_kg=round(p_items * p_opt.weight_kg, 2),
                        tag="MAIN_WALL",
                        context=context,
                    )
                )
                rem_inv[primary_sku_id] -= p_items
                cur_y = p_w

        # Step 2: Fill remainder width with companion SKUs
        for _ in range(max_subcolumns - 1):
            rem_w = round(target_width - cur_y, 4)
            if rem_w <= self.geom_epsilon:
                break

            best_c_opt = None
            best_c_ny = 0
            best_c_nz = 0

            for c_opt in companion_opts:
                c_avail = rem_inv.get(c_opt.sku_id, 0)
                if c_avail <= 0 or c_opt.dy > rem_w + self.geom_epsilon:
                    continue
                max_ny = int((rem_w + self.geom_epsilon) // c_opt.dy)
                for ny in range(max_ny, 0, -1):
                    needed_layer = c_opt.nx * ny
                    if needed_layer <= 0:
                        continue
                    nz = min(c_opt.max_nz, c_avail // needed_layer)
                    if nz >= 1:
                        best_c_opt = c_opt
                        best_c_ny = ny
                        best_c_nz = nz
                        break
                if best_c_opt:
                    break

            if not best_c_opt or best_c_ny == 0 or best_c_nz == 0:
                break

            c_items = best_c_opt.nx * best_c_ny * best_c_nz
            c_w = round(best_c_ny * best_c_opt.dy, 4)
            c_d = round(best_c_opt.nx * best_c_opt.dx, 4)
            c_h = round(best_c_nz * best_c_opt.dz, 4)
            columns.append(
                SubColumnConfig(
                    sku_id=best_c_opt.sku_id,
                    sku_name=best_c_opt.sku_name,
                    orientation_name=best_c_opt.orientation_name,
                    dx=best_c_opt.dx,
                    dy=best_c_opt.dy,
                    dz=best_c_opt.dz,
                    nx=best_c_opt.nx,
                    ny=best_c_ny,
                    nz=best_c_nz,
                    total_cartons=c_items,
                    y_offset=round(cur_y, 4),
                    column_width=c_w,
                    column_depth=c_d,
                    column_height=c_h,
                    headroom=round(max(0.0, available_height - c_h), 4),
                    weight_kg=best_c_opt.weight_kg,
                    total_weight_kg=round(c_items * best_c_opt.weight_kg, 2),
                    tag="GAP_FILL" if best_c_opt.is_flat else "MAIN_WALL",
                    context=context,
                )
            )
            rem_inv[best_c_opt.sku_id] -= c_items
            cur_y = round(cur_y + c_w, 4)

        return self._finalize_strip_result(columns, target_width, delta_x, available_height)

    def _finalize_strip_result(
        self,
        columns: List[SubColumnConfig],
        target_width: float,
        delta_x: float,
        available_height: float,
    ) -> CompositeStripResult:
        """Calculates aggregate metrics, stepped heights, and headroom profiles."""
        if not columns:
            return CompositeStripResult(
                target_width=target_width,
                delta_x=delta_x,
                available_height=available_height,
                is_valid=False,
            )

        total_w = round(sum(c.column_width for c in columns), 4)
        cov_ratio = round(total_w / target_width, 4) if target_width > 0 else 0.0
        total_cartons = sum(c.total_cartons for c in columns)
        total_vol = sum(c.total_cartons * (c.dx * c.dy * c.dz) for c in columns)
        total_wt = sum(c.total_weight_kg for c in columns)

        stepped_heights: List[Tuple[float, float, float]] = []
        headroom_profiles: List[Tuple[float, float, float]] = []
        sku_counts: Dict[str, int] = {}

        for c in columns:
            y0 = round(c.y_offset, 4)
            y1 = round(c.y_offset + c.column_width, 4)
            stepped_heights.append((y0, y1, round(c.column_height, 4)))
            headroom_profiles.append((y0, y1, round(c.headroom, 4)))
            sku_counts[c.sku_id] = sku_counts.get(c.sku_id, 0) + c.total_cartons

        return CompositeStripResult(
            columns=columns,
            total_width=total_w,
            target_width=target_width,
            y_coverage_ratio=cov_ratio,
            delta_x=delta_x,
            available_height=available_height,
            total_cartons=total_cartons,
            total_volume=round(total_vol, 4),
            total_weight_kg=round(total_wt, 2),
            stepped_heights=stepped_heights,
            headroom_profiles=headroom_profiles,
            sku_counts=sku_counts,
            is_valid=True,
        )


@dataclass(frozen=True)
class OrientationVariant:
    """A concrete geometric orientation candidate for an SKU."""
    sku_id: str
    sku_name: str
    ori_name: str
    dx: float               # longitudinal thickness (X-axis)
    dy: float               # lateral width (Y-axis)
    dz: float               # vertical height (Z-axis)
    weight_kg: float
    max_stack: int          # stacking layer limit
    is_upright: bool
    is_flat: bool
    is_side: bool
    is_slender: bool        # True if thin / high aspect ratio (dx < 0.20 or dz/dx > 2.2)
    zone_preference: Any = None
    is_elastic: bool = False
    must_be_on_floor: bool = False
    allow_stacking_on_top: bool = True


@dataclass
class PatternColumnSpec:
    """A single column specification within a section wall pattern."""
    variant: OrientationVariant
    num_cols_y: int         # number of carton columns across Y
    num_rows_x: int         # number of carton rows along X (dx * num_rows_x ≈ target_depth)
    num_layers_z: int       # vertical stack layers along Z
    y_start: float          # starting Y coordinate in container
    col_width: float        # num_cols_y * variant.dy
    col_depth: float        # num_rows_x * variant.dx
    col_height: float       # num_layers_z * variant.dz
    total_cartons: int      # num_cols_y * num_rows_x * num_layers_z
    total_weight_kg: float
    # 复合图案中的前向支撑列：相对 pat_start_x 的 X 偏移；普通墙列为 0。
    x_offset: float = 0.0


@dataclass
class SectionWallPattern:
    """A complete flush-faced cross-section wall pattern."""
    pattern_id: str
    columns: List[PatternColumnSpec]
    total_width: float      # sum of col_width across Y
    flush_depth: float      # target advance depth (max col_depth)
    min_col_depth: float    # minimum col_depth (for depth alignment check)
    depth_alignment_ratio: float  # min_col_depth / flush_depth
    coverage_ratio: float   # total_width / container_width
    score: float            # composite fitness score
    has_slender_columns: bool
    sku_counts: Dict[str, int] = field(default_factory=dict)
    # >0 表示该图案核心墙前方带一列稳定支撑墙；值为主墙前表面相对 pat_start_x 的偏移。
    support_depth: float = 0.0
    support_sku_id: str = ""


class WidthPatternEngine:
    """
    Exact Width Pattern Generator using Combinatorial Knapsack & Depth Synchronization.
    """

    def __init__(
        self,
        container_width: float = 2.350,
        container_height: float = 2.690,
        container_length: float = 12.024,
        geom_epsilon: float = 1e-4,
    ):
        self.cW = container_width
        self.cH = container_height
        self.cL = container_length
        self.geom_epsilon = geom_epsilon

    def extract_orientation_variants(
        self,
        cargo_pool: Sequence[Union[CargoSKU, UniversalCargoTensor]],
        remaining_qty: Dict[str, int],
        max_depth_limit: float = 1.20,
    ) -> List[OrientationVariant]:
        """Expands all legal orientation variants for available SKUs."""
        variants: List[OrientationVariant] = []

        for c in cargo_pool:
            sku_id = getattr(c, "sku_id", "")
            if not sku_id or remaining_qty.get(sku_id, 0) <= 0:
                continue

            sku_name = getattr(c, "name", sku_id)
            weight_kg = getattr(c, "weight_kg", 0.0)
            is_elastic = getattr(c, "is_elastic", False)
            c_zp = getattr(c, "zone_preference", None)

            max_stack = 99
            if hasattr(c, "max_stack_layers") and c.max_stack_layers:
                max_stack = c.max_stack_layers
            elif hasattr(c, "stacking_policy") and c.stacking_policy and c.stacking_policy.max_stack_layers:
                max_stack = c.stacking_policy.max_stack_layers

            must_floor = getattr(c, "must_be_on_floor", False) or getattr(getattr(c, "stacking_policy", None), "must_be_on_floor", False)
            allow_top = getattr(c, "allow_stacking_on_top", True)
            if hasattr(c, "stacking_policy") and c.stacking_policy and not c.stacking_policy.allow_stacking_on_top:
                allow_top = False

            max_bearing = getattr(c, "max_bearing_kg", None)
            if max_bearing is None and hasattr(c, "stacking_policy") and c.stacking_policy:
                max_bearing = getattr(c.stacking_policy, "max_bearing_kg", None)
            if max_bearing is not None:
                if max_bearing <= 0.0:
                    allow_top = False
                    max_stack = 1
                elif weight_kg > 0:
                    bearing_layers = 1 + int(max_bearing / max(1e-3, weight_kg))
                    max_stack = min(max_stack, max(1, bearing_layers))

            if must_floor or not allow_top:
                max_stack = 1

            oris_raw: List[Tuple[str, float, float, float, bool, bool, bool]] = []
            if isinstance(c, UniversalCargoTensor):
                for o in c.orientations:
                    oris_raw.append((o.name, o.dx, o.dy, o.dz, o.is_upright, o.is_flat, o.is_side))
            elif isinstance(c, CargoSKU):
                bx, by, bz = c.box.x, c.box.y, c.box.z
                oris_raw.append(("UPRIGHT_NORMAL", bx, by, bz, True, False, False))
                if abs(bx - by) > self.geom_epsilon:
                    oris_raw.append(("UPRIGHT_ROTATED", by, bx, bz, True, False, False))
                if c.orientation_policy.allow_flat:
                    oris_raw.append(("FLAT_NORMAL", bx, bz, by, False, True, False))
                    if abs(bx - bz) > self.geom_epsilon:
                        oris_raw.append(("FLAT_ROTATED", bz, bx, by, False, True, False))
            else:
                lx = getattr(c, "length", getattr(c, "x", 0.4))
                wy = getattr(c, "width", getattr(c, "y", 0.4))
                hz = getattr(c, "height", getattr(c, "z", 0.4))
                oris_raw.append(("UPRIGHT_NORMAL", lx, wy, hz, True, False, False))
                if abs(lx - wy) > self.geom_epsilon:
                    oris_raw.append(("UPRIGHT_ROTATED", wy, lx, hz, True, False, False))

            for ori_name, dx, dy, dz, is_up, is_fl, is_sd in oris_raw:
                if dy > self.cW or dz > (self.cH - 0.04) or dx > max_depth_limit:
                    continue

                # Rigorous dimensionless overturning aspect ratio: column height / base depth
                # If maximum possible stack height divided by single-box depth along X exceeds critical threshold (2.2),
                # it is tagged as potentially slender, to be evaluated dynamically by column depth r*dx in actual patterns.
                estimated_col_h = min(max_stack * dz, self.cH)
                is_slender = (estimated_col_h / max(1e-4, dx)) > 2.2

                variants.append(
                    OrientationVariant(
                        sku_id=sku_id,
                        sku_name=sku_name,
                        ori_name=ori_name,
                        dx=round(dx, 4),
                        dy=round(dy, 4),
                        dz=round(dz, 4),
                        weight_kg=weight_kg,
                        max_stack=max_stack,
                        is_upright=is_up,
                        is_flat=is_fl,
                        is_side=is_sd,
                        is_slender=is_slender,
                        zone_preference=c_zp,
                        is_elastic=is_elastic,
                        must_be_on_floor=bool(must_floor),
                        allow_stacking_on_top=bool(allow_top),
                    )
                )

        return variants

    def generate_patterns(
        self,
        variants: List[OrientationVariant],
        remaining_qty: Dict[str, int],
        available_x: float,
        target_width: Optional[float] = None,
        excluded_pattern_ids: Optional[Set[str]] = None,
        support_variants: Optional[Sequence[OrientationVariant]] = None,
        preferred_sku_ids: Optional[Set[str]] = None,
        prefer_single_sku: bool = False,
        prefer_deep_x: bool = False,
        max_2sku_sync: Optional[float] = None,
        reserve_top_for_low_bearing: Optional[Tuple[float, float, Set[str]]] = None,
    ) -> List[SectionWallPattern]:
        """Generates candidate SectionWallPatterns filling target_width with depth synchronization.

        support_variants:
          - None: 历史路径，不生成前向支撑列（基准/默认路径完全不变）。
          - 列表（可为空）: 开启“同图案延迟审计”。含前排倾覆风险列的图案会
            在主墙前方追加一列稳定支撑墙；无法提供支撑的风险图案会被丢弃，
            绝不让无支撑的 SUSPECT 进入交付。
        """
        if target_width is None:
            target_width = self.cW
        if excluded_pattern_ids is None:
            excluded_pattern_ids = set()

        if not variants or target_width < 0.20:
            return []

        support_enabled = support_variants is not None
        support_pool = [
            v for v in (support_variants or [])
            if remaining_qty.get(v.sku_id, 0) > 0
        ]

        unique_variants: List[OrientationVariant] = []
        seen_geo: Set[Tuple[str, float, float, float]] = set()
        for v in variants:
            key = (v.sku_id, v.dx, v.dy, v.dz)
            if key not in seen_geo and remaining_qty.get(v.sku_id, 0) > 0:
                seen_geo.add(key)
                unique_variants.append(v)

        # 刚性优先 + 必须落地优先 + 剩余总体积降序：防止大底面刚性 SKU 被截断饿死
        unique_variants.sort(
            key=lambda v: (
                1 if v.is_elastic else 0,
                0 if v.must_be_on_floor else 1,
                -(v.dx * v.dy * v.dz * remaining_qty.get(v.sku_id, 0)),
            )
        )

        eff_h = max(0.1, self.cH - 0.04)
        patterns: List[SectionWallPattern] = []

        # 1. Single-SKU Patterns
        for v in unique_variants:
            avail_q = remaining_qty.get(v.sku_id, 0)
            if avail_q <= 0 or v.dy > target_width:
                continue

            max_cols = int(target_width // v.dy)
            # 只有“风险核心 + 可提供支撑”的组合才允许低覆盖尾数墙；
            # 普通图案仍保持 0.70 覆盖率下限。
            _risk_core = self._is_tipping_risky_variant(v)
            _cov_floor = 0.15 if (support_enabled and support_pool and _risk_core) else 0.70
            for cols in range(max_cols, 0, -1):
                col_w = round(cols * v.dy, 4)
                cov = col_w / target_width
                if cov < _cov_floor:
                    break

                max_layers = min(v.max_stack, int(eff_h // v.dz))
                if max_layers < 1:
                    continue

                max_rows_x = min(4, max(1, int(available_x // v.dx)))
                for rows in range(max_rows_x, 0, -1):
                    needed = cols * rows * max_layers
                    layers = max_layers
                    if needed > avail_q:
                        # 严禁为了凑多排(rows>1)而把可叠多层货物摊矮浪费地板与顶部净空：
                        # 例如 300 箱应建 2 排满 17 层 + 1 排 16 层，绝不摊成 4 排 12 层矮墙。
                        if rows > 1 and max_layers >= 2:
                            continue
                        layers = max(1, avail_q // (cols * rows))
                    actual_needed = cols * rows * layers
                    if actual_needed <= 0 or actual_needed > avail_q:
                        continue

                    col_spec = PatternColumnSpec(
                        variant=v,
                        num_cols_y=cols,
                        num_rows_x=rows,
                        num_layers_z=layers,
                        y_start=0.0,
                        col_width=col_w,
                        col_depth=round(rows * v.dx, 4),
                        col_height=round(layers * v.dz, 4),
                        total_cartons=actual_needed,
                        total_weight_kg=round(actual_needed * v.weight_kg, 2),
                    )

                    pid = f"PAT_S_{v.sku_id}_{v.ori_name}_C{cols}_R{rows}_L{layers}"
                    if pid in excluded_pattern_ids:
                        continue

                    packed_vol = col_w * col_spec.col_depth * col_spec.col_height
                    # 按实际墙高计算墙内空腔（而非全高 eff_h），避免冤杀单层禁顶叠/落地件
                    wall_h_s = max(0.05, col_spec.col_height)
                    void_vol = max(0.0, col_spec.col_depth * target_width * wall_h_s - packed_vol)
                    # 工业级同质三维块奖励：高宽幅单 SKU 整墙（对齐度天然 1.0）获得与双 SKU 对齐等价的基准分，
                    # 避免低覆盖单 SKU 墙挤掉 96%+ 覆盖的双 SKU 齐平墙；门区额外加强单 SKU 整块权重。
                    _cont_bonus = 24.0 if (preferred_sku_ids and v.sku_id in preferred_sku_ids) else 0.0
                    _side_gap_s = max(0.0, target_width - col_w)
                    _homo_base = 42.0 if cov >= 0.93 else (34.0 if cov >= 0.88 else (24.0 if cov >= 0.82 else 16.0))
                    # 非门区单 SKU 墙若在侧壁留下 0.10~0.18m 尴尬窄缝（常见薄箱难塞入但肉眼可见），
                    # 适度下调独占加分，让高覆盖混装墙（如 97%+ 满宽）自然胜出消除侧壁长条空腔。
                    if not prefer_single_sku and 0.10 <= _side_gap_s < 0.18:
                        _side_gap_pen = 12.0
                    else:
                        _side_gap_pen = 18.0 * max(0.0, _side_gap_s - 0.16) if _side_gap_s >= 0.18 else 0.0
                    _homo_wall_bonus = _homo_base - _side_gap_pen + (42.0 if prefer_single_sku else 0.0)
                    # 门区竖立大 dx 纵深旋转奖励：门开稳定/台阶模式下优先选择 (4/3)*dx >= dz 的抗倾覆竖立朝向；
                    # 仅在贴门端（available_x <= 0.90）对薄边施加硬惩罚，中前段门墙允许薄边做尾数紧凑收口。
                    _deep_x_bonus = 0.0
                    if prefer_deep_x:
                        _safe_h_ratio = ((4.0 / 3.0) * v.dx) / max(0.05, v.dz)
                        if _safe_h_ratio >= 1.0 - 1e-4:
                            _deep_x_bonus = 48.0 + min(30.0, v.dx * 30.0)
                        elif available_x <= 0.90:
                            _deep_x_bonus = -75.0
                        else:
                            _deep_x_bonus = -10.0
                    # 非门区层高充盈奖励：尾数建墙时优先把可叠多层货叠满至 max_layers（如 0.28m 深 × 3 层），
                    # 避免为了凑宽幅而摊成 1 层矮饼（如 0.49m 深 × 1 层）白白拉长主区纵深。
                    _layer_fill_bonus = (
                        35.0 * (layers / max(1, max_layers))
                        if (not prefer_single_sku and max_layers >= 2)
                        else 0.0
                    )
                    # 承重封顶单 SKU 矮墙惩罚：与 Pair-SKU 对齐，防止低承重 SKU 独占地板锁死上方 >45% 净空
                    _single_bearing_pen = (
                        95.0
                        if (not prefer_single_sku and v.max_stack < 99 and not v.must_be_on_floor
                            and (v.max_stack * v.dz) < 0.55 * eff_h)
                        else 0.0
                    )
                    score = (
                        cov * 70.0
                        + _homo_wall_bonus
                        + _cont_bonus
                        + _deep_x_bonus
                        + _layer_fill_bonus
                        - _single_bearing_pen
                        + packed_vol * 20.0
                        - void_vol * 15.0
                        + (15.0 if (v.must_be_on_floor and v.allow_stacking_on_top) else 0.0)
                        + (10.0 if not v.is_slender else 0.0)
                    )
                    pat = SectionWallPattern(
                        pattern_id=pid,
                        columns=[col_spec],
                        total_width=col_w,
                        flush_depth=col_spec.col_depth,
                        min_col_depth=col_spec.col_depth,
                        depth_alignment_ratio=1.0,
                        coverage_ratio=round(cov, 4),
                        score=round(score, 4),
                        has_slender_columns=v.is_slender,
                        sku_counts={v.sku_id: actual_needed},
                    )
                    patterns.append(pat)

        # 1.5 同 SKU 0°/90° 竖立混合拼宽块（Mixed-Yaw Homogeneous Wall）
        # 同一 SKU 两种等高竖立朝向（dx/dy 互换，dz 完全相同）沿 Y 轴混合拼满 cW：
        # 天然等高（顶面平齐可整片补顶）、纯色同 SKU（0 增加 SKU 碎片数），大幅消除侧壁空腔。
        _upright_by_sku: Dict[str, List[OrientationVariant]] = {}
        for v in unique_variants:
            if v.is_upright and v.dy <= target_width:
                _upright_by_sku.setdefault(v.sku_id, []).append(v)

        _upright_items = list(_upright_by_sku.items())
        # 超多 SKU 场景（如 81-SKU）仅对高体积头部 SKU 生成混合拼宽墙，保障求解吞吐与防饥饿
        if len(_upright_items) > 25:
            _upright_items.sort(
                key=lambda kv: -(
                    kv[1][0].dx * kv[1][0].dy * kv[1][0].dz * remaining_qty.get(kv[0], 0)
                )
            )
            _upright_items = _upright_items[:12]

        for sid, sku_vars in _upright_items:
            if len(sku_vars) < 2:
                continue
            avail_q = remaining_qty.get(sid, 0)
            if avail_q < 2:
                continue
            # 找出等高且 dx/dy 不同的竖立朝向对（宽边在前的 v_a 与窄边在前的 v_b）
            for ia in range(len(sku_vars)):
                va = sku_vars[ia]
                for ib in range(ia + 1, len(sku_vars)):
                    vb = sku_vars[ib]
                    if abs(va.dz - vb.dz) > 1e-4 or abs(va.dy - vb.dy) <= 1e-3:
                        continue
                    # 门区安全模式下，避免引入在门端单层都不稳的极薄边列
                    if prefer_deep_x and (
                        ((4.0 / 3.0) * va.dx < va.dz - 1e-4)
                        or ((4.0 / 3.0) * vb.dx < vb.dz - 1e-4)
                    ):
                        continue
                    # 允许多排薄边对齐宽边深度（例如 3*0.530=1.590 对齐 2*0.833=1.666 对齐度 95.4%，
                    # 或 5*0.188=0.940 对齐 1*0.978），消除侧壁 ~0.2m 残缝。
                    max_sync_x = min(available_x, 1.75)
                    r_a, r_b, sync_d, min_d, align_r = self._find_depth_synchronization(
                        va.dx, vb.dx, max_sync_x, max_rows_cap=10
                    )
                    if align_r < 0.78:
                        continue
                    lz_max = min(va.max_stack, vb.max_stack, int(eff_h // va.dz))
                    if lz_max < 1:
                        continue
                    best_single_cov = max(
                        (int(target_width // va.dy) * va.dy) / target_width,
                        (int(target_width // vb.dy) * vb.dy) / target_width,
                    )
                    mixed_best: List[SectionWallPattern] = []
                    max_ca = min(15, int(target_width // va.dy))
                    for ca in range(1, max_ca + 1):
                        wa = round(ca * va.dy, 4)
                        rem_w = round(target_width - wa, 4)
                        if rem_w < vb.dy - self.geom_epsilon:
                            break
                        cb = min(15, int((rem_w + self.geom_epsilon) // vb.dy))
                        if cb < 1:
                            continue
                        wb = round(cb * vb.dy, 4)
                        tot_w = round(wa + wb, 4)
                        cov = tot_w / target_width
                        # 仅保留高覆盖（>=0.88）或明显优于单一朝向覆盖（+0.025）的混合拼宽墙
                        if cov < 0.88 and cov < best_single_cov + 0.025:
                            continue
                        per_layer_need = ca * r_a + cb * r_b
                        if per_layer_need <= 0 or per_layer_need > avail_q:
                            continue
                        lz = min(lz_max, avail_q // per_layer_need)
                        if lz < 1:
                            continue
                        # 同理：多排混合拼宽墙不得因货量不足把层高摊矮超过 1 层
                        if (r_a > 1 or r_b > 1) and lz_max >= 3 and lz < lz_max - 1:
                            continue
                        tot_a = ca * r_a * lz
                        tot_b = cb * r_b * lz
                        tot_all = tot_a + tot_b
                        if tot_all > avail_q:
                            continue
                        pid = (
                            f"PAT_MY_{sid}_{va.ori_name}_C{ca}_R{r_a}"
                            f"+{vb.ori_name}_C{cb}_R{r_b}_L{lz}"
                        )
                        if pid in excluded_pattern_ids:
                            continue
                        col_a = PatternColumnSpec(
                            variant=va,
                            num_cols_y=ca,
                            num_rows_x=r_a,
                            num_layers_z=lz,
                            y_start=0.0,
                            col_width=wa,
                            col_depth=round(r_a * va.dx, 4),
                            col_height=round(lz * va.dz, 4),
                            total_cartons=tot_a,
                            total_weight_kg=round(tot_a * va.weight_kg, 2),
                        )
                        col_b = PatternColumnSpec(
                            variant=vb,
                            num_cols_y=cb,
                            num_rows_x=r_b,
                            num_layers_z=lz,
                            y_start=wa,
                            col_width=wb,
                            col_depth=round(r_b * vb.dx, 4),
                            col_height=round(lz * vb.dz, 4),
                            total_cartons=tot_b,
                            total_weight_kg=round(tot_b * vb.weight_kg, 2),
                        )
                        packed_vol = (
                            col_a.col_width * col_a.col_depth * col_a.col_height
                            + col_b.col_width * col_b.col_depth * col_b.col_height
                        )
                        wall_h = max(0.05, col_a.col_height)
                        void_vol = max(0.0, sync_d * target_width * wall_h - packed_vol)
                        _cont_b = 24.0 if (preferred_sku_ids and sid in preferred_sku_ids) else 0.0
                        _full_h_bonus = 18.0 if (col_a.col_height >= eff_h * 0.80) else 0.0
                        _my_side_gap = max(0.0, target_width - tot_w)
                        # 仅当侧壁残缝 <= 0.10m 时给予零缝大奖；若留下 0.10~0.18m 尴尬侧壁死缝，
                        # 施加惩罚让 96%+ 满宽双 SKU 混装墙胜出，彻底消除侧壁长条空腔。
                        _zero_gap_bonus = 24.0 if (_my_side_gap <= 0.10 and cov > best_single_cov + 0.015) else 0.0
                        _my_gap_pen = 18.0 if (not prefer_single_sku and 0.10 < _my_side_gap <= 0.18) else 0.0
                        _homo_b = (46.0 if _my_side_gap <= 0.10 else 32.0) - _my_gap_pen + _full_h_bonus + _zero_gap_bonus + (42.0 if prefer_single_sku else 0.0)
                        _deep_b = 0.0
                        if prefer_deep_x:
                            _min_dx = min(va.dx, vb.dx)
                            _deep_b = 42.0 + min(25.0, _min_dx * 25.0)
                        # 承重封顶矮墙惩罚：低承重 SKU（如 max_bearing_kg 限制满叠高度 <55% 柜高）
                        # 禁止以 Mixed-Yaw 多层墙抢占地板锁死上方净空
                        _my_bearing_pen = (
                            95.0
                            if (not prefer_single_sku and va.max_stack < 99 and not va.must_be_on_floor
                                and (va.max_stack * va.dz) < 0.55 * eff_h)
                            else 0.0
                        )
                        score = (
                            cov * 85.0
                            + align_r * 30.0
                            + _homo_b
                            + _cont_b
                            + _deep_b
                            - _my_bearing_pen
                            + packed_vol * 20.0
                            - void_vol * 15.0
                            + (15.0 if (va.must_be_on_floor and va.allow_stacking_on_top) else 0.0)
                        )
                        mixed_best.append(
                            SectionWallPattern(
                                pattern_id=pid,
                                columns=[col_a, col_b],
                                total_width=tot_w,
                                flush_depth=sync_d,
                                min_col_depth=min_d,
                                depth_alignment_ratio=align_r,
                                coverage_ratio=round(cov, 4),
                                score=round(score, 4),
                                has_slender_columns=va.is_slender or vb.is_slender,
                                sku_counts={sid: tot_all},
                            )
                        )
                    if mixed_best:
                        mixed_best.sort(key=lambda p: p.score, reverse=True)
                        patterns.extend(mixed_best[:3])

        # 2. Multi-SKU Combinatorial Patterns (Pair complementing + 2+1余宽补条)
        # 每对 (i, j) 最多保留 top-2 组合，全局候选池上限 240；优先 align_ratio>=0.82，无解再降级 0.70。
        high_align_pairs: List[SectionWallPattern] = []
        fallback_align_pairs: List[SectionWallPattern] = []
        num_v = len(unique_variants)
        for i in range(num_v):
            v1 = unique_variants[i]
            q1 = remaining_qty.get(v1.sku_id, 0)
            if q1 <= 0 or v1.dy > target_width:
                continue

            max_c1 = min(15, int(target_width // v1.dy))
            for j in range(i + 1, num_v):
                v2 = unique_variants[j]
                q2 = remaining_qty.get(v2.sku_id, 0)
                if q2 <= 0 or v2.dy > target_width:
                    continue

                # 深度同步仅取决于 (v1.dx, v2.dx)，提前到 (i, j) 层计算一次；
                # 当试算指定 max_2sku_sync（如 1.80m）时，限制同步纵深上限以生成满高 97%+ 覆盖的双 SKU 齐平墙。
                _sync_lim = min(available_x, max_2sku_sync) if max_2sku_sync is not None else available_x
                r1, r2, sync_depth, min_depth, align_ratio = self._find_depth_synchronization(
                    v1.dx, v2.dx, _sync_lim
                )
                min_align_req = 0.85 if prefer_single_sku else 0.65
                if align_ratio < min_align_req:
                    continue

                is_high_align = align_ratio >= 0.82
                pair_best: List[SectionWallPattern] = []
                def _cap_base_layers(var: OrientationVariant, raw_lz: int, rem_q_var: int) -> int:
                    """若存在待放置的低承重易碎重货，耐压非易碎重货底座主动留顶，承托易碎重货满高收顶。"""
                    if (prefer_single_sku
                            or reserve_top_for_low_bearing is None
                            or var.max_stack < 99
                            or var.must_be_on_floor
                            or not var.allow_stacking_on_top
                            or var.is_elastic):
                        return raw_lz
                    lb_h, lb_min_w, eligible_base_ids = reserve_top_for_low_bearing
                    if var.sku_id not in eligible_base_ids or var.weight_kg < lb_min_w - 1e-4:
                        return raw_lz
                    if raw_lz * var.dz <= eff_h - lb_h + 0.02:
                        return raw_lz
                    res_lz = int((eff_h - lb_h + 0.02) // var.dz)
                    if res_lz >= 2 and res_lz * var.dz >= 1.10:
                        return min(raw_lz, res_lz)
                    return raw_lz

                lz1_max = _cap_base_layers(v1, min(v1.max_stack, int(eff_h // v1.dz)), q1)
                lz2_max = _cap_base_layers(v2, min(v2.max_stack, int(eff_h // v2.dz)), q2)
                if lz1_max < 1 or lz2_max < 1:
                    continue

                for c1 in range(1, max_c1 + 1):
                    w1 = round(c1 * v1.dy, 4)
                    rem_w1 = round(target_width - w1, 4)
                    if rem_w1 < v2.dy - self.geom_epsilon:
                        break

                    max_c2 = min(15, int((rem_w1 + self.geom_epsilon) // v2.dy))
                    for c2 in range(1, max_c2 + 1):
                        w2 = round(c2 * v2.dy, 4)
                        tot_w = round(w1 + w2, 4)
                        cov = tot_w / target_width
                        if cov < 0.72:
                            continue

                        lz1 = lz1_max
                        tot1 = c1 * r1 * lz1
                        if tot1 > q1:
                            lz1 = max(1, q1 // (c1 * r1))
                            tot1 = c1 * r1 * lz1

                        eff_q2 = (q2 - tot1) if v1.sku_id == v2.sku_id else q2
                        if eff_q2 <= 0:
                            continue

                        lz2 = lz2_max
                        tot2 = c2 * r2 * lz2
                        if tot2 > eff_q2:
                            lz2 = max(1, eff_q2 // (c2 * r2))
                            tot2 = c2 * r2 * lz2

                        if tot1 <= 0 or tot1 > q1 or tot2 <= 0 or tot2 > eff_q2:
                            continue

                        col1 = PatternColumnSpec(
                            variant=v1,
                            num_cols_y=c1,
                            num_rows_x=r1,
                            num_layers_z=lz1,
                            y_start=0.0,
                            col_width=w1,
                            col_depth=round(r1 * v1.dx, 4),
                            col_height=round(lz1 * v1.dz, 4),
                            total_cartons=tot1,
                            total_weight_kg=round(tot1 * v1.weight_kg, 2),
                        )
                        col2 = PatternColumnSpec(
                            variant=v2,
                            num_cols_y=c2,
                            num_rows_x=r2,
                            num_layers_z=lz2,
                            y_start=w1,
                            col_width=w2,
                            col_depth=round(r2 * v2.dx, 4),
                            col_height=round(lz2 * v2.dz, 4),
                            total_cartons=tot2,
                            total_weight_kg=round(tot2 * v2.weight_kg, 2),
                        )

                        cols_list = [col1, col2]
                        sku_counts: Dict[str, int] = {}
                        sku_counts[v1.sku_id] = sku_counts.get(v1.sku_id, 0) + tot1
                        sku_counts[v2.sku_id] = sku_counts.get(v2.sku_id, 0) + tot2
                        final_w = tot_w
                        final_min_depth = min_depth
                        final_align = align_ratio
                        has_slender = v1.is_slender or v2.is_slender
                        pid = f"PAT_P_{v1.sku_id}_{v1.ori_name}_C{c1}_R{r1}+{v2.sku_id}_{v2.ori_name}_C{c2}_R{r2}"

                        # 2+1 余宽补条：消除侧壁 0.08m+ 长条死区（仅在有明显余宽且未满幅时搜索前 12 个高优变体）
                        rem_w2 = round(target_width - tot_w, 4)
                        if rem_w2 >= 0.08 and cov < 0.96:
                            best_col3: Optional[PatternColumnSpec] = None
                            best_col3_vol = 0.0
                            for v3 in unique_variants[:12]:
                                if v3.dy > rem_w2 + self.geom_epsilon or v3.dx > sync_depth + self.geom_epsilon:
                                    continue
                                eff_q3 = remaining_qty.get(v3.sku_id, 0) - sku_counts.get(v3.sku_id, 0)
                                if eff_q3 <= 0:
                                    continue
                                r3 = min(6, int((sync_depth + self.geom_epsilon) // v3.dx))
                                if r3 < 1:
                                    continue
                                d3 = round(r3 * v3.dx, 4)
                                if d3 / max(1e-4, sync_depth) < 0.80:
                                    continue
                                c3 = min(15, int((rem_w2 + self.geom_epsilon) // v3.dy))
                                if c3 < 1:
                                    continue
                                lz3 = _cap_base_layers(v3, min(v3.max_stack, int(eff_h // v3.dz)), eff_q3)
                                if lz3 < 1:
                                    continue
                                tot3 = c3 * r3 * lz3
                                if tot3 > eff_q3:
                                    lz3 = max(1, eff_q3 // (c3 * r3))
                                    tot3 = c3 * r3 * lz3
                                if tot3 <= 0 or tot3 > eff_q3:
                                    continue
                                w3 = round(c3 * v3.dy, 4)
                                h3 = round(lz3 * v3.dz, 4)
                                vol3 = w3 * d3 * h3
                                if vol3 > best_col3_vol:
                                    best_col3_vol = vol3
                                    best_col3 = PatternColumnSpec(
                                        variant=v3,
                                        num_cols_y=c3,
                                        num_rows_x=r3,
                                        num_layers_z=lz3,
                                        y_start=tot_w,
                                        col_width=w3,
                                        col_depth=d3,
                                        col_height=h3,
                                        total_cartons=tot3,
                                        total_weight_kg=round(tot3 * v3.weight_kg, 2),
                                    )
                            if best_col3 is not None:
                                cols_list.append(best_col3)
                                sku_counts[best_col3.variant.sku_id] = (
                                    sku_counts.get(best_col3.variant.sku_id, 0) + best_col3.total_cartons
                                )
                                final_w = round(tot_w + best_col3.col_width, 4)
                                final_min_depth = min(final_min_depth, best_col3.col_depth)
                                final_align = round(final_min_depth / max(1e-4, sync_depth), 4)
                                has_slender = has_slender or best_col3.variant.is_slender
                                pid = f"{pid}+{best_col3.variant.sku_id}_{best_col3.variant.ori_name}_C{best_col3.num_cols_y}_R{best_col3.num_rows_x}"

                        final_cov = final_w / target_width
                        if final_cov < 0.80:
                            continue
                        if pid in excluded_pattern_ids:
                            continue

                        packed_vol = sum(c.col_width * c.col_depth * c.col_height for c in cols_list)
                        # 按本墙实际最大列高计算包络空腔，避免对单层禁顶叠/落地组合施加全高惩罚
                        wall_h = max(0.05, max(c.col_height for c in cols_list))
                        wall_min_h = min(c.col_height for c in cols_list)
                        wall_h_spread = max(0.0, wall_h - wall_min_h)
                        wall_bbox_vol = sync_depth * target_width * wall_h
                        void_vol = max(0.0, wall_bbox_vol - packed_vol)
                        _all_stackable_floor = all(
                            c.variant.must_be_on_floor and c.variant.allow_stacking_on_top
                            for c in cols_list
                        )
                        _mixed_notop = (
                            any(c.variant.allow_stacking_on_top for c in cols_list)
                            and any(not c.variant.allow_stacking_on_top for c in cols_list)
                        )
                        # 工业墙顶平整度惩罚：混合图案若各列高度极差 > 0.35m（形成柱形深坑），
                        # 施加渐进惩罚，优先产出顶面平齐的整墙（落地禁顶叠单层组合豁免）。
                        _height_uneven_pen = (
                            (18.0 * (wall_h_spread - 0.35) + 6.0)
                            if (wall_h_spread > 0.35 and not _all_stackable_floor)
                            else 0.0
                        )
                        _distinct_skus = len(sku_counts)
                        _cont_bonus_p = (
                            18.0
                            if (preferred_sku_ids and any(sid in preferred_sku_ids for sid in sku_counts))
                            else 0.0
                        )
                        _mix_penalty = (
                            (22.0 * max(0, _distinct_skus - 1)) if prefer_single_sku
                            else (6.0 * max(0, _distinct_skus - 1))
                        )
                        _deep_x_pair_bonus = 0.0
                        if prefer_deep_x:
                            _all_deep_safe = all(
                                ((4.0 / 3.0) * c.variant.dx) >= c.variant.dz - 1e-4
                                for c in cols_list
                            )
                            if _all_deep_safe:
                                _deep_x_pair_bonus = 36.0
                            elif available_x <= 0.90:
                                _deep_x_pair_bonus = -70.0
                            else:
                                _deep_x_pair_bonus = -8.0
                        # 承重封顶矮列惩罚：若非强制落地的 SKU 因承重上限最高仅能叠到 < 55% 柜高，
                        # 放地板会导致上方 > 45% 永久不可再压（死腔），强烈推迟至重货/满高墙顶面补顶。
                        _bearing_low_col_pen = (
                            95.0
                            if any(
                                (c.variant.max_stack < 99
                                 and not c.variant.must_be_on_floor
                                 and (c.variant.max_stack * c.variant.dz) < 0.55 * eff_h)
                                for c in cols_list
                            )
                            else 0.0
                        )
                        # 门区大纵深尾数一次清零奖励：优先一次性清空门区大纵深 SKU，避免拆成半高天井凹坑
                        _tail_clear_bonus = 0.0
                        if prefer_single_sku:
                            for _c_col in cols_list:
                                _c_rem = remaining_qty.get(_c_col.variant.sku_id, 0)
                                if (_c_rem > 0
                                        and sku_counts.get(_c_col.variant.sku_id, 0) >= _c_rem
                                        and _c_col.variant.dx >= 0.80
                                        and not _c_col.variant.is_elastic):
                                    _c_max_l = min(_c_col.variant.max_stack, max(1, int(eff_h // _c_col.variant.dz)))
                                    if _c_col.col_height >= 0.55 * eff_h or _c_col.num_layers_z >= _c_max_l:
                                        _tail_clear_bonus += 45.0
                        # 非门区混拼墙层高充盈奖励：激励可叠多层中小件叠高成满高柱（如 3列×6层），
                        # 避免为了凑宽幅把 18 箱摊成 13列×1层 0.41m 矮饼白白拉长主区纵深。
                        _pair_height_bonus = 0.0
                        if not prefer_single_sku:
                            _stackable_cols = [
                                c for c in cols_list
                                if (not c.variant.must_be_on_floor
                                    and min(c.variant.max_stack, max(1, int(eff_h // c.variant.dz))) >= 2)
                            ]
                            if _stackable_cols:
                                _avg_h_fill = sum(min(1.0, c.col_height / eff_h) for c in _stackable_cols) / len(_stackable_cols)
                                _pair_height_bonus = 45.0 * _avg_h_fill
                        score = (
                            final_cov * 70.0
                            + final_align * 35.0
                            + (12.0 if final_align >= 0.82 else 0.0)
                            + (15.0 if _all_stackable_floor else 0.0)
                            + _cont_bonus_p
                            + _deep_x_pair_bonus
                            + _tail_clear_bonus
                            + _pair_height_bonus
                            - _mix_penalty
                            - _height_uneven_pen
                            - _bearing_low_col_pen
                            - (25.0 if _mixed_notop else 0.0)
                            + packed_vol * 15.0
                            - void_vol * 15.0
                            - (10.0 if has_slender else 0.0)
                        )

                        pat = SectionWallPattern(
                            pattern_id=pid,
                            columns=cols_list,
                            total_width=final_w,
                            flush_depth=sync_depth,
                            min_col_depth=final_min_depth,
                            depth_alignment_ratio=final_align,
                            coverage_ratio=round(final_cov, 4),
                            score=round(score, 4),
                            has_slender_columns=has_slender,
                            sku_counts=sku_counts,
                        )
                        pair_best.append(pat)

                if pair_best:
                    pair_best.sort(key=lambda p: p.score, reverse=True)
                    target_bucket = high_align_pairs if is_high_align else fallback_align_pairs
                    target_bucket.extend(pair_best[:2])

        # 柔性合并高对齐与常规对齐异构组合：高对齐已有 +12 分加成，不再硬丢弃 0.65~0.82 核心异构对
        selected_pairs = high_align_pairs + fallback_align_pairs
        if len(selected_pairs) > 200:
            selected_pairs.sort(key=lambda p: p.score, reverse=True)
            selected_pairs = selected_pairs[:200]
        patterns.extend(selected_pairs)
        if len(patterns) > 240:
            patterns.sort(key=lambda p: p.score, reverse=True)
            patterns = patterns[:240]

        if support_enabled:
            patterns = self._attach_support_patterns(
                patterns=patterns,
                support_variants=support_pool,
                remaining_qty=remaining_qty,
                target_width=target_width,
                available_x=available_x,
                excluded_pattern_ids=excluded_pattern_ids,
            )

        patterns.sort(key=lambda p: p.score, reverse=True)
        # 保底保留纯 must_be_on_floor 图案（all，避免混拼多层货把纯落地单层墙挤出 top-40）
        # 以及含细长倾覆风险刚性件的图案（避免稳定件耗尽后细长刚性件无前墙可依）
        pure_floor_pats = [
            p for p in patterns
            if p.columns and all(c.variant.must_be_on_floor for c in p.columns)
        ]
        tipping_rigid_pats = [
            p for p in patterns
            if any(
                self._is_tipping_risky_variant(c.variant) and not c.variant.is_elastic
                for c in p.columns
            )
        ]
        if pure_floor_pats or tipping_rigid_pats:
            kept: List[SectionWallPattern] = []
            seen_pids: Set[str] = set()
            for p in pure_floor_pats[:12]:
                kept.append(p)
                seen_pids.add(p.pattern_id)
            for p in tipping_rigid_pats[:8]:
                if p.pattern_id not in seen_pids:
                    kept.append(p)
                    seen_pids.add(p.pattern_id)
            for p in patterns:
                if len(kept) >= 40:
                    break
                if p.pattern_id not in seen_pids:
                    kept.append(p)
                    seen_pids.add(p.pattern_id)
            return kept
        return patterns[:40]

    @staticmethod
    def _is_tipping_risky_variant(v: OrientationVariant) -> bool:
        """单箱纵向抗倾覆 SF=2·dx/dz<1.5：需要前向实体支撑。"""
        if v.dz <= 1e-6:
            return False
        return (2.0 * v.dx) / v.dz < 1.5 - 1e-4

    def _attach_support_patterns(
        self,
        patterns: List[SectionWallPattern],
        support_variants: Sequence[OrientationVariant],
        remaining_qty: Dict[str, int],
        target_width: float,
        available_x: float,
        excluded_pattern_ids: Set[str],
    ) -> List[SectionWallPattern]:
        """把风险核心图案替换为“核心墙 + 前向支撑墙”的复合图案。

        没有支撑的风险核心一律丢弃；即使调用方传入空支撑池，也不保留裸风险墙。
        """
        out: List[SectionWallPattern] = []
        seen: Set[str] = set()
        for pat in patterns:
            risky_cols = [
                col for col in pat.columns
                if self._is_tipping_risky_variant(col.variant)
            ]
            if not risky_cols:
                out.append(pat)
                continue
            # 风险列必须位于墙的最前表面（3cm 容差内），否则支撑墙贴不到它。
            if any(pat.flush_depth - col.col_depth > 0.03 + 1e-6 for col in risky_cols):
                continue

            cap = self._make_support_column(
                pat=pat,
                support_variants=support_variants,
                remaining_qty=remaining_qty,
                target_width=target_width,
                available_x=available_x,
            )
            if cap is None:
                continue
            supported = self._with_support_column(
                pat=pat,
                cap=cap,
                target_width=target_width,
                excluded_pattern_ids=excluded_pattern_ids,
            )
            if supported is None or supported.pattern_id in seen:
                continue
            seen.add(supported.pattern_id)
            out.append(supported)
        return out

    def _make_support_column(
        self,
        pat: SectionWallPattern,
        support_variants: Sequence[OrientationVariant],
        remaining_qty: Dict[str, int],
        target_width: float,
        available_x: float,
    ) -> Optional[PatternColumnSpec]:
        """挑选一列稳定支撑墙，覆盖核心墙的前表面。

        选择顺序：深度更小（少占 X）→ 高度覆盖更充分 → 用量更小。
        """
        risky_cols = [
            col for col in pat.columns
            if self._is_tipping_risky_variant(col.variant)
        ]
        if not risky_cols:
            return None
        core_width = max(
            (col.y_start + col.col_width for col in pat.columns), default=0.0)
        core_height = max(col.col_height for col in pat.columns)
        core_top_dz = max(col.variant.dz for col in risky_cols)
        core_usage = dict(pat.sku_counts)

        best: Optional[PatternColumnSpec] = None
        best_key: Optional[Tuple[float, float, int, str]] = None
        for v in support_variants:
            if not v.is_upright or v.dy <= 1e-6 or v.dz <= 1e-6:
                continue
            if (2.0 * v.dx) / v.dz < 1.5 - 1e-4:
                continue
            avail_qty = remaining_qty.get(v.sku_id, 0) - core_usage.get(v.sku_id, 0)
            if avail_qty <= 0:
                continue
            cols = int((target_width - 0.02) // v.dy)
            if cols < 1:
                continue
            cap_width = round(cols * v.dy, 4)
            # 最外侧支撑箱仍需与核心有 >=20% 的 Y 重叠。
            if cap_width + 0.8 * v.dy < core_width - 1e-6:
                continue
            max_layers = min(v.max_stack, int((self.cH - 0.04) // v.dz))
            if max_layers < 1:
                continue
            layers = min(max_layers, avail_qty // cols)
            if layers < 1:
                continue
            cap_count = cols * layers
            cap_height = round(layers * v.dz, 4)
            # 顶层核心箱仍需与支撑墙有 >=20% 的 Z 重叠。
            if cap_height + 0.8 * core_top_dz < core_height - 1e-6:
                continue
            if pat.flush_depth + v.dx > available_x + 1e-4:
                continue

            candidate = PatternColumnSpec(
                variant=v,
                num_cols_y=cols,
                num_rows_x=1,
                num_layers_z=layers,
                y_start=0.0,
                col_width=cap_width,
                col_depth=round(v.dx, 4),
                col_height=cap_height,
                total_cartons=cap_count,
                total_weight_kg=round(cap_count * v.weight_kg, 2),
                x_offset=round(pat.flush_depth, 4),
            )
            key = (round(v.dx, 4), -cap_height, cap_count, v.sku_id)
            if best_key is None or key < best_key:
                best_key = key
                best = candidate
        return best

    def _with_support_column(
        self,
        pat: SectionWallPattern,
        cap: PatternColumnSpec,
        target_width: float,
        excluded_pattern_ids: Set[str],
    ) -> Optional[SectionWallPattern]:
        """核心列在前、支撑列在后：构建时先标记 SUSPECT，再落支撑并发起审计。"""
        pid = (
            f"{pat.pattern_id}__SUP_{cap.variant.sku_id}_{cap.variant.ori_name}"
            f"_C{cap.num_cols_y}_L{cap.num_layers_z}"
        )
        if pid in excluded_pattern_ids:
            return None
        total_width = max(pat.total_width, cap.col_width)
        coverage = total_width / target_width
        sku_counts = dict(pat.sku_counts)
        sku_counts[cap.variant.sku_id] = (
            sku_counts.get(cap.variant.sku_id, 0) + cap.total_cartons
        )
        cap_vol = cap.col_width * cap.col_depth * cap.col_height
        score = pat.score + cap_vol * 15.0 + 20.0
        return SectionWallPattern(
            pattern_id=pid,
            columns=list(pat.columns) + [cap],
            total_width=round(total_width, 4),
            flush_depth=round(pat.flush_depth + cap.col_depth, 4),
            min_col_depth=min(pat.min_col_depth, cap.col_depth),
            depth_alignment_ratio=1.0,
            coverage_ratio=round(coverage, 4),
            score=round(score, 4),
            has_slender_columns=pat.has_slender_columns,
            sku_counts=sku_counts,
            support_depth=round(pat.flush_depth, 4),
            support_sku_id=cap.variant.sku_id,
        )

    def _find_depth_synchronization(
        self,
        dx1: float,
        dx2: float,
        max_x: float,
        max_rows_cap: int = 6,
    ) -> Tuple[int, int, float, float, float]:
        """Finds row counts (r1, r2) maximizing depth alignment ratio within max_x."""
        best_r1 = 1
        best_r2 = 1
        best_key = (-1.0, -float("inf"), -float("inf"))
        best_max_d = max(dx1, dx2)
        best_min_d = min(dx1, dx2)

        max_r1 = min(max_rows_cap, max(1, int(max_x // dx1)))
        max_r2 = min(max_rows_cap, max(1, int(max_x // dx2)))

        for r1 in range(1, max_r1 + 1):
            d1 = r1 * dx1
            for r2 in range(1, max_r2 + 1):
                d2 = r2 * dx2
                cur_max = max(d1, d2)
                cur_min = min(d1, d2)
                diff = cur_max - cur_min

                if cur_max <= max_x + self.geom_epsilon:
                    ratio = cur_min / max(1e-4, cur_max)
                    # 优先高对齐率（按 0.01 分桶），同档内选绝对差最小、墙深更紧凑的组合
                    key = (round(ratio, 2), -round(diff, 4), -round(cur_max, 4))
                    if key > best_key:
                        best_key = key
                        best_r1 = r1
                        best_r2 = r2
                        best_max_d = cur_max
                        best_min_d = cur_min

        align_ratio = best_min_d / max(1e-4, best_max_d)
        return best_r1, best_r2, round(best_max_d, 4), round(best_min_d, 4), round(align_ratio, 4)
