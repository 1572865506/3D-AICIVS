const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const workflow = require('../src/manifestWorkflow.js');

test('FEUX-001A index exposes exactly one user-triggered solver call', () => {
  const html = fs.readFileSync(path.join(__dirname, '../../index.html'), 'utf8');
  const calls = html.match(/runSmartPackingAlgorithm\(true\)/g) || [];
  assert.equal(calls.length, 1);
  assert.match(html, /onclick="runSmartPackingAlgorithm\(true\)"/);
  assert.match(html, /let activeManifest = \[\]/);
});

test('MANIFEST-001 toolbar contains batch operations', () => {
  const html = fs.readFileSync(path.join(__dirname, '../../index.html'), 'utf8');
  ['全选', '反选', '删除选中', '清空货单'].forEach(label => assert.match(html, new RegExp(label)));
});

test('FEUX-001 calculation statuses include manual draft lifecycle', () => {
  assert.deepEqual(Object.keys(workflow.CalculationStatus), ['EMPTY', 'DRAFT', 'DIRTY', 'RUNNING', 'READY', 'FAILED']);
});

test('MANIFEST-003 batch delete removes exactly selected SKU IDs and allows empty manifest', () => {
  const manifest = [{ sku: 'A' }, { sku: 'B' }, { sku: 'C' }];
  assert.deepEqual(workflow.deleteSelected(manifest, new Set(['A', 'C'])), [{ sku: 'B' }]);
  assert.deepEqual(workflow.deleteSelected(manifest, new Set(['A', 'B', 'C'])), []);
});

test('IMPORT-005 manifest validation rejects duplicate IDs and invalid support fields', () => {
  const result = workflow.validateManifest([
    { sku: 'A', w: 1, d: 1, h: 1, weight: 1, quantity: 1 },
    { sku: 'A', w: 1, d: 1, h: 1, weight: 1, quantity: 1, minSupportRatio: 1.2 }
  ]);
  assert.equal(result.valid, false);
  assert.ok(result.errors.some(error => error.includes('重复')));
  assert.ok(result.errors.some(error => error.includes('minSupportRatio')));
});

test('PROFILE-002 self layer limit is independent from allowing other cargo above', () => {
  const profile = workflow.buildCargoProfile({}, {
    allowedOrientation: 'upright', maxStackLayers: 3, allowStackingOnTop: true,
    minSupportRatio: 0.8, maxUnsupportedSpanM: 0.08, topFillState: 'AUTO'
  });
  assert.equal(profile.stackPolicy.maxStackLayers, 3);
  assert.equal(profile.stackPolicy.allowStackingOnTop, true);
});

test('PROFILE-004 conditional flat is explicit and limited to TOP_FILL', () => {
  const profile = workflow.buildCargoProfile({}, {
    allowedOrientation: 'allow_flat', keepUpright: false, topFillState: 'ALLOW',
    topFillMaxLayers: 3, minSupportRatio: 0.8
  });
  const flat = profile.orientationPolicy.rules.find(rule => rule.orientation === 'FLAT');
  assert.deepEqual(flat.allowedRegions, ['TOP_FILL']);
  assert.equal(flat.maxTopFillLayers, 3);
  assert.equal(profile.topFillPolicy.state, 'ALLOW');
});

test('PROFILE-005 saved profile fields are explicitly USER_DEFINED', () => {
  const profile = workflow.buildCargoProfile({}, { allowedOrientation: 'upright' });
  Object.values(profile).forEach(policy => assert.equal(policy.source, 'USER_DEFINED'));
});

test('DOOR-PREFLIGHT explicit legacy door rule is accepted without SKU-name guessing', () => {
  const result = workflow.validateDoorWallAdmission([
    { sku: 'A', w: .5, d: .1, h: .4, weight: 8, quantity: 20, requirement: '封柜门; 可以减少点' }
  ], { intW: 2.35, intH: 2.69 });
  assert.equal(result.valid, true);
  assert.equal(result.wallFormableCandidates[0].sku, 'A');
});

test('DOOR-PREFLIGHT missing door policy is a non-blocking conditional constraint', () => {
  const result = workflow.validateDoorWallAdmission([
    { sku: 'A', w: .5, d: .4, h: .4, weight: 8, quantity: 20, requirement: '放中间' }
  ], { intW: 2.35, intH: 2.69 });
  assert.equal(result.valid, true);
  assert.equal(result.hasExplicitDoorCargo, false);
});

test('DOOR-PREFLIGHT explicit CargoProfile overrides contradictory requirement text', () => {
  const result = workflow.validateDoorWallAdmission([{
    sku: 'A', w: .5, d: .1, h: .4, weight: 8, quantity: 20, requirement: '封柜门',
    cargoProfile: { placementPolicy: { packingRoles: ['MAIN_WALL'] }, zonePolicy: { preferred: ['MIDDLE'] } }
  }], { intW: 2.35, intH: 2.69 });
  assert.equal(result.valid, false);
  assert.equal(result.code, 'DOOR_PROFILE_CONFLICT');
});

test('HYDRATE-RULES imported item rules apply immediately without saving SKU modal', () => {
  const doorElastic = workflow.hydrateSkuRules({
    sku: 'SKU-14', name: '19寸 显示器 BG', w: 0.488, d: 0.08, h: 0.336, weight: 2.15, quantity: 674,
    requirement: '封柜门; 可以减少点'
  });
  assert.equal(doorElastic.isElastic, true);
  assert.equal(doorElastic.allowDoorZone, true);
  assert.equal(doorElastic.placement_rules.is_door_stopper, true);
  assert.equal(doorElastic.placement_rules.is_elastic, true);
  assert.equal(doorElastic.cargoProfile, undefined);
  assert.equal(doorElastic.allowedOrientation, 'upright');
  assert.equal(doorElastic.keepUpright, true);

  const pallet = workflow.hydrateSkuRules({
    sku: 'EUR-PLT', name: '欧标托盘货物 (1.2×0.8m)', w: 1.2, d: 0.8, h: 1.3, weight: 420, quantity: 44,
    requirement: '随意放置'
  });
  assert.equal(pallet.allowedOrientation, 'upright');
  assert.equal(pallet.allowFlat, false);
  assert.equal(pallet.keepUpright, true);

  const flatMulti = workflow.hydrateSkuRules({
    sku: 'SKU-20', name: '标准纸箱', w: 0.5, d: 0.4, h: 0.3, weight: 10, quantity: 30,
    requirement: '允许平放, 最多堆3层, 放底层, 不可压, 第2站'
  });
  assert.equal(flatMulti.allowedOrientation, 'allow_flat');
  assert.equal(flatMulti.allowFlat, true);
  assert.equal(flatMulti.maxStackLayers, 3);
  assert.equal(flatMulti.mustBeOnFloor, true);
  assert.equal(flatMulti.allowStackingOnTop, false);
  assert.equal(flatMulti.topStackPermission, 'SELF_ONLY');
  assert.equal(flatMulti.unloadStop, 2);
});

test('COMMERCIAL-RULES unannotated default ANY, fragile protection, M2/M3 fields & extended conflict checks', () => {
  const unannotated = workflow.hydrateSkuRules({
    sku: 'UN-1', name: '普通纸箱', w: 0.5, d: 0.4, h: 0.3, weight: 8, quantity: 10
  });
  assert.equal(unannotated.requirement, '随意放置');
  assert.equal(unannotated.placement_rules.zone_preference, 'ANY');

  const explicitMid = workflow.hydrateSkuRules({
    sku: 'MID-1', name: '普通纸箱', w: 0.5, d: 0.4, h: 0.3, weight: 8, quantity: 10,
    requirement: '放中间'
  });
  assert.equal(explicitMid.requirement, '放中间');
  assert.equal(explicitMid.placement_rules.zone_preference, 'MIDDLE');

  const prof = workflow.buildCargoProfile({ sku: 'IND-1' }, {
    allowedOrientation: 'upright',
    fragile: true,
    allowStackingOnTop: true,
    bulgeXyM: 0.008,
    maxManualLiftZM: 1.2,
    kitGroupId: 'KIT-A',
    kitUnitQty: 2,
    segregationTag: 'chem',
    incompatibleTags: 'food, medic',
    minSeparationM: 0.15
  });
  assert.deepEqual(prof.stackPolicy.forbiddenAboveCategories, ['HEAVY']);
  assert.equal(prof.geometryPolicy.bulgeXyM, 0.008);
  assert.equal(prof.placementPolicy.kitGroupId, 'KIT-A');
  assert.equal(prof.placementPolicy.kitUnitQty, 2);
  assert.equal(prof.handlingPolicy.maxManualLiftZM, 1.2);
  assert.equal(prof.handlingPolicy.segregationTag, 'CHEM');
  assert.deepEqual(prof.handlingPolicy.incompatibleTags, ['FOOD', 'MEDIC']);
  assert.equal(prof.handlingPolicy.minSeparationM, 0.15);

  const conflicts = workflow.inspectSkuRuleConflicts({
    sku: 'BAD-1', w: 6.5, d: 2.5, h: 2.5, weight: 80,
    allowedOrientation: 'upright', maxBearingKg: 50, topStackPermission: 'SELF_ONLY',
    unloadStop: 2, requirement: '封柜门'
  }, { intL: 5.9, intW: 2.35, intH: 2.39 });
  const codes = conflicts.map(c => c.code);
  assert.ok(codes.includes('ERR_DIM_OVERSIZE'));
  assert.ok(codes.includes('WARN_BEARING_LT_WEIGHT'));
  assert.ok(codes.includes('WARN_ZONE_STOP_CONFLICT'));

  const colloquial = workflow.hydrateSkuRules({
    sku: 'COL-1', name: '19寸液晶屏', w: 0.5, d: 0.2, h: 0.4, weight: 8, quantity: 10,
    requirement: '不能平放; 放最下; 最多叠3层; 最后装'
  });
  assert.equal(colloquial.allowDoorZone, true);
  assert.equal(colloquial.mustBeOnFloor, true);
  assert.equal(colloquial.allowedOrientation, 'upright');
  assert.equal(colloquial.maxStackLayers, 3);
  assert.equal(colloquial.fragile, true);
  assert.equal(colloquial.placement_rules.fragile, true);
});
