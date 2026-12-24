(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ManifestWorkflow = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const CalculationStatus = Object.freeze({
    EMPTY: 'EMPTY', DRAFT: 'DRAFT', DIRTY: 'DIRTY', RUNNING: 'RUNNING',
    READY: 'READY', FAILED: 'FAILED'
  });

  function deleteSelected(manifest, selectedIds) {
    const selected = selectedIds instanceof Set ? selectedIds : new Set(selectedIds || []);
    return (manifest || []).filter(item => !selected.has(item.sku));
  }

  function validateManifest(manifest) {
    const errors = [];
    const seen = new Set();
    (manifest || []).forEach((item, index) => {
      const path = `SKU[${index}]`;
      const sku = String(item.sku || '').trim();
      if (!sku) errors.push(`${path}.sku 不能为空`);
      else if (seen.has(sku)) errors.push(`${path}.sku ${sku} 重复`);
      seen.add(sku);
      ['w', 'd', 'h', 'weight', 'quantity'].forEach(key => {
        if (!(Number(item[key]) > 0)) errors.push(`${sku || path}.${key} 必须大于0`);
      });
      if (item.minimumQuantity != null && Number(item.minimumQuantity) > Number(item.quantity)) {
        errors.push(`${sku || path}.minimumQuantity 不能超过计划数量`);
      }
      const profile = item.cargoProfile || {};
      const stability = profile.stabilityPolicy || {};
      const support = stability.minSupportRatio ?? item.minSupportRatio;
      if (support != null && (Number(support) < 0 || Number(support) > 1)) {
        errors.push(`${sku || path}.minSupportRatio 必须在0到1之间`);
      }
      const span = stability.maxUnsupportedSpan ?? item.maxUnsupportedSpanM;
      if (span != null && Number(span) < 0) errors.push(`${sku || path}.maxUnsupportedSpan 不能为负`);
      const handling = profile.handlingPolicy || {};
      const orientation = profile.orientationPolicy || {};
      if (handling.keepUpright === true && (orientation.allowFlat === true || orientation.allowSide === true)) {
        errors.push(`${sku || path} 保持直立与开放平放/侧卧冲突`);
      }
    });
    return { valid: errors.length === 0, errors };
  }

  function doorPolicyStatus(item) {
    const profile = item && item.cargoProfile;
    if (profile) {
      const placement = profile.placementPolicy || {};
      const zone = profile.zonePolicy || {};
      const roles = (placement.packingRoles || []).map(value => String(value).toUpperCase());
      const zones = [...(zone.required || []), ...(zone.preferred || [])]
        .map(value => String(value).toUpperCase());
      const declared = roles.includes('DOOR_SEAL') || zones.includes('DOOR');
      return {
        declared,
        source: 'CARGO_PROFILE',
        conflict: !declared && /封柜门|封门|门区|door(?:_zone)?|door\s*seal/i.test(String(item.requirement || ''))
      };
    }
    return {
      declared: Boolean(item && (item.allowDoorZone === true || item.doorAllowed === true ||
        item.door_allowed === true || /封柜门|封门|门区|door(?:_zone)?|door\s*seal/i.test(String(item.requirement || '')))),
      source: 'LEGACY_EXPLICIT_RULE',
      conflict: false
    };
  }

  // Cheap request preflight only. The backend remains authoritative for exact
  // door-wall coverage, orientation and stability validation.
  function validateDoorWallAdmission(manifest, container) {
    const width = Number(container && (container.intW ?? container.width ?? container.W ??
      (container.usable && container.usable.W)));
    const height = Number(container && (container.intH ?? container.height ?? container.H ??
      (container.usable && container.usable.H)));
    const candidates = [];
    const conflicts = [];
    (manifest || []).forEach(item => {
      const policy = doorPolicyStatus(item);
      if (policy.conflict) conflicts.push(item.sku);
      if (!policy.declared) return;
      const faceWidth = Math.max(Number(item.w) || 0, Number(item.d) || 0);
      const wallFormable = Number(item.quantity) > 0 && Number(item.h) > 0 &&
        (!Number.isFinite(width) || faceWidth <= width + 1e-9) &&
        (!Number.isFinite(height) || Number(item.h) <= height + 1e-9) &&
        Number(item.weight) <= 80;
      candidates.push({ sku: item.sku, source: policy.source, wallFormable });
    });
    const wallFormable = candidates.filter(item => item.wallFormable);
    let code = null;
    if (conflicts.length) code = 'DOOR_PROFILE_CONFLICT';
    const messages = {
      DOOR_PROFILE_CONFLICT: `SKU ${conflicts.join('、')} 的“封柜门”文字与结构化 CargoProfile 冲突，请打开 SKU 参数并重新保存门区规则`,
    };
    return {
      valid: code === null,
      code,
      message: code ? messages[code] : '',
      hasExplicitDoorCargo: candidates.length > 0,
      candidates,
      wallFormableCandidates: wallFormable,
      conflicts
    };
  }

  function buildCargoProfile(item, values) {
    const source = 'USER_DEFINED';
    const orientationMode = values.allowedOrientation || item.allowedOrientation || 'upright';
    const allowUpright = values.allowUpright !== false && orientationMode !== 'flat_only';
    const allowFlat = orientationMode === 'allow_flat' || orientationMode === 'any' || orientationMode === 'flat_only';
    const allowSide = orientationMode === 'allow_side' || orientationMode === 'any';
    const topState = String(values.topFillState || 'AUTO').toUpperCase();
    const flatOnlyOnTop = values.flatOnlyOnTop === true || (values.flatOnlyOnTop !== false && topState === 'ALLOW');
    const parsePositiveNumber = (val) => {
      if (val === null || val === undefined || val === '') return null;
      const num = Number(val);
      return Number.isFinite(num) && num > 0 ? num : null;
    };
    const parseNonNegNumber = (val) => {
      if (val === null || val === undefined || val === '') return null;
      const num = Number(val);
      return Number.isFinite(num) && num >= 0 ? num : null;
    };
    const maxFlatLayers = parsePositiveNumber(values.maxFlatLayers) ?? parsePositiveNumber(values.topFillMaxLayers) ?? 1;
    const flatAllowedRegions = flatOnlyOnTop
      ? ['TOP_FILL']
      : ['MAIN_BODY', 'TOP_FILL', 'DOOR_ZONE'];
    const flatCondition = orientationMode === 'flat_only' ? 'ALWAYS' : 'UPRIGHT_DOES_NOT_FIT';
    const orientationRules = [];

    if (allowUpright) {
      orientationRules.push({
        orientation: 'UPRIGHT', allowedRegions: ['MAIN_BODY', 'TOP_FILL', 'DOOR_ZONE'], condition: 'ALWAYS'
      });
    }
    if (allowFlat) orientationRules.push({
      orientation: 'FLAT', allowedRegions: flatAllowedRegions,
      maxTopFillLayers: maxFlatLayers,
      minBaseHeight: Number(values.topFillMinBaseHeight) || 0,
      minSupportRatio: Number(values.minSupportRatio) || 0.70,
      condition: flatCondition
    });
    if (allowSide) orientationRules.push({
      orientation: 'SIDE', allowedRegions: ['TOP_FILL', 'DOOR_ZONE'], condition: 'EXPLICIT_PROFILE'
    });
    const allowTopBool = values.allowStackingOnTop !== false;
    const maxBearNum = parsePositiveNumber(values.maxBearingKg);
    const maxPresNum = parsePositiveNumber(values.maxPressureKgM2);
    const isFragileBool = Boolean(values.fragile);
    const isPrecisionName = /显示器|一体机|液晶|屏幕|便携屏|电视|面板|精密|易碎|玻璃|monitor|display|screen|tv|panel|glass|fragile|(?:[0-9.]+\s*寸.{0,12}屏)/i.test(String(item && item.name || '') + ' ' + String(item && item.requirement || ''));
    const forbiddenAboveCategories = Array.isArray(values.forbiddenAboveCategories)
      ? values.forbiddenAboveCategories
      : ((isFragileBool || isPrecisionName) && allowTopBool && maxBearNum === null && maxPresNum === null ? ['HEAVY'] : undefined);
    const bulgeXyM = parseNonNegNumber(values.bulgeXyM) ?? 0;
    const maxManualLiftZM = parseNonNegNumber(values.maxManualLiftZM);
    const kitGroupId = values.kitGroupId ? String(values.kitGroupId).trim() : null;
    const kitUnitQty = parsePositiveNumber(values.kitUnitQty) ? Math.max(1, Math.round(Number(values.kitUnitQty))) : 1;
    const segregationTag = values.segregationTag ? String(values.segregationTag).trim().toUpperCase() : null;
    const rawIncompat = values.incompatibleTags;
    const incompatibleTags = Array.isArray(rawIncompat)
      ? rawIncompat.map(t => String(t).trim().toUpperCase()).filter(Boolean)
      : (typeof rawIncompat === 'string'
        ? rawIncompat.split(/[,，]/).map(t => t.trim().toUpperCase()).filter(Boolean)
        : []);
    const minSeparationM = parseNonNegNumber(values.minSeparationM) ?? 0.05;

    return {
      geometryPolicy: {
        source,
        clearanceM: Number(values.clearanceM) || 0,
        bulgeXyM
      },
      orientationPolicy: {
        source, allowUpright, allowFlat, allowSide, maxFlatLayers,
        flatOnlyOnTop,
        rules: orientationRules
      },
      placementPolicy: {
        source, loadPriority: Number(values.loadPriority) || 0,
        reductionAllowed: Boolean(values.reductionAllowed),
        minimumQuantity: Number(values.minimumQuantity) || 0,
        packingRoles: values.packingRoles || ['MAIN_WALL'],
        kitGroupId,
        kitUnitQty
      },
      stackPolicy: {
        source,
        maxStackLayers: Number(values.maxStackLayers) || null,
        topStackPermission: values.topStackPermission || (values.allowStackingOnTop === false ? (Number(values.maxStackLayers) > 1 ? 'SELF_ONLY' : 'FORBIDDEN') : 'ALLOW_ALL'),
        allowStackingOnTop: allowTopBool,
        mustBeOnFloor: Boolean(values.mustBeOnFloor),
        stackOnSelf: values.stackOnSelf !== false,
        ...(forbiddenAboveCategories !== undefined ? { forbiddenAboveCategories } : {})
      },
      compressionPolicy: {
        source,
        maxTopLoad: maxBearNum,
        maxPressureKgM2: maxPresNum
      },
      stabilityPolicy: {
        source, antiTipRequired: values.antiTipRequired !== false,
        minSupportRatio: Number(values.minSupportRatio) || 0.70,
        maxUnsupportedSpan: Number(values.maxUnsupportedSpanM) || 0.10,
        groupStabilityRequired: true, wallStabilityRequired: true
      },
      topFillPolicy: {
        source, state: topState, enabled: topState === 'ALLOW',
        allowedOrientations: ['UPRIGHT'],
        conditionalOrientations: allowFlat ? ['FLAT'] : [],
        maxLayers: Number(values.topFillMaxLayers) || 0,
        minBaseHeight: Number(values.topFillMinBaseHeight) || 0,
        minSupportRatio: Number(values.minSupportRatio) || 0.70
      },
      zonePolicy: {
        source,
        preferred: values.preferredZones || [], required: values.requiredZones || [], forbidden: values.forbiddenZones || []
      },
      handlingPolicy: {
        source, keepUpright: values.keepUpright !== false,
        fragile: isFragileBool,
        specialInstructions: values.specialInstructions || [],
        maxManualLiftZM,
        segregationTag,
        incompatibleTags,
        minSeparationM
      }
    };
  }

  // 前后端同构的 SKU 规则冲突实时检查（零网络延迟，语义与后端规则预检严格对齐）
  function inspectSkuRuleConflicts(itemValues, containerOrLz) {
    const v = itemValues || {};
    let contLx = 12.032, contLy = 2.352, lz = 2.698;
    if (containerOrLz && typeof containerOrLz === 'object') {
      const rx = Number(containerOrLz.intL ?? containerOrLz.Lx ?? containerOrLz.L ?? containerOrLz.length ?? containerOrLz.x);
      const ry = Number(containerOrLz.intW ?? containerOrLz.Ly ?? containerOrLz.W ?? containerOrLz.width ?? containerOrLz.y);
      const rz = Number(containerOrLz.intH ?? containerOrLz.Lz ?? containerOrLz.H ?? containerOrLz.height ?? containerOrLz.z);
      if (Number.isFinite(rx) && rx > 0) contLx = rx;
      if (Number.isFinite(ry) && ry > 0) contLy = ry;
      if (Number.isFinite(rz) && rz > 0) lz = rz;
    } else if (Number.isFinite(Number(containerOrLz)) && Number(containerOrLz) > 0) {
      lz = Number(containerOrLz);
    }
    const skuId = String(v.sku || v.sku_id || '').trim();
    const conflicts = [];

    const orientationMode = String(v.allowedOrientation || (v.allowFlat ? 'allow_flat' : 'upright')).toLowerCase();
    const allowUpright = v.allowUpright !== undefined ? Boolean(v.allowUpright) : (orientationMode !== 'flat_only');
    const allowFlat = v.allowFlat !== undefined
      ? Boolean(v.allowFlat)
      : (orientationMode === 'allow_flat' || orientationMode === 'any' || orientationMode === 'flat_only');
    const allowSide = v.allowSide !== undefined
      ? Boolean(v.allowSide)
      : (orientationMode === 'allow_side' || orientationMode === 'any');
    const keepUpright = v.keepUpright === true || v.keep_upright === true;

    // 0. ERR_DIM_OVERSIZE (ERROR): 货箱几何外廓超出集装箱可用尺寸
    const boxL = Number(v.w ?? v.l ?? v.length ?? 0);
    const boxW = Number(v.d ?? v.width ?? 0);
    const boxH = Number(v.h ?? v.height ?? 0);
    if (boxL > 0 && boxW > 0 && boxH > 0) {
      const sb = [boxL, boxW, boxH].sort((a, b) => a - b);
      const sc = [contLx, contLy, lz].sort((a, b) => a - b);
      const uprightLocked = keepUpright || orientationMode === 'upright' || (allowUpright && !allowFlat && !allowSide);
      if (sb[0] > sc[0] + 1e-6 || sb[1] > sc[1] + 1e-6 || sb[2] > sc[2] + 1e-6) {
        conflicts.push({
          code: 'ERR_DIM_OVERSIZE',
          severity: 'ERROR',
          sku_id: skuId,
          message: `货箱尺寸（${boxL.toFixed(2)}×${boxW.toFixed(2)}×${boxH.toFixed(2)}m）在任何朝向下均超出柜内可用尺寸（${contLx.toFixed(2)}×${contLy.toFixed(2)}×${lz.toFixed(2)}m）`,
          suggestion: '请核对单箱尺寸单位（m）或切换更大柜型'
        });
      } else if (uprightLocked && (
        boxH > lz + 1e-6 ||
        Math.min(boxL, boxW) > Math.min(contLx, contLy) + 1e-6 ||
        Math.max(boxL, boxW) > Math.max(contLx, contLy) + 1e-6
      )) {
        conflicts.push({
          code: 'ERR_DIM_OVERSIZE',
          severity: 'ERROR',
          sku_id: skuId,
          message: `锁定立放且外廓（${boxL.toFixed(2)}×${boxW.toFixed(2)}×${boxH.toFixed(2)}m）超出柜内尺寸（${contLx.toFixed(2)}×${contLy.toFixed(2)}×${lz.toFixed(2)}m）`,
          suggestion: '请取消严格立放（允许平放/侧放）或更换更高/更宽的柜型'
        });
      }
    }

    // 1. ERR_ORI_CONFLICT (ERROR): flat_only 与 keepUpright 矛盾
    if ((orientationMode === 'flat_only' || (!allowUpright && allowFlat)) && keepUpright) {
      conflicts.push({
        code: 'ERR_ORI_CONFLICT',
        severity: 'ERROR',
        sku_id: skuId,
        message: '朝向设为“仅限平放”，但同时启用了“保持直立 (keepUpright)”，规则互相冲突',
        suggestion: '请关闭“保持直立”或将摆放朝向改为“允许平放 / 标准立放”'
      });
    }

    // 2. WARN_DEAD_FLAT_PARAM (WARN): upright 下填写了 flatOnlyOnTop 或 maxFlatLayers
    const flatOnlyOnTop = v.flatOnlyOnTop === true || v.flat_only_on_top === true || v.flatScope === 'top_only';
    const rawMaxFlat = v.maxFlatLayers ?? v.max_flat_layers;
    const hasMaxFlatLayers = rawMaxFlat !== null && rawMaxFlat !== undefined && rawMaxFlat !== '' && Number(rawMaxFlat) > 0;
    const isUprightOnly = orientationMode === 'upright' || (keepUpright && !allowFlat);
    if (isUprightOnly && (flatOnlyOnTop || hasMaxFlatLayers)) {
      conflicts.push({
        code: 'WARN_DEAD_FLAT_PARAM',
        severity: 'WARN',
        sku_id: skuId,
        message: '当前为纯立放模式（upright），填写的“仅顶层平放”或“平放层数”参数不会生效',
        suggestion: '如需平放请将朝向切换为“允许平放 / 任意朝向 / 仅限平放”，否则请清空平放参数'
      });
    }

    // 3. WARN_COLUMN_LOCK (WARN): mustBeOnFloor + FORBIDDEN 且箱高 < 0.75 * containerLz
    const mustBeOnFloor = v.mustBeOnFloor === true || v.must_be_on_floor === true;
    const topPermRaw = String(v.topStackPermission || v.top_stack_permission || '').toUpperCase();
    const isForbiddenTop = topPermRaw === 'FORBIDDEN' ||
      (!topPermRaw && (v.allowStackingOnTop === false || v.allow_stacking_on_top === false) && v.stackOnSelf === false);
    if (mustBeOnFloor && isForbiddenTop && boxH > 0 && boxH < 0.75 * lz) {
      conflicts.push({
        code: 'WARN_COLUMN_LOCK',
        severity: 'WARN',
        sku_id: skuId,
        message: `必须落地置底且顶部绝对封顶，箱高 ${boxH.toFixed(2)}m 小于柜高 75%（${(0.75 * lz).toFixed(2)}m），将锁死整根垂直立柱并造成上方空腔`,
        suggestion: '建议放宽顶部堆叠许可（如“仅限同款自叠”）或取消“必须落地置底”'
      });
    }

    // 4. WARN_FORBIDDEN_LAYERS (WARN): FORBIDDEN 但 maxStackLayers > 1
    const maxStackLayers = Number(v.maxStackLayers ?? v.max_stack_layers ?? 0);
    if (isForbiddenTop && Number.isFinite(maxStackLayers) && maxStackLayers > 1) {
      conflicts.push({
        code: 'WARN_FORBIDDEN_LAYERS',
        severity: 'WARN',
        sku_id: skuId,
        message: `顶部许可为“绝对封顶 (FORBIDDEN)”，但最大堆叠层数设为 ${maxStackLayers} 层，实际最多仅能放置 1 层`,
        suggestion: '请将最大堆叠层数改为 1，或将上方承载堆叠许可改为“仅限同款自叠 / 允许任意货物”'
      });
    }

    // 5. WARN_BEARING_LT_WEIGHT (WARN): 非 FORBIDDEN 且 maxBearingKg < 单件自重
    const maxBearing = Number(v.maxBearingKg ?? v.max_bearing_kg ?? 0);
    const maxPressure = Number(v.maxPressureKgM2 ?? v.max_pressure_kg_m2 ?? 0);
    const unitWeight = Number(v.weight ?? v.weight_kg ?? v.unit_weight ?? 0);
    if (!isForbiddenTop && Number.isFinite(maxBearing) && maxBearing > 0 && Number.isFinite(unitWeight) && unitWeight > 0 && maxBearing < unitWeight) {
      conflicts.push({
        code: 'WARN_BEARING_LT_WEIGHT',
        severity: 'WARN',
        sku_id: skuId,
        message: `顶面承重上限（${maxBearing.toFixed(1)}kg）低于单件自重（${unitWeight.toFixed(1)}kg），同款亦无法在上方堆叠`,
        suggestion: '请核对单件重量与最大承重单位，或将顶面叠放策略明确设为 FORBIDDEN'
      });
    }

    // 6. WARN_FRAGILE_UNPROTECTED (WARN): fragile=true 且 ALLOW_ALL 未设承重/压强上限
    const isFragile = v.fragile === true || /易碎|玻璃/.test(String(v.name || ''));
    const isAllowAllTop = topPermRaw === 'ALLOW_ALL' ||
      (!topPermRaw && v.allowStackingOnTop !== false && v.allow_stacking_on_top !== false);
    const hasLoadLimit = (Number.isFinite(maxBearing) && maxBearing > 0) || (Number.isFinite(maxPressure) && maxPressure > 0);
    if (isFragile && isAllowAllTop && !hasLoadLimit) {
      conflicts.push({
        code: 'WARN_FRAGILE_UNPROTECTED',
        severity: 'WARN',
        sku_id: skuId,
        message: '已标记为易碎货物且允许上方任意堆叠，但未设置单箱承重或表面压强上限，存在压损风险',
        suggestion: '建议改为“绝对封顶 (FORBIDDEN)”或在高级参数中设置承重/压强上限'
      });
    }

    // 7. WARN_ZONE_STOP_CONFLICT (WARN): unloadStop 与 DOOR/REAR 双向冲突
    const unloadStop = Number(v.unloadStop ?? v.unload_stop ?? 0);
    const reqText = String(v.requirement || '');
    const reqZones = [...(v.requiredZones || []), ...(v.preferredZones || [])].map(z => String(z).toUpperCase());
    const isRearZone = /最里面|柜尾|rear/i.test(reqText) || reqZones.includes('REAR');
    const isDoorZone = /封柜?门|放柜?门|贴门|靠门|门口|door/i.test(reqText) || reqZones.includes('DOOR') || v.allowDoorZone === true;
    if (unloadStop === 1 && isRearZone) {
      conflicts.push({
        code: 'WARN_ZONE_STOP_CONFLICT',
        severity: 'WARN',
        sku_id: skuId,
        message: '卸货站序为第 1 站（应靠柜门先卸），但纵向区间要求“放最里面 (REAR)”，装卸顺序矛盾',
        suggestion: '请将纵向区间改为“封柜门 / 随意放置”，或调整卸货站序'
      });
    } else if (unloadStop >= 2 && isDoorZone) {
      conflicts.push({
        code: 'WARN_ZONE_STOP_CONFLICT',
        severity: 'WARN',
        sku_id: skuId,
        message: `卸货站序为第 ${unloadStop} 站（后卸），却同时指定“封柜门 (DOOR)”，会堵住第 1 站先卸货物出口`,
        suggestion: '请将后卸站货物的纵向区间改为“放最里面 / 随意放置”，或调整卸货站序'
      });
    }

    // 8. WARN_FLOOR_AND_TOP_ONLY (WARN): 必须落地置底 与 仅顶层平放 互斥
    if (mustBeOnFloor && flatOnlyOnTop) {
      conflicts.push({
        code: 'WARN_FLOOR_AND_TOP_ONLY',
        severity: 'WARN',
        sku_id: skuId,
        message: '同时开启了“必须落地置底”与“仅顶层平放”，底层无法满足顶层覆盖前提',
        suggestion: '请将平放范围改为“任意位置平放”，或取消“必须落地置底”'
      });
    }

    // 9. WARN_HEIGHT_REQUIRES_FLAT (WARN): 非锁定立放但高度超柜高，仅靠旋转平放/侧卧才能装入
    if (boxL > 0 && boxW > 0 && boxH > 0) {
      const uprightLocked = keepUpright || orientationMode === 'upright' || (allowUpright && !allowFlat && !allowSide);
      const anyFits = Math.min(boxL, boxW, boxH) <= Math.min(contLx, contLy, lz) + 1e-6 &&
        Math.max(boxL, boxW, boxH) <= Math.max(contLx, contLy, lz) + 1e-6;
      if (!uprightLocked && anyFits && boxH > lz + 1e-6) {
        conflicts.push({
          code: 'WARN_HEIGHT_REQUIRES_FLAT',
          severity: 'WARN',
          sku_id: skuId,
          message: `单箱高度 ${boxH.toFixed(2)}m 高于柜内限高 ${lz.toFixed(2)}m，仅能通过平放/侧卧横躺装入`,
          suggestion: '若货物禁止倒置或侧放，请核对高度单位或更换更高柜型'
        });
      }
    }

    return conflicts;
  }

  function hydrateSkuRules(item) {
    if (!item || typeof item !== 'object') return item;
    const pr = (item.placement_rules && typeof item.placement_rules === 'object')
      ? Object.assign({}, item.placement_rules) : {};
    const reqText = String(item.requirement || '');
    const nameText = String(item.name || '');
    const posInt = (v) => {
      if (v === null || v === undefined || v === '') return null;
      const n = parseInt(v, 10);
      return Number.isFinite(n) && n >= 1 ? n : null;
    };
    const posNum = (v) => {
      if (v === null || v === undefined || v === '') return null;
      const n = Number(v);
      return Number.isFinite(n) && n > 0 ? n : null;
    };

    if (item.cargoProfile && typeof item.cargoProfile === 'object') {
      const prof = item.cargoProfile;
      const geom = prof.geometryPolicy || {};
      const ori = prof.orientationPolicy || {};
      const plc = prof.placementPolicy || {};
      const stk = prof.stackPolicy || {};
      const cmp = prof.compressionPolicy || {};
      const hand = prof.handlingPolicy || {};
      if (!item.allowedOrientation || item.allowedOrientation === 'default') {
        if (ori.allowFlat && ori.allowSide) item.allowedOrientation = 'any';
        else if (ori.allowFlat && ori.allowUpright === false) item.allowedOrientation = 'flat_only';
        else if (ori.allowFlat) item.allowedOrientation = 'allow_flat';
        else if (ori.allowSide) item.allowedOrientation = 'allow_side';
        else if (ori.allowUpright !== undefined) item.allowedOrientation = 'upright';
      }
      if (item.allowFlat === undefined && ori.allowFlat !== undefined) item.allowFlat = Boolean(ori.allowFlat);
      if (item.allowSide === undefined && ori.allowSide !== undefined) item.allowSide = Boolean(ori.allowSide);
      if (item.allowUpright === undefined && ori.allowUpright !== undefined) item.allowUpright = Boolean(ori.allowUpright);
      if (item.keepUpright === undefined && hand.keepUpright !== undefined) item.keepUpright = Boolean(hand.keepUpright);
      if (item.maxStackLayers == null && stk.maxStackLayers != null) item.maxStackLayers = posInt(stk.maxStackLayers);
      if (item.mustBeOnFloor === undefined && stk.mustBeOnFloor !== undefined) item.mustBeOnFloor = Boolean(stk.mustBeOnFloor);
      if (item.allowStackingOnTop === undefined && stk.allowStackingOnTop !== undefined) item.allowStackingOnTop = Boolean(stk.allowStackingOnTop);
      if (item.stackOnSelf === undefined && stk.stackOnSelf !== undefined) item.stackOnSelf = Boolean(stk.stackOnSelf);
      if (!item.topStackPermission && stk.topStackPermission) item.topStackPermission = stk.topStackPermission;
      if (item.maxBearingKg == null && cmp.maxTopLoad != null) item.maxBearingKg = posNum(cmp.maxTopLoad);
      if (item.maxPressureKgM2 == null && cmp.maxPressureKgM2 != null) item.maxPressureKgM2 = posNum(cmp.maxPressureKgM2);
      if (item.isElastic === undefined && plc.reductionAllowed !== undefined) item.isElastic = Boolean(plc.reductionAllowed);
      if (item.fragile === undefined && hand.fragile !== undefined) item.fragile = Boolean(hand.fragile);
      if (item.bulgeXyM == null && geom.bulgeXyM != null) item.bulgeXyM = Number(geom.bulgeXyM);
      if (item.maxManualLiftZM == null && hand.maxManualLiftZM != null) item.maxManualLiftZM = Number(hand.maxManualLiftZM);
      if (!item.segregationTag && hand.segregationTag) item.segregationTag = String(hand.segregationTag);
      if (item.incompatibleTags === undefined && Array.isArray(hand.incompatibleTags)) item.incompatibleTags = hand.incompatibleTags;
      if (item.minSeparationM == null && hand.minSeparationM != null) item.minSeparationM = Number(hand.minSeparationM);
      if (!item.kitGroupId && plc.kitGroupId) item.kitGroupId = String(plc.kitGroupId);
      if (item.kitUnitQty == null && plc.kitUnitQty != null) item.kitUnitQty = posInt(plc.kitUnitQty) ?? 1;
      return item;
    }

    const isDoor = Boolean(
      pr.is_door_stopper || pr.zone_preference === 'DOOR' || item.allowDoorZone === true ||
      /最后放|最后装|最后上|封柜?门|放柜?门|贴门|靠门|门口|门端|门区|door|last/i.test(reqText)
    );
    const isRear = !isDoor && Boolean(
      pr.zone_preference === 'REAR' ||
      /最里面|最内|最深处|放?柜尾|靠里|最先放|最先装|rear|deepest/i.test(reqText)
    );
    const isMiddle = !isDoor && !isRear && Boolean(
      pr.zone_preference === 'MIDDLE' ||
      /放中间|放中部|中间段?|中部|mid(?:dle)?|center/i.test(reqText)
    );
    const isAny = !isDoor && !isRear && !isMiddle && Boolean(
      pr.zone_preference === 'ANY_EXPLICIT' || pr.zone_preference === 'ANY' ||
      /随意|任意位置|不限位置|不限制位置|无要求|自由摆放|anywhere|any\s*zone|free\s*placement/i.test(reqText)
    );
    const isElastic = Boolean(
      item.isElastic === true || pr.is_elastic === true ||
      /可以少放|可以减少|可减少|减少点|少放|调节|按需|弹性|flexible|elastic/i.test(reqText)
    );
    item.isElastic = isElastic;
    if (isDoor) item.allowDoorZone = true;

    const baseZoneReq = isDoor ? '封柜门' : (isRear ? '放柜子最里面' : (isMiddle ? '放中间' : '随意放置'));
    item.requirement = isElastic ? `${baseZoneReq}; 可以减少点` : baseZoneReq;

    const mustFloor = Boolean(
      item.mustBeOnFloor === true || pr.must_be_on_floor === true ||
      /仅放底层|只放底层|放底层|放最底层|底层落地|贴地|放最下|必须落地|必须贴地|必须置底|底置|floor[\s_-]*only|must\s*be\s*on\s*floor|bottom[\s_-]*only|ground[\s_-]*only/i.test(reqText)
    );
    item.mustBeOnFloor = mustFloor;

    const layerMatch = reqText.match(/(?:最多|限|不超过|max)\s*(?:堆|叠|码|放)?\s*(\d+)\s*(?:层|layers?)/i);
    const maxLayers = posInt(item.maxStackLayers) ?? posInt(pr.max_stack_layers) ?? (layerMatch ? posInt(layerMatch[1]) : null);
    if (maxLayers !== null) item.maxStackLayers = maxLayers;

    const maxBearing = posNum(item.maxBearingKg) ?? posNum(pr.max_bearing_kg);
    if (maxBearing !== null) item.maxBearingKg = maxBearing;
    const maxPressure = posNum(item.maxPressureKgM2) ?? posNum(pr.max_pressure_kg_m2);
    if (maxPressure !== null) item.maxPressureKgM2 = maxPressure;

    const rawBulge = item.bulgeXyM ?? pr.bulge_xy_m;
    if (rawBulge !== null && rawBulge !== undefined && rawBulge !== '' && Number(rawBulge) >= 0) {
      item.bulgeXyM = Number(rawBulge);
    }
    const maxLift = posNum(item.maxManualLiftZM) ?? posNum(pr.max_manual_lift_z_m);
    if (maxLift !== null) item.maxManualLiftZM = maxLift;
    const segTag = item.segregationTag ?? pr.segregation_tag;
    if (segTag) item.segregationTag = String(segTag).trim().toUpperCase();
    const incompat = item.incompatibleTags ?? pr.incompatible_tags;
    if (incompat !== undefined && incompat !== null) item.incompatibleTags = incompat;
    const rawMinSep = item.minSeparationM ?? pr.min_separation_m;
    if (rawMinSep !== null && rawMinSep !== undefined && rawMinSep !== '' && Number(rawMinSep) >= 0) {
      item.minSeparationM = Number(rawMinSep);
    }
    const kitGid = item.kitGroupId ?? pr.kit_group_id;
    if (kitGid) item.kitGroupId = String(kitGid).trim();
    const kitQty = posInt(item.kitUnitQty) ?? posInt(pr.kit_unit_qty);
    if (kitQty !== null) item.kitUnitQty = kitQty;

    const stopMatch = reqText.match(/(?:第\s*(\d+)\s*站|stop\s*[:=]?\s*(\d+))/i);
    const unloadStop = posInt(item.unloadStop) ?? posInt(pr.unload_stop) ?? (stopMatch ? posInt(stopMatch[1] || stopMatch[2]) : null);
    if (unloadStop !== null) item.unloadStop = unloadStop;

    const noTopText = /不可压|不能压|禁止堆压|禁止压顶|不可压顶|不准压顶|不可上压|上方不可压货|勿压|不可叠放|禁止叠放|不压|放最上|顶层|易碎|fragile|no\s*stack/i.test(reqText);
    const allowTopExplicit = (item.allowStackingOnTop === false || pr.allow_stacking_on_top === false || noTopText)
      ? false : (item.allowStackingOnTop === true ? true : (pr.allow_stacking_on_top !== false));
    if (item.topStackPermission === 'FORBIDDEN' || item.topStackPermission === 'SELF_ONLY' || item.topStackPermission === 'ALLOW_ALL') {
      item.allowStackingOnTop = (item.topStackPermission === 'ALLOW_ALL');
      item.stackOnSelf = (item.topStackPermission !== 'FORBIDDEN');
    } else if (!allowTopExplicit) {
      item.allowStackingOnTop = false;
      item.stackOnSelf = Boolean(maxLayers && maxLayers > 1);
      item.topStackPermission = item.stackOnSelf ? 'SELF_ONLY' : 'FORBIDDEN';
    } else {
      item.allowStackingOnTop = true;
      item.stackOnSelf = true;
      item.topStackPermission = 'ALLOW_ALL';
    }
    item.fragile = Boolean(item.fragile || pr.fragile || !item.allowStackingOnTop || /易碎|玻璃|液晶屏|fragile|glass/i.test(nameText + ' ' + reqText));

    let explicitOri = (item.allowedOrientation && item.allowedOrientation !== 'default')
      ? String(item.allowedOrientation).toLowerCase()
      : (pr.allowed_orientation ? String(pr.allowed_orientation).toLowerCase() : null);
    if (!explicitOri) {
      if (/必须平放|仅平放|只平放|flat[\s_-]*only|must\s*lay\s*flat/i.test(reqText)) explicitOri = 'flat_only';
      else if (/允许旋转|任意朝向|任意方向|6面可放|any\s*orientation|allow[\s_-]*rotation/i.test(reqText)) explicitOri = 'any';
      else if (/(?<![不勿禁严])(?:允许平放|可(?:以)?平放)|(?<!not\s)(?<!no\s)allow[\s_-]*flat|(?<!not\s)can\s*lay\s*flat/i.test(reqText)) explicitOri = 'allow_flat';
      else if (/仅竖放|只竖放|不可平放|不能平放|严禁平放|禁止平放|不准平放|不得平放|不可倒置|禁止倒置|只能立放|必须竖放|正立|竖放|向上|箭头朝上|不可侧放|禁止侧放|upright|this\s*side\s*up/i.test(reqText)
        || pr.upright_only === true || item.keepUpright === true) explicitOri = 'upright';
      else if (item.allowFlat === true) explicitOri = 'allow_flat';
      else if (item.allowFlat === false) explicitOri = 'upright';
      else {
        // 与后端 InputNormalizer.parse_orientation_policy 保持完全一致的默认朝向推断，
        // 避免界面展示"立放"而后端静默按"允许平放"翻倒托盘/设备，必须进弹窗重保存才生效。
        const boxW = Number(item.w || item.length || item.l || 0);
        const boxD = Number(item.d || item.width || 0);
        const boxH = Number(item.h || item.height || 0);
        const boxWt = Number(item.weight || 0);
        const isPrecisionOrUnitized = /显示器|一体机|液晶|屏幕|便携屏|电视|面板|精密|易碎|玻璃|托盘|栈板|木箱|设备|机柜|发动机|冷链|生鲜|医药|器械|机械|备件|monitor|display|screen|tv|panel|glass|fragile|pallet|skid|crate|equipment|cabinet|machinery|(?:[0-9.]+\s*寸.{0,12}屏)/i.test(nameText + ' ' + reqText);
        const isAlreadyFlat = (boxW > 0 && boxD > 0 && boxH > 0 && boxH <= Math.min(boxW, boxD) + 1e-4);
        const isTallSlender = (boxW > 0 && boxD > 0 && boxH > 0 && boxH > Math.max(boxW, boxD) * 1.15 && boxH >= 0.75);
        explicitOri = (isPrecisionOrUnitized || mustFloor || item.fragile || boxWt >= 40 || isAlreadyFlat || isTallSlender)
          ? 'upright'
          : 'allow_flat';
      }
    }
    if (explicitOri) {
      item.allowedOrientation = explicitOri;
      item.allowFlat = (explicitOri === 'allow_flat' || explicitOri === 'any' || explicitOri === 'flat_only');
      item.allowSide = (explicitOri === 'allow_side' || explicitOri === 'any');
      item.allowUpright = (explicitOri !== 'flat_only');
      item.keepUpright = (explicitOri === 'upright');
    }
    if (item.flatOnlyOnTop === undefined && (pr.flat_only_on_top === true || /仅顶层平放|仅限顶层|top_only/i.test(reqText))) {
      item.flatOnlyOnTop = true;
    }

    pr.zone_preference = isDoor ? 'DOOR' : (isRear ? 'REAR' : (isMiddle ? 'MIDDLE' : (pr.zone_preference === 'ANY_EXPLICIT' || /随意|任意位置|不限位置|不限制位置|无要求|自由摆放|anywhere/i.test(reqText) ? 'ANY_EXPLICIT' : 'ANY')));
    pr.is_door_stopper = isDoor;
    pr.allow_stacking_on_top = item.allowStackingOnTop;
    pr.stack_on_self = item.stackOnSelf;
    pr.top_stack_permission = item.topStackPermission;
    pr.upright_only = (explicitOri === 'upright');
    pr.must_be_on_floor = mustFloor;
    pr.is_elastic = isElastic;
    pr.fragile = item.fragile;
    if (explicitOri) pr.allowed_orientation = explicitOri;
    if (item.flatOnlyOnTop !== undefined) pr.flat_only_on_top = Boolean(item.flatOnlyOnTop);
    if (item.maxFlatLayers != null) pr.max_flat_layers = item.maxFlatLayers;
    if (maxLayers !== null) pr.max_stack_layers = maxLayers;
    if (maxBearing !== null) pr.max_bearing_kg = maxBearing;
    if (maxPressure !== null) pr.max_pressure_kg_m2 = maxPressure;
    if (unloadStop !== null) pr.unload_stop = unloadStop;
    item.placement_rules = pr;

    if (!Array.isArray(item.rule_tags) || item.rule_tags.length === 0) {
      const tags = [];
      if (isDoor) tags.push('贴门/最后放');
      else if (isRear) tags.push('最里面/先装');
      else if (isAny) tags.push('不限位置');
      if (mustFloor) tags.push('底层落地');
      if (!item.allowStackingOnTop) tags.push('不可叠压');
      if (explicitOri === 'upright') tags.push('正立向上');
      else if (explicitOri === 'allow_flat') tags.push('允许平放');
      else if (explicitOri === 'flat_only') tags.push('仅限平放');
      else if (explicitOri === 'any') tags.push('任意朝向');
      if (maxLayers !== null) tags.push(`限堆${maxLayers}层`);
      if (isElastic) tags.push('弹性可少装');
      if (unloadStop !== null) tags.push(`第${unloadStop}站`);
      item.rule_tags = tags;
    }
    return item;
  }

  return { CalculationStatus, deleteSelected, validateManifest, validateDoorWallAdmission,
    doorPolicyStatus, buildCargoProfile, inspectSkuRuleConflicts, hydrateSkuRules };
});
