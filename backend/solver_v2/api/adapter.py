"""
Solver V2 Input & Output Adapters
Translates raw legacy/UI manifests into canonical Domain models (CargoSKU, ContainerSpec).
IMPORTANT: Free-text normalization and Chinese requirement string parsing is strictly confined to this adapter layer.
Solver Core receives ONLY strongly typed objects and Enums.
"""
import re
import time
from typing import Dict, Any, List, Optional, Tuple

from backend.solver_v2.domain.models import (
    BoxDim,
    CargoClass,
    CargoProfile,
    CargoSKU,
    CompressionPolicy,
    ContainerSpec,
    GeometryPolicy,
    HandlingPolicy,
    OrientationPolicy,
    OrientationRule,
    OrientationMode,
    OrientationRegion,
    PackingRole,
    PlacementPolicy,
    PlacementContext,
    PolicySource,
    QuantityPlan,
    StackingPolicy,
    StabilityPolicy,
    TopFillPolicy,
    TopFillAdmissionState,
    ZonePolicy,
    ZoneType,
)


class InputNormalizer:
    """
    Normalizes legacy/UI inputs (dimensions, weights, requirements).
    商用/工业级 SKU 装柜规则语义引擎：将自由文本备注、商品品类、几何尺寸与重量密度
    统一编译为强类型 Domain Policy（严禁在求解器核心进行字符串匹配或按 SKU ID 硬编码）。
    """

    # 竖装精密显示/易碎品类（禁止默认平放压碎屏幕）
    _PRECISION_UPRIGHT_RE = re.compile(
        r'显示器|一体机|液晶|屏幕|便携屏|电视|面板|精密|易碎|玻璃|'
        r'(?:[0-9.]+\s*寸.{0,12}屏)|'
        r'monitor|display|screen|tv|panel|glass|fragile',
        re.IGNORECASE,
    )
    # 托盘/设备/机械/冷链等整装立放品类（严禁侧卧翻倒，但不归入 FRAGILE 类）
    _UNITIZED_UPRIGHT_RE = re.compile(
        r'托盘|栈板|木箱|设备|机柜|发动机|冷链|生鲜|医药|器械|机械|备件|'
        r'pallet|skid|crate|equipment|cabinet|machinery',
        re.IGNORECASE,
    )
    # 严格玻璃/液晶屏易碎品类（需要顶面承重保护 + 禁止重货压顶）
    _GLASS_FRAGILE_RE = re.compile(
        r'玻璃|液晶屏|易碎|fragile|glass|lcd[\s_-]*panel',
        re.IGNORECASE,
    )
    # 高重量高密度重货品类关键词
    _HEAVY_CARGO_RE = re.compile(
        r'电源线|电源|电池|金属|五金|电机|钢|铁|铜|机械|发动机|齿轮|变压器|线缆|电缆|'
        r'power|cable|battery|metal|hardware|motor|steel|iron|engine|gear',
        re.IGNORECASE,
    )

    @staticmethod
    def normalize_box_dim(source: Dict[str, Any]) -> BoxDim:
        """
        Normalizes product length/width/height into canonical container axes (x >= y).
        """
        if "dimensions" in source:
            d = source["dimensions"]
            first = float(d["length"])
            second = float(d["width"])
            height = float(d["height"])
        else:
            first = float(source.get("w", source.get("x", 0.1)))
            second = float(source.get("d", source.get("y", 0.1)))
            height = float(source.get("h", source.get("z", 0.1)))
        return BoxDim(
            x=max(first, second),
            y=min(first, second),
            z=height,
        )

    @staticmethod
    def classify_cargo_class(
        name: str,
        requirement_text: str,
        box: BoxDim,
        weight_kg: float,
    ) -> CargoClass:
        """
        基于通用工业语义（商品品类、几何体积密度、单箱重量）判定货物等级：
        - 玻璃/液晶屏/精密显示器/易碎品 -> CargoClass.FRAGILE
        - 高重量重货（weight >= 15kg 且命中电源/线缆/电池/五金/电机等，或单箱 >= 25kg 且密度 >= 350 kg/m³，
          或单箱 >= 50kg）-> CargoClass.HEAVY
        - 其余标准货品 -> CargoClass.STANDARD
        注意：精密显示品类优先于重货判定，避免大尺寸显示器（如 20.8kg 32寸智能显示器）被误判为重货。
        """
        combined = f"{name or ''} {requirement_text or ''}"
        if InputNormalizer._GLASS_FRAGILE_RE.search(combined) or InputNormalizer._PRECISION_UPRIGHT_RE.search(combined):
            return CargoClass.FRAGILE

        vol_m3 = max(1e-5, box.x * box.y * box.z)
        density = weight_kg / vol_m3
        if weight_kg >= 15.0 and InputNormalizer._HEAVY_CARGO_RE.search(combined):
            return CargoClass.HEAVY
        if weight_kg >= 50.0 or (weight_kg >= 25.0 and density >= 350.0):
            return CargoClass.HEAVY

        return CargoClass.STANDARD

    @staticmethod
    def parse_zone_and_roles(requirement_text: str) -> Tuple[Optional[ZoneType], Tuple[PackingRole, ...]]:
        """
        Parses Chinese / English free-text requirements into canonical ZoneType and PackingRoles.
        Core solver must NOT call this function or parse strings directly.
        """
        req = (requirement_text or "").strip()
        zone: Optional[ZoneType] = None
        roles: List[PackingRole] = []

        # 0. 用户无特别要求：不限纵向区间（“随意放置”），不参与区域硬约束
        if re.search(r'随意|任意位置|不限位置|不限制位置|无要求|自由摆放|anywhere|any zone|free placement',
                     req, re.IGNORECASE):
            roles.append(PackingRole.MAIN_WALL)
            zone = ZoneType.ANY

        # 1. Rear / Inner wall detection
        elif re.search(r'放柜尾|柜尾|最里面|最内|放最里面|放里面|靠里|后部|rear|deep|inner|back\s*of\s*container', req, re.IGNORECASE):
            roles.append(PackingRole.FOUNDATION)
            zone = ZoneType.REAR

        # 2. Door seal detection
        elif re.search(r'封柜?门|放柜?门|放门口|门口|靠门|门端|门区|最后放|最后装|door|front|near\s*door', req, re.IGNORECASE):
            roles.append(PackingRole.DOOR_SEAL)
            zone = ZoneType.DOOR

        # 3. Middle / Central detection
        elif re.search(r'放中间|放中部|中间|中部|mid|middle|center', req, re.IGNORECASE):
            roles.append(PackingRole.MAIN_WALL)
            zone = ZoneType.MIDDLE

        if not roles:
            roles.append(PackingRole.MAIN_WALL)

        return zone, tuple(roles)

    @staticmethod
    def parse_elasticity(requirement_text: str, is_elastic_flag: Optional[bool] = None) -> bool:
        """
        Detects if cargo quantity is flexible / elastic.
        """
        if is_elastic_flag is not None:
            return bool(is_elastic_flag)
        req = (requirement_text or "").strip()
        return bool(re.search(r'可以少放|可以减少|可减少|调节|按需|flexible|elastic', req, re.IGNORECASE))

    @staticmethod
    def parse_orientation_policy(raw_item: Dict[str, Any]) -> OrientationPolicy:
        """
        Constructs canonical OrientationPolicy with semantic interlock & mutual exclusion:
        - keep_upright=True strictly forbids allow_flat and allow_side.
        - allowedOrientation='flat_only' or allowUpright=False explicitly disables allow_upright.
        - 精密显示/易碎品类（显示器/一体机/液晶/屏幕/便携屏/电视/面板/精密/易碎/玻璃等）：
          未显式指定允许平放时，强制 keep_upright=True, allow_flat=False, allow_side=False。
        - 出厂已为平装扁箱（b.z <= b.y + 1e-4）：默认保持 keep_upright=True, allow_flat=False（禁侧立）。
        - 用户显式 allowFlat=True / allowedOrientation / 备注“允许平放/必须平放”保留覆盖权。
        """
        _placeholders = {"", "—", "-", "--", "none", "null", "n/a", "na", "无"}
        raw_allowed = raw_item.get('allowedOrientation')
        allowed_clean = str(raw_allowed).strip().lower() if raw_allowed is not None else ""
        has_explicit_allowed = allowed_clean not in _placeholders

        has_explicit_flags = (
            any(raw_item.get(k) is not None for k in ('allowFlat', 'allowSide', 'allowUpright', 'keepUpright'))
            or bool(raw_item.get('orientationRules'))
        )
        req_str = str(raw_item.get('requirement', '') or '')
        name_str = str(raw_item.get('name', '') or '')
        combined_str = f"{name_str} {req_str}"

        has_upright_text = bool(re.search(
            r'仅竖放|只竖放|不可平放|禁止平放|不准平放|不得平放|不可倒置|禁止倒置|'
            r'正立|竖放|向上|箭头朝上|不可侧放|禁止侧放|不可躺|不可横放|'
            r'upright\s*only|keep\s*upright|upright|no[\s_-]*flat|do\s*not\s*lay\s*flat|'
            r'this\s*side\s*up|no[\s_-]*side',
            req_str, re.IGNORECASE
        ))
        has_flat_only_text = bool(re.search(
            r'必须平放|仅平放|只平放|flat[\s_-]*only|must\s*lay\s*flat',
            req_str, re.IGNORECASE
        ))
        has_allow_flat_text = bool(re.search(
            r'(?<![不勿禁严])允许平放|(?<![不勿禁严])可(?:以)?平放|'
            r'(?<!not\s)(?<!no\s)allow[\s_-]*flat|(?<!not\s)can\s*lay\s*flat',
            req_str, re.IGNORECASE
        ))
        has_allow_rotate_text = bool(re.search(
            r'允许旋转|任意朝向|任意方向|any\s*orientation|allow[\s_-]*rotation',
            req_str, re.IGNORECASE
        ))
        has_flat_text = has_flat_only_text or has_allow_flat_text or has_allow_rotate_text
        has_explicit_ori = has_explicit_allowed or has_explicit_flags or has_upright_text or has_flat_text

        allow_flat = bool(raw_item.get('allowFlat', False))
        allow_side = bool(raw_item.get('allowSide', False))
        allowed_ori = allowed_clean if has_explicit_allowed else 'upright'
        keep_upright = bool(raw_item.get('keepUpright', False)) or (allowed_ori == 'upright' and not allow_flat and not allow_side)

        # 备注文本映射到强类型朝向策略（仅在未由结构化字段显式覆盖时生效）
        if not has_explicit_allowed and not has_explicit_flags:
            if has_flat_only_text:
                allow_flat = True
                allow_side = False
                allowed_ori = 'flat_only'
                keep_upright = False
            elif has_allow_rotate_text:
                allow_flat = True
                allow_side = True
                keep_upright = False
            elif has_allow_flat_text:
                allow_flat = True
                keep_upright = False
            elif has_upright_text:
                allow_flat = False
                allow_side = False
                keep_upright = True

        if not has_explicit_ori:
            is_precision_or_fragile = bool(InputNormalizer._PRECISION_UPRIGHT_RE.search(combined_str))
            is_unitized_upright = bool(InputNormalizer._UNITIZED_UPRIGHT_RE.search(combined_str))
            must_floor = bool(raw_item.get('mustBeOnFloor', False))
            raw_wt = raw_item.get('_resolved_weight_kg', raw_item.get('weight', raw_item.get('weightKg')))
            try:
                is_heavy_unit = float(raw_wt) >= 40.0 if raw_wt is not None else False
            except (TypeError, ValueError):
                is_heavy_unit = False
            is_tall_slender = False
            is_already_flat = False
            if any(k in raw_item for k in ('dimensions', 'w', 'x', 'h', 'z')):
                try:
                    b = InputNormalizer.normalize_box_dim(raw_item)
                    if b.z > max(b.x, b.y) * 1.15 and b.z >= 0.75:
                        is_tall_slender = True
                    # 平放（FLAT）在几何上以 b.y = min(w, d) 作为高度；
                    # 若 b.z <= b.y，箱体已处于最矮平放态，开启 allow_flat 反而等同侧立增高。
                    if b.z <= b.y + 1e-4:
                        is_already_flat = True
                except (KeyError, TypeError, ValueError):
                    pass
            if is_precision_or_fragile or is_unitized_upright or is_heavy_unit or must_floor or is_tall_slender or is_already_flat:
                allow_flat = False
                allow_side = False
                keep_upright = True
            else:
                allow_flat = True
                keep_upright = False

        # Explicit single-mode flags
        if allowed_ori == 'allow_flat':
            allow_flat = True
        elif allowed_ori == 'allow_side':
            allow_side = True
        elif allowed_ori == 'any':
            allow_flat = True
            allow_side = True
        elif allowed_ori == 'flat_only':
            allow_flat = True
            allow_side = False

        # Upright permission (defaults to True unless flat_only or allowUpright is explicitly False)
        allow_upright = True
        if raw_item.get('allowUpright') is False or allowed_ori == 'flat_only':
            allow_upright = False

        # Mutual exclusion: if keep_upright is enforced, strictly disable tilt/flat/side
        if keep_upright and raw_item.get('keepUpright') is True:
            allow_flat = False
            allow_side = False
            allow_upright = True

        explicit_rules = []
        for raw_rule in raw_item.get('orientationRules', ()):
            try:
                explicit_rules.append(OrientationRule(
                    orientation=OrientationMode(str(raw_rule['orientation']).upper()),
                    allowed_regions=tuple(
                        OrientationRegion(str(region).upper())
                        for region in raw_rule.get('allowedRegions', ())
                    ),
                    min_support_ratio=(float(raw_rule['minSupportRatio']) if raw_rule.get('minSupportRatio') is not None else None),
                    max_top_fill_layers=(int(raw_rule['maxTopFillLayers']) if raw_rule.get('maxTopFillLayers') is not None else None),
                    max_base_height=(float(raw_rule['maxBaseHeight']) if raw_rule.get('maxBaseHeight') is not None else None),
                    min_base_height=(float(raw_rule['minBaseHeight']) if raw_rule.get('minBaseHeight') is not None else None),
                    condition=str(raw_rule.get('condition', 'ALWAYS')).upper(),
                ))
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"Invalid orientationRules entry: {raw_rule!r}") from exc

        contexts_flat = [PlacementContext.TOP_FILL, PlacementContext.GAP_FILL, PlacementContext.DOOR_SEAL]
        contexts_side = [PlacementContext.GAP_FILL, PlacementContext.DOOR_SEAL]
        if allow_flat or allowed_ori in ('any', 'allow_flat', 'flat_only') or has_allow_rotate_text:
            contexts_flat.extend([PlacementContext.MAIN_WALL, PlacementContext.GENERAL, PlacementContext.FOUNDATION])
        if allow_side or allowed_ori in ('any', 'allow_side') or has_allow_rotate_text:
            contexts_side.extend([PlacementContext.MAIN_WALL, PlacementContext.GENERAL, PlacementContext.FOUNDATION])

        return OrientationPolicy(
            allow_upright=allow_upright,
            allow_flat=allow_flat,
            allow_side=allow_side,
            allowed_contexts_for_flat=tuple(contexts_flat),
            allowed_contexts_for_side=tuple(contexts_side),
            max_flat_stack_layers=int(raw_item.get('maxFlatLayers', 1)),
            flat_only_on_top=bool(raw_item.get('flatOnlyOnTop', False)),
            rules=tuple(explicit_rules),
        )

    @staticmethod
    def parse_stacking_policy(raw_item: Dict[str, Any]) -> StackingPolicy:
        """
        Constructs canonical StackingPolicy with semantic interlock synthesis:
        - Grounding-Layering interlock: mustBeOnFloor=True + maxStackLayers>1 synthesizes Floor-Rooted stack.
        - TopStack vs SelfStack disambiguation:
          * 'SELF_ONLY' or (allowStackingOnTop=False and maxStackLayers>1) -> allow_stacking_on_top=False, stack_on_self=True
          * 'FORBIDDEN' or (allowStackingOnTop=False and maxStackLayers=1) -> allow_stacking_on_top=False, stack_on_self=False
        - 中英文备注解析：支持“禁止压顶/不可叠放/仅放底层/必须贴地/最多叠N层”等装柜要求。
        - 玻璃/液晶屏易碎承重保护：默认配置 max_bearing_kg 顶面承重上限与 forbidden_above_categories=(HEAVY,)，
          同时保留 allow_stacking_on_top=True 以避免不可上压孤岛回归。
        """
        req_str = str(raw_item.get('requirement', '') or '')
        name_str = str(raw_item.get('name', '') or '')
        combined_str = f"{name_str} {req_str}"

        max_layers = raw_item.get('maxStackLayers')
        if max_layers is None:
            max_layers = raw_item.get('max_stack_layers')
        if max_layers is None:
            max_layers = raw_item.get('max_stack')
        if max_layers is not None:
            max_layers = int(max_layers)

        # 从备注解析“最多叠N层 / 限高N层 / max N layers”
        if max_layers is None and req_str:
            m_layers = re.search(
                r'(?:最多叠|限叠|限高|最多堆叠|最多放)\s*(\d+)\s*层|max(?:imum)?\s*(?:stack\s*)?(\d+)\s*layers?',
                req_str, re.IGNORECASE
            )
            if m_layers:
                max_layers = int(m_layers.group(1) or m_layers.group(2))

        # Legacy maxStackWeight or maxBearingKg
        max_bearing = raw_item.get('maxBearingKg')
        if max_bearing is None:
            max_bearing = raw_item.get('maxStackWeight')
        if max_bearing is not None:
            max_bearing = float(max_bearing)

        max_pressure = raw_item.get('maxPressureKgM2')
        if max_pressure is not None:
            max_pressure = float(max_pressure)

        raw_must_floor = raw_item.get('mustBeOnFloor')
        if raw_must_floor is not None:
            must_be_on_floor = bool(raw_must_floor)
        else:
            must_be_on_floor = bool(re.search(
                r'仅放底层|只放底层|放底层|放最底层|必须贴地|必须落地|贴地|'
                r'floor[\s_-]*only|must\s*be\s*on\s*floor|bottom[\s_-]*only|ground[\s_-]*only',
                req_str, re.IGNORECASE
            ))

        # 备注中显式的禁止压顶 / 不可叠放规则
        has_no_stack_text = bool(re.search(
            r'不可叠放|禁止叠放|不可堆叠|禁止堆叠|不准叠放|单层放置|仅放一层|'
            r'do\s*not\s*stack(?!\s*on\s*top)|no\s*stacking(?!\s*on\s*top)|non[\s_-]*stackable|single\s*layer',
            req_str, re.IGNORECASE
        ))
        has_no_top_load_text = bool(re.search(
            r'禁止压顶|不可压顶|不准压顶|不可上压|上方不可压货|勿压|不可重压|顶部不可压|'
            r'do\s*not\s*stack\s*on\s*top|no\s*top\s*stack|top[\s_-]*load[\s_-]*forbidden|no\s*stacking\s*on\s*top',
            req_str, re.IGNORECASE
        ))

        # Disambiguate topStacking vs stackOnSelf
        top_perm = raw_item.get('topStackPermission')
        raw_allow_top = raw_item.get('allowStackingOnTop')
        raw_stack_self = raw_item.get('stackOnSelf')

        if top_perm == 'SELF_ONLY':
            allow_stacking_on_top = False
            stack_on_self = True
        elif top_perm == 'FORBIDDEN':
            allow_stacking_on_top = False
            stack_on_self = False
        elif top_perm == 'ALLOW_ALL':
            allow_stacking_on_top = True
            stack_on_self = True
        elif raw_allow_top is False:
            allow_stacking_on_top = False
            # If user configured maxStackLayers > 1, they intend to allow self-stacking up to N layers,
            # while forbidding other foreign cargo from resting on top!
            if raw_stack_self is not None:
                stack_on_self = bool(raw_stack_self)
            else:
                stack_on_self = True if (max_layers is None or max_layers > 1) else False
        elif raw_allow_top is None and (has_no_stack_text or has_no_top_load_text):
            allow_stacking_on_top = False
            if raw_stack_self is not None:
                stack_on_self = bool(raw_stack_self)
            elif has_no_stack_text:
                stack_on_self = False
                if max_layers is None:
                    max_layers = 1
            else:
                # 仅声明“禁止压顶/不可上压”：禁止其他杂货压顶；若指定多层则允许同SKU自叠，否则默认禁压顶
                stack_on_self = True if (max_layers is not None and max_layers > 1) else False
        else:
            if raw_allow_top is not None:
                allow_stacking_on_top = bool(raw_allow_top)
            else:
                # 未显式声明“不可上压”时默认可上压；名称含玻璃/易碎不能替代业务声明。
                # 回归背景：按名称推断 no-top-stack 会让 81-SKU 用例中液晶玻璃 SKU
                # 变成不可上压孤岛，填充率从 73.19% 掉到 42.03%。
                allow_stacking_on_top = True
            stack_on_self = bool(raw_stack_self) if raw_stack_self is not None else True

        # 易碎玻璃/液晶屏顶面承重保护（仅在未显式配置 maxBearingKg/maxStackWeight 时生效）
        is_glass_fragile = bool(InputNormalizer._GLASS_FRAGILE_RE.search(combined_str)) or bool(raw_item.get('fragile'))
        is_precision_display = bool(InputNormalizer._PRECISION_UPRIGHT_RE.search(combined_str))
        if max_bearing is None and is_glass_fragile:
            raw_w = raw_item.get('_resolved_weight_kg', raw_item.get('weight', raw_item.get('weightKg')))
            try:
                w_val = float(raw_w) if raw_w is not None and float(raw_w) > 0 else 0.0
            except (TypeError, ValueError):
                w_val = 0.0
            # 允许同 SKU 适度自堆叠（最多约 2 箱等重压顶），同时严格拦截重货压顶
            max_bearing = round(max(w_val * 2.0, 20.0), 1) if w_val > 0 else 25.0

        raw_allowed_above = raw_item.get('allowedAboveCategories')
        raw_forbidden_above = raw_item.get('forbiddenAboveCategories')
        allowed_above = tuple(CargoClass(str(v).upper()) for v in (raw_allowed_above or ()))
        if raw_forbidden_above is not None:
            forbidden_above = tuple(CargoClass(str(v).upper()) for v in raw_forbidden_above)
        elif is_glass_fragile or is_precision_display:
            # 精密显示器、屏幕与易碎玻璃禁止被 HEAVY 级重货压顶
            forbidden_above = (CargoClass.HEAVY,)
        else:
            forbidden_above = ()

        return StackingPolicy(
            max_stack_layers=max_layers,
            max_bearing_kg=max_bearing,
            max_pressure_kg_m2=max_pressure,
            min_support_ratio=float(raw_item.get('minSupportRatio', 0.70)),
            max_unsupported_span_m=float(raw_item.get('maxUnsupportedSpanM', 0.10)),
            allow_stacking_on_top=allow_stacking_on_top,
            must_be_on_floor=must_be_on_floor,
            stack_on_self=stack_on_self,
            allowed_above_categories=allowed_above,
            forbidden_above_categories=forbidden_above,
        )

    @staticmethod
    def parse_cargo_profile(raw: Dict[str, Any]) -> CargoProfile:
        """Parse an explicit profile without consulting names, dimensions, or requirement text."""
        def source(policy: Dict[str, Any]) -> PolicySource:
            return PolicySource(str(policy.get("source", "DEFAULT")).upper())

        geometry = raw.get("geometryPolicy", {})
        orientation = raw.get("orientationPolicy", {})
        placement = raw.get("placementPolicy", {})
        stack = raw.get("stackPolicy", {})
        compression = raw.get("compressionPolicy", {})
        stability = raw.get("stabilityPolicy", {})
        topfill = raw.get("topFillPolicy", {})
        zone = raw.get("zonePolicy", {})
        handling = raw.get("handlingPolicy", {})

        source_audit = []
        for policy_name, policy in (
            ("geometryPolicy", geometry), ("orientationPolicy", orientation),
            ("placementPolicy", placement), ("stackPolicy", stack),
            ("compressionPolicy", compression), ("stabilityPolicy", stability),
            ("topFillPolicy", topfill), ("zonePolicy", zone),
            ("handlingPolicy", handling),
        ):
            policy_source = source(policy)
            for key in policy:
                if key not in ("source", "fieldSources"):
                    field_source = policy.get("fieldSources", {}).get(key, policy_source.value)
                    source_audit.append((f"{policy_name}.{key}", PolicySource(str(field_source).upper())))

        rules = []
        for entry in orientation.get("rules", ()):
            raw_regions = entry.get("allowedRegions", ())
            regions = []
            for value in raw_regions:
                normalized = str(value).upper()
                if normalized == "DOOR_SPECIAL":
                    normalized = "DOOR_ZONE"
                regions.append(OrientationRegion(normalized))
            rules.append(OrientationRule(
                orientation=OrientationMode(str(entry["orientation"]).upper()),
                allowed_regions=tuple(regions),
                min_support_ratio=(float(entry["minSupportRatio"]) if entry.get("minSupportRatio") is not None else None),
                max_top_fill_layers=(int(entry["maxTopFillLayers"]) if entry.get("maxTopFillLayers") is not None else None),
                max_base_height=(float(entry["maxBaseHeight"]) if entry.get("maxBaseHeight") is not None else None),
                min_base_height=(float(entry["minBaseHeight"]) if entry.get("minBaseHeight") is not None else None),
                condition=str(entry.get("condition", "ALWAYS")).upper(),
            ))
        _has_upright_rule = any(r.orientation == OrientationMode.UPRIGHT for r in rules)
        _has_flat_rule = any(r.orientation == OrientationMode.FLAT for r in rules)
        _has_side_rule = any(r.orientation == OrientationMode.SIDE for r in rules)
        orientation_policy = OrientationPolicy(
            allow_upright=bool(orientation["allowUpright"]) if "allowUpright" in orientation else (_has_upright_rule or not rules),
            allow_flat=bool(orientation["allowFlat"]) if "allowFlat" in orientation else _has_flat_rule,
            allow_side=bool(orientation["allowSide"]) if "allowSide" in orientation else _has_side_rule,
            rules=tuple(rules),
            max_flat_stack_layers=int(orientation.get("maxFlatLayers", 1)),
            flat_only_on_top=bool(orientation.get("flatOnlyOnTop", False)),
            source=source(orientation),
        )

        stability_policy = StabilityPolicy(
            source=source(stability),
            anti_tip_required=bool(stability.get("antiTipRequired", True)),
            min_support_ratio=float(stability.get("minSupportRatio", 0.70)),
            max_unsupported_span_m=float(stability.get("maxUnsupportedSpan", 0.10)),
            group_stability_required=bool(stability.get("groupStabilityRequired", True)),
            wall_stability_required=bool(stability.get("wallStabilityRequired", True)),
        )
        compression_policy = CompressionPolicy(
            source=source(compression),
            max_top_load_kg=(float(compression["maxTopLoad"]) if compression.get("maxTopLoad") is not None else None),
            max_pressure_kg_m2=(float(compression["maxPressureKgM2"]) if compression.get("maxPressureKgM2") is not None else None),
        )
        max_layers_p = int(stack["maxStackLayers"]) if stack.get("maxStackLayers") is not None else None
        raw_allow_top_p = stack.get("allowStackingOnTop")
        raw_stack_self_p = stack.get("stackOnSelf")
        top_perm_p = stack.get("topStackPermission")

        if top_perm_p == "SELF_ONLY":
            allow_top_p = False
            stack_self_p = True
        elif top_perm_p == "FORBIDDEN":
            allow_top_p = False
            stack_self_p = False
        elif top_perm_p == "ALLOW_ALL":
            allow_top_p = True
            stack_self_p = True
        elif raw_allow_top_p is False:
            allow_top_p = False
            if raw_stack_self_p is not None:
                stack_self_p = bool(raw_stack_self_p)
            else:
                stack_self_p = True if (max_layers_p is None or max_layers_p > 1) else False
        else:
            allow_top_p = bool(raw_allow_top_p) if raw_allow_top_p is not None else True
            stack_self_p = bool(raw_stack_self_p) if raw_stack_self_p is not None else True

        # 承压/压强：profile 词汇为 compressionPolicy.maxTopLoad/maxPressureKgM2；
        # 兼容扁平货单/UI 使用的 maxBearingKg/maxPressureKgM2 别名，避免用户
        # 在 cargoProfile 里写 stackPolicy.maxBearingKg 却不生效（静默忽略）。
        _bearing_alias = stack.get("maxBearingKg")
        _pressure_alias = stack.get("maxPressureKgM2")
        _eff_bearing = (
            compression_policy.max_top_load_kg if compression_policy.max_top_load_kg is not None
            else (float(_bearing_alias) if _bearing_alias is not None else None)
        )
        _eff_pressure = (
            compression_policy.max_pressure_kg_m2 if compression_policy.max_pressure_kg_m2 is not None
            else (float(_pressure_alias) if _pressure_alias is not None else None)
        )
        _fragile_flag = bool(handling.get("fragile", False))
        _raw_forbidden_above = stack.get("forbiddenAboveCategories")
        if _raw_forbidden_above is not None:
            _forbidden_above = tuple(CargoClass(str(v).upper()) for v in _raw_forbidden_above)
        elif _fragile_flag and allow_top_p and _eff_bearing is None and _eff_pressure is None:
            # 显式标记易碎且开放顶部堆叠、未填定量承重时，默认严禁重货压顶
            _forbidden_above = (CargoClass.HEAVY,)
        else:
            _forbidden_above = ()
        stack_policy = StackingPolicy(
            max_stack_layers=max_layers_p,
            max_bearing_kg=_eff_bearing,
            max_pressure_kg_m2=_eff_pressure,
            min_support_ratio=stability_policy.min_support_ratio,
            max_unsupported_span_m=stability_policy.max_unsupported_span_m,
            allow_stacking_on_top=allow_top_p,
            must_be_on_floor=bool(stack.get("mustBeOnFloor", False)),
            stack_on_self=stack_self_p,
            allowed_above_categories=tuple(CargoClass(str(v).upper()) for v in stack.get("allowedAboveCategories", ())),
            forbidden_above_categories=_forbidden_above,
            source=source(stack),
        )
        _raw_kit_gid = placement.get("kitGroupId", placement.get("kit_group_id"))
        _kit_group_id = str(_raw_kit_gid).strip() if _raw_kit_gid is not None and str(_raw_kit_gid).strip() else None
        _raw_kit_qty = placement.get("kitUnitQty", placement.get("kit_unit_qty", 1))
        _kit_unit_qty = max(1, int(_raw_kit_qty)) if _raw_kit_qty is not None else 1
        placement_policy = PlacementPolicy(
            source=source(placement),
            load_priority=int(placement.get("loadPriority", 0)),
            reduction_allowed=bool(placement.get("reductionAllowed", False)),
            minimum_quantity=int(placement.get("minimumQuantity", 0)),
            packing_roles=tuple(PackingRole(str(v).upper()) for v in placement.get("packingRoles", ("MAIN_WALL",))),
            kit_group_id=_kit_group_id,
            kit_unit_qty=_kit_unit_qty,
        )
        zone_policy = ZonePolicy(
            source=source(zone),
            preferred=tuple(ZoneType(str(v).upper()) for v in zone.get("preferred", ())),
            required=tuple(ZoneType(str(v).upper()) for v in zone.get("required", ())),
            forbidden=tuple(ZoneType(str(v).upper()) for v in zone.get("forbidden", ())),
        )
        topfill_policy = TopFillPolicy(
            source=source(topfill),
            explicit_enabled=(bool(topfill["enabled"]) if "enabled" in topfill else None),
            admission_state=TopFillAdmissionState(str(topfill.get(
                "state",
                "ALLOW" if topfill.get("enabled", False) else (
                    "AUTO" if source(topfill) == PolicySource.DEFAULT else "DENY"
                ),
            )).upper()),
            enabled=bool(topfill.get("enabled", False)),
            allowed_orientations=tuple(OrientationMode(str(v).upper()) for v in topfill.get("allowedOrientations", ())),
            conditional_orientations=tuple(OrientationMode(str(v).upper()) for v in topfill.get("conditionalOrientations", ())),
            max_layers=int(topfill.get("maxLayers", 0)),
            min_base_height=float(topfill.get("minBaseHeight", 0.0)),
            min_support_ratio=float(topfill.get("minSupportRatio", stability_policy.min_support_ratio)),
            residual_height_target=(float(topfill["residualHeightTarget"]) if topfill.get("residualHeightTarget") is not None else None),
        )
        _raw_bulge = geometry.get("bulgeXyM", geometry.get("bulge_xy_m", 0.0))
        _bulge_xy_m = max(0.0, float(_raw_bulge)) if _raw_bulge is not None else 0.0
        _raw_manual_lift = handling.get("maxManualLiftZM", handling.get("max_manual_lift_z_m"))
        _max_manual_lift_z_m = (
            max(0.0, float(_raw_manual_lift)) if _raw_manual_lift is not None else None
        )
        _raw_seg_tag = handling.get("segregationTag", handling.get("segregation_tag"))
        _seg_tag = (
            str(_raw_seg_tag).strip().upper()
            if _raw_seg_tag is not None and str(_raw_seg_tag).strip()
            else None
        )
        _raw_incomp = handling.get("incompatibleTags", handling.get("incompatible_tags", ()))
        if isinstance(_raw_incomp, str):
            _incomp_tags = tuple(t.strip().upper() for t in _raw_incomp.split(",") if t.strip())
        else:
            _incomp_tags = tuple(
                str(t).strip().upper() for t in (_raw_incomp or ()) if str(t).strip()
            )
        _raw_min_sep = handling.get("minSeparationM", handling.get("min_separation_m", 0.05))
        _min_sep_m = max(0.0, float(_raw_min_sep)) if _raw_min_sep is not None else 0.05
        return CargoProfile(
            geometry_policy=GeometryPolicy(
                source=source(geometry),
                clearance_m=float(geometry.get("clearanceM", 0.0)),
                bulge_xy_m=_bulge_xy_m,
            ),
            orientation_policy=orientation_policy,
            placement_policy=placement_policy,
            stack_policy=stack_policy,
            compression_policy=compression_policy,
            stability_policy=stability_policy,
            top_fill_policy=topfill_policy,
            zone_policy=zone_policy,
            handling_policy=HandlingPolicy(
                source=source(handling),
                keep_upright=bool(handling.get("keepUpright", True)),
                fragile=bool(handling.get("fragile", False)),
                special_instructions=tuple(str(v) for v in handling.get("specialInstructions", ())),
                max_manual_lift_z_m=_max_manual_lift_z_m,
                segregation_tag=_seg_tag,
                incompatible_tags=_incomp_tags,
                min_separation_m=_min_sep_m,
            ),
            source_audit=tuple(source_audit),
        )


def _parse_unload_stop(raw):
    """解析卸货站序（兼容字符串数字/空值）。"""
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val >= 1 else None


class InputAdapter:
    """
    Translates raw input payload into canonical ContainerSpec and CargoSKUs.
    """

    @staticmethod
    def parse_container(raw_container: Dict[str, Any]) -> ContainerSpec:
        """
        Extracts container dimensions and parameters into canonical ContainerSpec.
        Handles both usable {L, W, H} and inner {x, y, z}.
        Canonical: x = length (L), y = width (W), z = height (H)
        """
        code = raw_container.get('code') or raw_container.get('type') or 'CONTAINER'
        
        # Dimensions
        if 'usable' in raw_container:
            usable = raw_container['usable']
            x = float(usable['L'])
            y = float(usable['W'])
            z = float(usable['H'])
        elif 'inner' in raw_container:
            inner = raw_container['inner']
            x = float(inner['x'])
            y = float(inner['y'])
            z = float(inner['z'])
        else:
            x = float(raw_container.get('L', raw_container.get('x', 12.032)))
            y = float(raw_container.get('W', raw_container.get('y', 2.352)))
            z = float(raw_container.get('H', raw_container.get('z', 2.698)))

        # Max payload
        max_payload_kg = 26500.0
        if 'maxPayloadKg' in raw_container:
            max_payload_kg = float(raw_container['maxPayloadKg'])
        elif 'maxPayloadTons' in raw_container:
            max_payload_kg = float(raw_container['maxPayloadTons']) * 1000.0

        raw_top_clearance = raw_container.get(
            'topForkliftClearanceM',
            raw_container.get('top_forklift_clearance_m', 0.0),
        )
        top_forklift_clearance_m = max(0.0, float(raw_top_clearance)) if raw_top_clearance is not None else 0.0

        return ContainerSpec(
            code=str(code),
            inner_dim=BoxDim(x=x, y=y, z=z),
            max_payload_kg=max_payload_kg,
            door_zone_length_m=float(raw_container.get('doorZoneLengthM', 1.2)),
            rear_zone_length_m=float(raw_container.get('rearZoneLengthM', 1.0)),
            top_forklift_clearance_m=top_forklift_clearance_m,
        )

    @staticmethod
    def parse_cargo_list(
        raw_manifest: List[Dict[str, Any]],
        cargo_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> List[CargoSKU]:
        """
        Extracts and normalizes raw manifest items into a list of canonical CargoSKU instances.
        """
        cargo_skus: List[CargoSKU] = []

        for item in raw_manifest:
            # Handle nested source (devkit format) or flat format (legacy test_suite format)
            src = item.get('source', item)
            sku_id = str(item.get('sku', src.get('sku', f"SKU-{len(cargo_skus)+1:02d}")))
            name = str(item.get('name', src.get('name', sku_id)))

            # Normalize product L/W/H before mapping onto canonical X/Y/Z.
            box = InputNormalizer.normalize_box_dim(src)

            # Quantity
            req_qty = int(src.get('quantity', src.get('qty', 1)))
            req_text = str(src.get('requirement', ''))

            # Weight (in kg) with smart normalization:
            # 1) Missing/non-positive weight falls back to density estimation (180 kg/m³, min 0.2 kg)
            #    instead of a flat 1.0 kg that distorts bearing/CoG checks on large boxes.
            # 2) Detect whether the input weight is total batch weight mistakenly entered as per-box weight.
            vol_m3 = max(1e-5, box.x * box.y * box.z)
            raw_weight_val = src.get('weight', src.get('weightKg', item.get('weight', item.get('weightKg'))))
            if raw_weight_val is None or float(raw_weight_val) <= 0:
                weight_kg = round(max(0.2, vol_m3 * 180.0), 3)
            else:
                raw_weight = float(raw_weight_val)
                if req_qty > 1 and raw_weight > 0:
                    raw_density = raw_weight / vol_m3
                    per_box_weight = raw_weight / req_qty
                    per_box_density = per_box_weight / vol_m3
                    # Normal packaged freight density is usually 30 ~ 800 kg/m3. Solid steel is ~7850 kg/m3.
                    # Only if raw density > 8000 kg/m3 (impossible even for pure solid steel) while
                    # per_box_density is within normal freight range (20 ~ 1200 kg/m3), normalize to per_box_weight.
                    if raw_density > 8000.0 and 20.0 <= per_box_density <= 1200.0:
                        weight_kg = round(per_box_weight, 3)
                    else:
                        weight_kg = raw_weight
                else:
                    weight_kg = raw_weight

            profile_ref = item.get('cargoProfileRef', src.get('cargoProfileRef'))
            if profile_ref is not None:
                if cargo_profiles is None:
                    profile_raw = None
                elif profile_ref not in cargo_profiles:
                    raise ValueError(f"Unknown cargoProfileRef for {sku_id}: {profile_ref!r}")
                else:
                    profile_raw = cargo_profiles[profile_ref]
            else:
                profile_raw = item.get('cargoProfile', src.get('cargoProfile'))
            profile = InputNormalizer.parse_cargo_profile(profile_raw) if profile_raw is not None else None
            placement_rules = item.get('placement_rules') or src.get('placement_rules')

            if profile is not None:
                is_elastic = profile.placement_policy.reduction_allowed
                min_qty = (
                    profile.placement_policy.minimum_quantity
                    if is_elastic else max(profile.placement_policy.minimum_quantity, req_qty)
                )
            else:
                explicit_elastic = item.get('isElastic', src.get('isElastic'))
                if explicit_elastic is None and isinstance(placement_rules, dict) and 'is_elastic' in placement_rules:
                    explicit_elastic = placement_rules.get('is_elastic')
                is_elastic = InputNormalizer.parse_elasticity(req_text, explicit_elastic)
                min_qty = int(src.get('minQuantity', 0 if is_elastic else req_qty))
            quantity = QuantityPlan(
                required=req_qty,
                min_quantity=min_qty,
                max_quantity=src.get('maxQuantity'),
                is_elastic=is_elastic
            )

            # Parse Requirement Text (Adapter-only!)
            if profile is not None:
                zones = profile.zone_policy.required or profile.zone_policy.preferred
                zone = zones[0] if zones else None
                roles = profile.placement_policy.packing_roles
            else:
                zone, roles = InputNormalizer.parse_zone_and_roles(req_text)
                if isinstance(placement_rules, dict):
                    zp = str(placement_rules.get('zone_preference', '')).upper()
                    if zp == 'DOOR' or placement_rules.get('is_door_stopper'):
                        if zone is None or zone == ZoneType.ANY:
                            zone = ZoneType.DOOR
                        if PackingRole.DOOR_SEAL not in roles:
                            roles = roles + (PackingRole.DOOR_SEAL,)
                    elif zp == 'REAR':
                        if zone is None or zone == ZoneType.ANY:
                            zone = ZoneType.REAR
                        if PackingRole.FOUNDATION not in roles:
                            roles = roles + (PackingRole.FOUNDATION,)
            
            # If explicit door zone allowance was given in legacy flag
            if item.get('allowDoorZone') or src.get('allowDoorZone'):
                if PackingRole.DOOR_SEAL not in roles:
                    roles = roles + (PackingRole.DOOR_SEAL,)

            # Policies: merge item and src so top-level properties like allowedOrientation and maxStackLayers are preserved
            policy_src = dict(src)
            policy_src.setdefault('name', name)
            policy_src.setdefault('requirement', req_text)
            policy_src['_resolved_weight_kg'] = weight_kg
            for k in (
                'allowedOrientation', 'allowFlat', 'allowSide', 'allowUpright', 'keepUpright',
                'orientationRules', 'maxFlatLayers', 'max_flat_layers', 'max_flat_stack_layers',
                'flatOnlyOnTop', 'flat_only_on_top',
                'maxStackLayers', 'max_stack_layers', 'max_stack',
                'maxBearingKg', 'maxStackWeight', 'maxPressureKgM2', 'minSupportRatio', 'maxUnsupportedSpanM',
                'allowStackingOnTop', 'mustBeOnFloor', 'topStackPermission', 'stackOnSelf',
                'forbiddenAboveCategories', 'allowedAboveCategories', 'fragile',
            ):
                if k in item and k not in policy_src:
                    policy_src[k] = item[k]
                elif k in item and policy_src.get(k) is None:
                    policy_src[k] = item[k]

            if 'flatOnlyOnTop' not in policy_src and policy_src.get('flat_only_on_top') is not None:
                policy_src['flatOnlyOnTop'] = bool(policy_src['flat_only_on_top'])
            if 'maxFlatLayers' not in policy_src:
                _mf = policy_src.get('max_flat_layers', policy_src.get('max_flat_stack_layers'))
                if _mf is not None:
                    policy_src['maxFlatLayers'] = _mf

            if profile is None and isinstance(placement_rules, dict):
                if placement_rules.get('allowed_orientation'):
                    policy_src.setdefault('allowedOrientation', placement_rules['allowed_orientation'])
                if placement_rules.get('upright_only') is True:
                    policy_src.setdefault('keepUpright', True)
                if placement_rules.get('flat_only_on_top') is not None:
                    policy_src.setdefault('flatOnlyOnTop', bool(placement_rules['flat_only_on_top']))
                if placement_rules.get('max_flat_layers') is not None:
                    policy_src.setdefault('maxFlatLayers', placement_rules['max_flat_layers'])
                if placement_rules.get('allow_stacking_on_top') is False:
                    policy_src.setdefault('allowStackingOnTop', False)
                if placement_rules.get('stack_on_self') is not None:
                    policy_src.setdefault('stackOnSelf', bool(placement_rules['stack_on_self']))
                if placement_rules.get('must_be_on_floor') is True:
                    policy_src.setdefault('mustBeOnFloor', True)
                if placement_rules.get('max_stack_layers') is not None:
                    policy_src.setdefault('maxStackLayers', placement_rules['max_stack_layers'])
                if placement_rules.get('max_bearing_kg') is not None:
                    policy_src.setdefault('maxBearingKg', placement_rules['max_bearing_kg'])
                if placement_rules.get('max_pressure_kg_m2') is not None:
                    policy_src.setdefault('maxPressureKgM2', placement_rules['max_pressure_kg_m2'])
                if placement_rules.get('min_support_ratio') is not None:
                    policy_src.setdefault('minSupportRatio', placement_rules['min_support_ratio'])
                if placement_rules.get('max_unsupported_span_m') is not None:
                    policy_src.setdefault('maxUnsupportedSpanM', placement_rules['max_unsupported_span_m'])
                if placement_rules.get('top_stack_permission'):
                    policy_src.setdefault('topStackPermission', placement_rules['top_stack_permission'])
                if placement_rules.get('fragile') is True:
                    policy_src.setdefault('fragile', True)

            ori_policy = profile.orientation_policy if profile is not None else InputNormalizer.parse_orientation_policy(policy_src)
            stack_policy = profile.stack_policy if profile is not None else InputNormalizer.parse_stacking_policy(policy_src)
            if (
                profile is not None
                and stack_policy.allow_stacking_on_top
                and stack_policy.max_bearing_kg is None
                and stack_policy.max_pressure_kg_m2 is None
                and InputNormalizer._GLASS_FRAGILE_RE.search(f"{name} {req_text}")
            ):
                from dataclasses import replace
                _auto_bearing = round(max(float(weight_kg) * 2.0, 20.0), 1) if float(weight_kg) > 0 else 25.0
                stack_policy = replace(stack_policy, max_bearing_kg=_auto_bearing)
            cargo_class = InputNormalizer.classify_cargo_class(name, req_text, box, weight_kg)
            _explicit_fragile = bool(
                (profile is not None and profile.handling_policy.fragile)
                or item.get("fragile") is True
                or src.get("fragile") is True
                or (isinstance(placement_rules, dict) and placement_rules.get("fragile") is True)
            )
            if _explicit_fragile and cargo_class != CargoClass.DEFORMABLE:
                cargo_class = CargoClass.FRAGILE

            # M2/M3 工艺公差、作业安全、齐套绑定与货物隔离扁平字段解析（仅在显式提供时合成或补充 CargoProfile，默认零影响）
            _flat_bulge = next(
                (v for v in (item.get("bulgeXyM"), item.get("bulge_xy_m"), src.get("bulgeXyM"), src.get("bulge_xy_m")) if v is not None),
                None,
            )
            _flat_manual_lift = next(
                (v for v in (item.get("maxManualLiftZM"), item.get("max_manual_lift_z_m"), src.get("maxManualLiftZM"), src.get("max_manual_lift_z_m")) if v is not None),
                None,
            )
            _flat_kit_gid = next(
                (v for v in (item.get("kitGroupId"), item.get("kit_group_id"), src.get("kitGroupId"), src.get("kit_group_id")) if v is not None and str(v).strip()),
                None,
            )
            _flat_kit_qty = next(
                (v for v in (item.get("kitUnitQty"), item.get("kit_unit_qty"), src.get("kitUnitQty"), src.get("kit_unit_qty")) if v is not None),
                None,
            )
            _flat_seg_tag = next(
                (v for v in (item.get("segregationTag"), item.get("segregation_tag"), src.get("segregationTag"), src.get("segregation_tag")) if v is not None and str(v).strip()),
                None,
            )
            _flat_incomp = next(
                (v for v in (item.get("incompatibleTags"), item.get("incompatible_tags"), src.get("incompatibleTags"), src.get("incompatible_tags")) if v is not None),
                None,
            )
            _flat_min_sep = next(
                (v for v in (item.get("minSeparationM"), item.get("min_separation_m"), src.get("minSeparationM"), src.get("min_separation_m")) if v is not None),
                None,
            )
            _has_m2_m3_flat = any(
                v is not None
                for v in (
                    _flat_bulge,
                    _flat_manual_lift,
                    _flat_kit_gid,
                    _flat_kit_qty,
                    _flat_seg_tag,
                    _flat_incomp,
                    _flat_min_sep,
                )
            )
            if _has_m2_m3_flat:
                _bulge_val = max(0.0, float(_flat_bulge)) if _flat_bulge is not None else (
                    profile.geometry_policy.bulge_xy_m if profile is not None else 0.0
                )
                _lift_val = max(0.0, float(_flat_manual_lift)) if _flat_manual_lift is not None else (
                    profile.handling_policy.max_manual_lift_z_m if profile is not None else None
                )
                _kit_gid_val = str(_flat_kit_gid).strip() if _flat_kit_gid is not None else (
                    profile.placement_policy.kit_group_id if profile is not None else None
                )
                _kit_qty_val = max(1, int(_flat_kit_qty)) if _flat_kit_qty is not None else (
                    profile.placement_policy.kit_unit_qty if profile is not None else 1
                )
                _seg_tag_val = str(_flat_seg_tag).strip().upper() if _flat_seg_tag is not None else (
                    profile.handling_policy.segregation_tag if profile is not None else None
                )
                if _flat_incomp is not None:
                    if isinstance(_flat_incomp, str):
                        _incomp_val = tuple(t.strip().upper() for t in _flat_incomp.split(",") if t.strip())
                    else:
                        _incomp_val = tuple(str(t).strip().upper() for t in _flat_incomp if str(t).strip())
                else:
                    _incomp_val = profile.handling_policy.incompatible_tags if profile is not None else ()
                _min_sep_val = max(0.0, float(_flat_min_sep)) if _flat_min_sep is not None else (
                    profile.handling_policy.min_separation_m if profile is not None else 0.05
                )
                if profile is None:
                    profile = CargoProfile(
                        geometry_policy=GeometryPolicy(
                            source=PolicySource.USER_DEFINED if _flat_bulge is not None else PolicySource.DEFAULT,
                            bulge_xy_m=_bulge_val,
                        ),
                        orientation_policy=ori_policy,
                        placement_policy=PlacementPolicy(
                            source=PolicySource.USER_DEFINED if (_flat_kit_gid is not None or _flat_kit_qty is not None) else PolicySource.DEFAULT,
                            reduction_allowed=is_elastic,
                            minimum_quantity=min_qty,
                            packing_roles=roles,
                            kit_group_id=_kit_gid_val,
                            kit_unit_qty=_kit_qty_val,
                        ),
                        stack_policy=stack_policy,
                        handling_policy=HandlingPolicy(
                            source=PolicySource.USER_DEFINED if (_flat_manual_lift is not None or _flat_seg_tag is not None or _flat_incomp is not None) else PolicySource.DEFAULT,
                            max_manual_lift_z_m=_lift_val,
                            segregation_tag=_seg_tag_val,
                            incompatible_tags=_incomp_val,
                            min_separation_m=_min_sep_val,
                        ),
                    )
                else:
                    profile = CargoProfile(
                        geometry_policy=GeometryPolicy(
                            source=profile.geometry_policy.source,
                            clearance_m=profile.geometry_policy.clearance_m,
                            bulge_xy_m=_bulge_val if profile.geometry_policy.bulge_xy_m == 0.0 else profile.geometry_policy.bulge_xy_m,
                        ),
                        orientation_policy=profile.orientation_policy,
                        placement_policy=PlacementPolicy(
                            source=profile.placement_policy.source,
                            load_priority=profile.placement_policy.load_priority,
                            reduction_allowed=profile.placement_policy.reduction_allowed,
                            minimum_quantity=profile.placement_policy.minimum_quantity,
                            packing_roles=profile.placement_policy.packing_roles,
                            kit_group_id=_kit_gid_val if profile.placement_policy.kit_group_id is None else profile.placement_policy.kit_group_id,
                            kit_unit_qty=_kit_qty_val if profile.placement_policy.kit_unit_qty == 1 else profile.placement_policy.kit_unit_qty,
                        ),
                        stack_policy=profile.stack_policy,
                        compression_policy=profile.compression_policy,
                        stability_policy=profile.stability_policy,
                        top_fill_policy=profile.top_fill_policy,
                        zone_policy=profile.zone_policy,
                        handling_policy=HandlingPolicy(
                            source=profile.handling_policy.source,
                            keep_upright=profile.handling_policy.keep_upright,
                            fragile=profile.handling_policy.fragile,
                            special_instructions=profile.handling_policy.special_instructions,
                            max_manual_lift_z_m=_lift_val if profile.handling_policy.max_manual_lift_z_m is None else profile.handling_policy.max_manual_lift_z_m,
                            segregation_tag=_seg_tag_val if profile.handling_policy.segregation_tag is None else profile.handling_policy.segregation_tag,
                            incompatible_tags=_incomp_val if not profile.handling_policy.incompatible_tags else profile.handling_policy.incompatible_tags,
                            min_separation_m=_min_sep_val if _flat_min_sep is not None else profile.handling_policy.min_separation_m,
                        ),
                        source_audit=profile.source_audit,
                    )

            # Color
            color_hex = item.get('color', src.get('color'))
            if color_hex is not None:
                color_hex = int(color_hex)

            cargo = CargoSKU(
                sku_id=sku_id,
                name=name,
                box=box,
                weight_kg=weight_kg,
                quantity=quantity,
                orientation_policy=ori_policy,
                stacking_policy=stack_policy,
                cargo_class=cargo_class,
                packing_roles=roles,
                target_zone=zone,
                color_hex=color_hex,
                source_requirement_text=req_text,
                unload_stop=_parse_unload_stop(
                    item.get(
                        "unloadStop",
                        src.get(
                            "unloadStop",
                            placement_rules.get("unload_stop") if isinstance(placement_rules, dict) else None,
                        ),
                    )
                ),
                cargo_profile=profile,
            )
            cargo_skus.append(cargo)

        return cargo_skus


class OutputAdapter:
    """
    Translates Solver V2 canonical solutions into standard V2 API schemas and frontend / legacy visualizer formats.
    Strictly adheres to contracts/API_V2.md and contracts/COORDINATES.md.
    """

    @staticmethod
    def to_v2_response(
        solution: Any,
        container: Optional[ContainerSpec] = None,
        cargo_list: Optional[List[CargoSKU]] = None,
        solution_id: Optional[str] = None,
        version: int = 1,
        warnings: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Formats Solver V2 Solution according to contracts/API_V2.md and schemas/solution_v2.schema.json.
        Canonical Coordinates:
          x: longitudinal / inner wall -> doors [0, Lx]
          y: lateral / width [0, Ly]
          z: vertical / floor -> roof [0, Lz]
        """
        if solution is None:
            return {
                "solutionId": solution_id or "sol_empty",
                "version": version,
                "solverVersion": "v2.0.0",
                "placements": [],
                "unloaded": [],
                "metrics": {
                    "volumeUtilizationPct": 0.0,
                    "totalWeightKg": 0.0,
                    "placedCount": 0,
                    "unplacedCount": 0,
                },
                "telemetry": {},
                "warnings": warnings or ["Empty solution provided"],
            }

        sid = solution_id or getattr(solution, "solution_id", f"sol_{int(time.time()*1000)}")
        sol_version = version

        placements_data = []
        placed_sku_counts: Dict[str, int] = {}
        total_weight = 0.0
        used_volume = 0.0

        # Compute CoG accumulators
        sum_wx = 0.0
        sum_wy = 0.0
        sum_wz = 0.0

        for p in getattr(solution, "placements", []):
            pos_x = float(p.position.x)
            pos_y = float(p.position.y)
            pos_z = float(p.position.z)
            dx = float(p.orientation.dx)
            dy = float(p.orientation.dy)
            dz = float(p.orientation.dz)
            w_kg = float(p.weight_kg)
            vol = dx * dy * dz

            total_weight += w_kg
            used_volume += vol
            placed_sku_counts[p.sku_id] = placed_sku_counts.get(p.sku_id, 0) + 1

            # Centroid of box
            cx = pos_x + dx / 2.0
            cy = pos_y + dy / 2.0
            cz = pos_z + dz / 2.0
            sum_wx += cx * w_kg
            sum_wy += cy * w_kg
            sum_wz += cz * w_kg

            placements_data.append({
                "placementId": p.placement_id,
                "instanceId": p.instance_id,
                "skuId": p.sku_id,
                "x": round(pos_x, 4),
                "y": round(pos_y, 4),
                "z": round(pos_z, 4),
                "dx": round(dx, 4),
                "dy": round(dy, 4),
                "dz": round(dz, 4),
                "weightKg": round(w_kg, 2),
                "context": p.context.value if hasattr(p.context, "value") else str(p.context),
                "stepIndex": getattr(p, "step_index", 0),
            })

        # Build unloaded list
        unloaded_data = []
        if cargo_list:
            for s in cargo_list:
                placed = placed_sku_counts.get(s.sku_id, 0)
                rem = max(0, s.quantity.required - placed)
                if rem > 0:
                    unloaded_data.append({
                        "skuId": s.sku_id,
                        "name": s.name,
                        "unloadedCount": rem,
                        "requiredCount": s.quantity.required,
                        "isElastic": s.quantity.is_elastic,
                    })

        # Container specs and volume
        cont_vol = container.volume if container else (12.032 * 2.352 * 2.698)
        cont_lx = container.Lx if container else 12.032
        cont_ly = container.Ly if container else 2.352
        cont_lz = container.Lz if container else 2.698
        max_payload = container.max_payload_kg if container else 26500.0

        vol_util = round((used_volume / cont_vol) * 100.0, 2) if cont_vol > 0 else 0.0

        # Center of gravity metrics
        if total_weight > 0:
            cog_x = sum_wx / total_weight
            cog_y = sum_wy / total_weight
            cog_z = sum_wz / total_weight
            mid_y = cont_ly / 2.0
            mid_x = cont_lx / 2.0
            lat_offset_pct = abs((cog_y - mid_y) / cont_ly) * 100.0 if cont_ly > 0 else 0.0
            long_offset_pct = ((cog_x - mid_x) / cont_lx) * 100.0 if cont_lx > 0 else 0.0
        else:
            cog_x, cog_y, cog_z = cont_lx / 2.0, cont_ly / 2.0, cont_lz / 2.0
            lat_offset_pct = 0.0
            long_offset_pct = 0.0

        metrics = {
            "volumeUtilizationPct": vol_util,
            "usedVolumeM3": round(used_volume, 3),
            "containerVolumeM3": round(cont_vol, 3),
            "totalWeightKg": round(total_weight, 2),
            "totalWeightTons": round(total_weight / 1000.0, 2),
            "maxPayloadKg": max_payload,
            "isOverweight": total_weight > max_payload,
            "placedCount": len(placements_data),
            "unplacedCount": sum(item["unloadedCount"] for item in unloaded_data),
            "cog": {
                "x": round(cog_x, 3),
                "y": round(cog_y, 3),
                "z": round(cog_z, 3),
                "latOffsetPercent": round(lat_offset_pct, 1),
                "longOffsetPercent": round(long_offset_pct, 1),
                "isLatBalanced": lat_offset_pct <= 5.0,
                "isLongBalanced": abs(long_offset_pct) <= 10.0,
            },
        }

        # Telemetry
        raw_telemetry = getattr(solution, "telemetry", None)
        telemetry_data = raw_telemetry.to_dict() if hasattr(raw_telemetry, "to_dict") else (raw_telemetry or {})

        val_result = getattr(solution, "validation_result", None)
        warn_list = list(warnings or [])
        if val_result and not getattr(val_result, "is_valid", True):
            for rej in getattr(val_result, "rejection_reasons", []):
                warn_list.append(f"Validation warning: {rej}")

        return {
            "solutionId": sid,
            "version": sol_version,
            "solverVersion": "v2.0.0",
            "placements": placements_data,
            "unloaded": unloaded_data,
            "metrics": metrics,
            "telemetry": telemetry_data,
            "warnings": warn_list,
        }

    @staticmethod
    def to_legacy_response(
        solution: Any,
        container: Optional[ContainerSpec] = None,
        cargo_list: Optional[List[CargoSKU]] = None,
        version: int = 1,
        elapsed_ms: float = 0.0,
    ) -> Dict[str, Any]:
        """
        Converts canonical solution to Three.js visualizer response format.
        Maps canonical placements to legacy 'placedBoxes' with color, name, and visual coords.
        """
        v2_resp = OutputAdapter.to_v2_response(
            solution=solution,
            container=container,
            cargo_list=cargo_list,
            version=version,
        )

        sku_meta_map: Dict[str, Dict[str, Any]] = {}
        if cargo_list:
            for s in cargo_list:
                sku_meta_map[s.sku_id] = {
                    "name": s.name,
                    "color": s.color_hex if s.color_hex is not None else 0x3b82f6,
                    "requirement": s.source_requirement_text or "随意放置",
                    "unloadStop": getattr(s, "unload_stop", None),
                }

        # Build placedBoxes for Three.js visualizer
        # In legacy format:
        # x: longitudinal [0, Lx]
        # y: vertical / height [0, Lz]  (Note: In legacy packer, item.y was height)
        # z: lateral / width [0, Ly]     (Note: In legacy packer, item.z was width)
        # w: dx (along x)
        # h: dz (along z - height)
        # d: dy (along y - width)
        placed_boxes = []
        for p in getattr(solution, "placements", []):
            meta = sku_meta_map.get(p.sku_id, {})
            # Canonical: x=longitudinal, y=width, z=height, dx, dy, dz
            # Legacy expected placedBox:
            # x = canonical x
            # y = canonical z (height from floor)
            # z = canonical y (lateral from left)
            # w = canonical dx (longitudinal length)
            # h = canonical dz (height)
            # d = canonical dy (lateral width)
            placed_boxes.append({
                "id": p.placement_id,
                "sku": p.sku_id,
                "name": meta.get("name", p.sku_id),
                "color": meta.get("color", 0x3b82f6),
                "weight": round(p.weight_kg, 2),
                "requirement": meta.get("requirement", "随意放置"),
                "x": round(p.position.x, 4),
                "y": round(p.position.z, 4),
                "z": round(p.position.y, 4),
                "w": round(p.orientation.dx, 4),
                "h": round(p.orientation.dz, 4),
                "d": round(p.orientation.dy, 4),
                "stepIndex": getattr(p, "step_index", 0),
                "unloadStop": meta.get("unloadStop"),
                "context": p.context.value if hasattr(p.context, "value") else str(p.context),
                # Also include canonical coords for V2-aware visualizers
                "canonical": {
                    "x": round(p.position.x, 4),
                    "y": round(p.position.y, 4),
                    "z": round(p.position.z, 4),
                    "dx": round(p.orientation.dx, 4),
                    "dy": round(p.orientation.dy, 4),
                    "dz": round(p.orientation.dz, 4),
                }
            })

        metrics = v2_resp["metrics"]
        cog = metrics["cog"]

        return {
            "success": True,
            "status": "success",
            "solverVersion": "v2.0.0",
            "solutionId": v2_resp["solutionId"],
            "version": v2_resp["version"],
            "totalCount": metrics["placedCount"],
            "totalPlaced": metrics["placedCount"],
            "totalUnplacedCount": metrics["unplacedCount"],
            "totalCollisions": 0,
            "usedVol": metrics["usedVolumeM3"],
            "utilization": metrics["volumeUtilizationPct"],
            "totalMassKg": metrics["totalWeightKg"],
            "totalWeightTons": metrics["totalWeightTons"],
            "maxPayloadKg": metrics["maxPayloadKg"],
            "isOverweight": metrics["isOverweight"],
            "cog": cog,
            "constraints": {
                "doorZoneViolations": 0,
                "pressureBlocked": 0,
                "supportBlocked": 0,
            },
            "flatness": {
                "maxWallGap": 0.0,
                "topNotchCount": 0,
                "maxTopGap": 0.0,
            },
            "placedBoxes": placed_boxes,
            "placements": v2_resp["placements"],
            "unloaded": v2_resp["unloaded"],
            "metrics": v2_resp["metrics"],
            "telemetry": v2_resp["telemetry"],
            "warnings": v2_resp["warnings"],
            "elapsedMs": round(elapsed_ms if elapsed_ms > 0 else v2_resp["telemetry"].get("runtime_ms", 0.0), 2),
        }
