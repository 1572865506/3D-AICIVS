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
    const flatOnlyOnTop = values.flatOnlyOnTop === true;
    const parsePositiveNumber = (val) => {
      if (val === null || val === undefined || val === '') return null;
      const num = Number(val);
      return Number.isFinite(num) && num > 0 ? num : null;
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
    return {
      geometryPolicy: { source, clearanceM: Number(values.clearanceM) || 0 },
      orientationPolicy: {
        source, allowUpright, allowFlat, allowSide, maxFlatLayers,
        rules: orientationRules
      },
      placementPolicy: {
        source, loadPriority: Number(values.loadPriority) || 0,
        reductionAllowed: Boolean(values.reductionAllowed),
        minimumQuantity: Number(values.minimumQuantity) || 0,
        packingRoles: values.packingRoles || ['MAIN_WALL']
      },
      stackPolicy: {
        source,
        maxStackLayers: Number(values.maxStackLayers) || null,
        topStackPermission: values.topStackPermission || (values.allowStackingOnTop === false ? (Number(values.maxStackLayers) > 1 ? 'SELF_ONLY' : 'FORBIDDEN') : 'ALLOW_ALL'),
        allowStackingOnTop: values.allowStackingOnTop !== false,
        mustBeOnFloor: Boolean(values.mustBeOnFloor),
        stackOnSelf: values.stackOnSelf !== false
      },
      compressionPolicy: {
        source,
        maxTopLoad: Number(values.maxBearingKg) || null,
        maxPressureKgM2: Number(values.maxPressureKgM2) || null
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
        fragile: Boolean(values.fragile), specialInstructions: values.specialInstructions || []
      }
    };
  }

  // 前后端同构的 SKU 规则冲突实时检查（零网络延迟，语义与后端 6 类冲突严格对齐）
  function inspectSkuRuleConflicts(itemValues, containerLz) {
    const v = itemValues || {};
    const lz = (Number.isFinite(Number(containerLz)) && Number(containerLz) > 0)
      ? Number(containerLz)
      : 2.698;
    const skuId = String(v.sku || v.sku_id || '').trim();
    const conflicts = [];

    const orientationMode = String(v.allowedOrientation || (v.allowFlat ? 'allow_flat' : 'upright')).toLowerCase();
    const allowUpright = v.allowUpright !== undefined ? Boolean(v.allowUpright) : (orientationMode !== 'flat_only');
    const allowFlat = v.allowFlat !== undefined
      ? Boolean(v.allowFlat)
      : (orientationMode === 'allow_flat' || orientationMode === 'any' || orientationMode === 'flat_only');
    const keepUpright = v.keepUpright === true || v.keep_upright === true;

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
    const boxH = Number(v.h ?? v.height ?? 0);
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

    // 5. WARN_FRAGILE_UNPROTECTED (WARN): fragile=true 且 ALLOW_ALL 未设承重/压强上限
    const isFragile = v.fragile === true || /易碎|玻璃/.test(String(v.name || ''));
    const isAllowAllTop = topPermRaw === 'ALLOW_ALL' ||
      (!topPermRaw && v.allowStackingOnTop !== false && v.allow_stacking_on_top !== false);
    const maxBearing = Number(v.maxBearingKg ?? v.max_bearing_kg ?? 0);
    const maxPressure = Number(v.maxPressureKgM2 ?? v.max_pressure_kg_m2 ?? 0);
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

    // 6. WARN_ZONE_STOP_CONFLICT (WARN): unloadStop === 1 且要求 放最里面/REAR
    const unloadStop = Number(v.unloadStop ?? v.unload_stop ?? 0);
    const reqText = String(v.requirement || '');
    const reqZones = [...(v.requiredZones || []), ...(v.preferredZones || [])].map(z => String(z).toUpperCase());
    const isRearZone = /最里面|柜尾|rear/i.test(reqText) || reqZones.includes('REAR');
    if (unloadStop === 1 && isRearZone) {
      conflicts.push({
        code: 'WARN_ZONE_STOP_CONFLICT',
        severity: 'WARN',
        sku_id: skuId,
        message: '卸货站序为第 1 站（应靠柜门先卸），但纵向区间要求“放最里面 (REAR)”，装卸顺序矛盾',
        suggestion: '请将纵向区间改为“封柜门 / 随意放置”，或调整卸货站序'
      });
    }

    return conflicts;
  }

  return { CalculationStatus, deleteSelected, validateManifest, validateDoorWallAdmission,
    doorPolicyStatus, buildCargoProfile, inspectSkuRuleConflicts };
});
