(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.SemiTruckRig = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const WHEEL_RADIUS = 0.50, GHOST_OPACITY = 0.14, INTRO_OFFSET_X = -15.0;
  const DRIVE_DURATION = 1.8, FADE_DURATION = 0.9, TOTAL_DURATION = DRIVE_DURATION + FADE_DURATION;

  const COLORS = Object.freeze({
    cabWhite: 0xf4f7fa, royalBlue: 0x0f4699, chassisDark: 0x1b1f26, grilleDark: 0x14181f,
    glassDark: 0x0e1522, tireBlack: 0x111317, rimGrey: 0x7c8594, chrome: 0xd8e0e8,
    headlight: 0xeef7ff, tailRed: 0xd93829, amber: 0xf0a518, plateWhite: 0xf4f6f8
  });

  function resolveThree(THREE) {
    const lib = THREE || (root && root.THREE);
    if (!lib) throw new Error('SemiTruckRig requires THREE');
    return lib;
  }

  function createMaterialBank(T) {
    const defs = {
      cabWhite:    { color: COLORS.cabWhite,    metalness: 0.10, roughness: 0.30, envMapIntensity: 0.35 },
      royalBlue:   { color: COLORS.royalBlue,   metalness: 0.18, roughness: 0.34, envMapIntensity: 0.22 },
      chassisDark: { color: COLORS.chassisDark, metalness: 0.38, roughness: 0.62, envMapIntensity: 0.20 },
      grilleDark:  { color: COLORS.grilleDark,  metalness: 0.28, roughness: 0.52, envMapIntensity: 0.18 },
      glassDark:   { color: COLORS.glassDark,   metalness: 0.65, roughness: 0.12, envMapIntensity: 0.42 },
      tireBlack:   { color: COLORS.tireBlack,   metalness: 0.04, roughness: 0.90, envMapIntensity: 0.10 },
      rimGrey:     { color: COLORS.rimGrey,     metalness: 0.72, roughness: 0.32, envMapIntensity: 0.48 },
      chrome:      { color: COLORS.chrome,      metalness: 0.88, roughness: 0.22, envMapIntensity: 0.65 },
      headlight:   { color: COLORS.headlight,   metalness: 0.10, roughness: 0.15, emissive: 0xdbeeff, emissiveIntensity: 0.55 },
      tailRed:     { color: COLORS.tailRed,     metalness: 0.18, roughness: 0.25, emissive: 0x991b1b, emissiveIntensity: 0.35 },
      amber:       { color: COLORS.amber,       metalness: 0.18, roughness: 0.28, emissive: 0xb45309, emissiveIntensity: 0.30 },
      plateWhite:  { color: COLORS.plateWhite,  metalness: 0.08, roughness: 0.50, envMapIntensity: 0.30 }
    };
    const solid = {}, ghost = {};
    Object.keys(defs).forEach((k) => {
      solid[k] = new T.MeshStandardMaterial(defs[k]);
      ghost[k] = new T.MeshStandardMaterial(Object.assign({}, defs[k], { transparent: true, opacity: GHOST_OPACITY, depthWrite: false }));
    });
    return { solid, ghost };
  }

  function addPart(T, parent, geo, matKey, bank, pos, rot, castShadow, meshes) {
    const m = new T.Mesh(geo, bank.solid[matKey]);
    if (pos) m.position.set(pos[0], pos[1], pos[2]);
    if (rot) m.rotation.set(rot[0], rot[1], rot[2]);
    m.castShadow = Boolean(castShadow); m.receiveShadow = true; m.userData.truckMatKey = matKey;
    parent.add(m); meshes.push(m);
    return m;
  }

  function addAxle(T, parent, axleX, isDual, bank, geos, meshes, rotors) {
    const rotor = new T.Group();
    rotor.position.set(axleX, WHEEL_RADIUS, 0);
    parent.add(rotor); rotors.push(rotor);
    addPart(T, rotor, geos.axleBar, 'chassisDark', bank, [0, 0, 0], [Math.PI * 0.5, 0, 0], false, meshes);
    const zs = isDual ? [-1.06, -0.76, 0.76, 1.06] : [-1.02, 1.02];
    const tGeo = isDual ? geos.tireDual : geos.tireSingle, rGeo = isDual ? geos.rimDual : geos.rimSingle;
    zs.forEach((z) => {
      addPart(T, rotor, tGeo, 'tireBlack', bank, [0, 0, z], [Math.PI * 0.5, 0, 0], true, meshes);
      addPart(T, rotor, rGeo, 'rimGrey', bank, [0, 0, z + (z > 0 ? 0.02 : -0.02)], [Math.PI * 0.5, 0, 0], false, meshes);
    });
  }

  function buildChassis(T, group, L, W, bedY, bank, geos, meshes, rotors) {
    const halfL = L * 0.5;
    const beamH = 0.24;
    const mainBeamGeo = new T.BoxGeometry(L + 0.24, beamH, 0.14);
    [-0.54, 0.54].forEach((z) => addPart(T, group, mainBeamGeo, 'chassisDark', bank, [-0.06, bedY - beamH * 0.5, z], null, true, meshes));

    const crossGeo = new T.BoxGeometry(0.18, 0.12, W + 0.04);
    const lockGeo = new T.BoxGeometry(0.14, 0.05, 0.14);
    [-halfL + 0.10, -halfL * 0.35, halfL * 0.35, halfL - 0.10].forEach((cx) => addPart(T, group, crossGeo, 'chassisDark', bank, [cx, bedY - 0.06, 0], null, false, meshes));
    [-halfL + 0.10, halfL - 0.10].forEach((cx) => [-W * 0.48, W * 0.48].forEach((cz) => addPart(T, group, lockGeo, 'amber', bank, [cx, bedY - 0.02, cz], null, false, meshes)));

    // 半挂 3 轴 + 半包挡泥板
    const isShort = L < 8.0;
    const spacing = isShort ? 1.12 : 1.32;
    const rearOffset = isShort ? 0.96 : 1.48;
    const axleXs = [-halfL + rearOffset, -halfL + rearOffset + spacing, -halfL + rearOffset + spacing * 2];
    axleXs.forEach((ax) => addAxle(T, group, ax, true, bank, geos, meshes, rotors));
    const fenderGeo = new T.BoxGeometry(spacing * 2 + 1.24, 0.08, 0.56);
    [-0.92, 0.92].forEach((z) => addPart(T, group, fenderGeo, 'chassisDark', bank, [axleXs[1], WHEEL_RADIUS * 2 + 0.04, z], null, false, meshes));

    // 前支腿 + 两侧防钻护栏
    const legX = isShort ? (halfL - 1.35) : (halfL - 2.35);
    const legGeo = new T.BoxGeometry(0.12, 0.62, 0.12);
    const footGeo = new T.BoxGeometry(0.28, 0.05, 0.24);
    [-0.78, 0.78].forEach((z) => {
      addPart(T, group, legGeo, 'chassisDark', bank, [legX, 0.56, z], null, false, meshes);
      addPart(T, group, footGeo, 'chassisDark', bank, [legX, 0.26, z], null, false, meshes);
    });
    addPart(T, group, new T.BoxGeometry(0.08, 0.08, 1.56), 'chassisDark', bank, [legX, 0.52, 0], null, false, meshes);

    const guardStart = axleXs[2] + 0.78;
    const guardLen = Math.max(0.8, (legX - 0.26) - guardStart);
    const guardCenter = guardStart + guardLen * 0.5;
    const guardGeo = new T.BoxGeometry(guardLen, 0.08, 0.05);
    [-W * 0.49, W * 0.49].forEach((z) => {
      addPart(T, group, guardGeo, 'rimGrey', bank, [guardCenter, 0.56, z], null, false, meshes);
      addPart(T, group, guardGeo, 'rimGrey', bank, [guardCenter, 0.38, z], null, false, meshes);
    });

    // 后防撞梁 + 红黄白尾灯组 + 白色车牌
    const rearX = -halfL - 0.16;
    addPart(T, group, new T.BoxGeometry(0.14, 0.18, W - 0.08), 'chassisDark', bank, [rearX, 0.52, 0], null, false, meshes);
    addPart(T, group, new T.BoxGeometry(0.10, 0.12, W - 0.18), 'chassisDark', bank, [rearX - 0.04, 0.34, 0], null, false, meshes);
    [-0.92, 0.92].forEach((z) => {
      const s = z > 0 ? 1 : -1;
      addPart(T, group, new T.BoxGeometry(0.05, 0.11, 0.26), 'tailRed', bank, [rearX - 0.06, 0.53, z], null, false, meshes);
      addPart(T, group, new T.BoxGeometry(0.05, 0.11, 0.10), 'amber', bank, [rearX - 0.06, 0.53, z + s * 0.18], null, false, meshes);
      addPart(T, group, new T.BoxGeometry(0.05, 0.11, 0.08), 'plateWhite', bank, [rearX - 0.06, 0.53, z - s * 0.17], null, false, meshes);
    });
    addPart(T, group, new T.BoxGeometry(0.03, 0.14, 0.44), 'plateWhite', bank, [rearX - 0.07, 0.52, 0], null, false, meshes);
  }

  function buildTractor(T, group, L, W, bedY, bank, geos, meshes, rotors) {
    const halfL = L * 0.5, driveAxleX = halfL - 0.52, steerAxleX = halfL + 2.62;
    const cabFrontX = steerAxleX + 0.88, cabBackX = halfL + 0.46;
    const cabLen = cabFrontX - cabBackX, cabCenterX = (cabFrontX + cabBackX) * 0.5, cabW = Math.min(2.46, W);

    addAxle(T, group, driveAxleX, true, bank, geos, meshes, rotors);
    addAxle(T, group, steerAxleX, false, bank, geos, meshes, rotors);
    const fLen = (cabFrontX - 0.15) - (driveAxleX - 0.82);
    addPart(T, group, new T.BoxGeometry(fLen, 0.22, 0.88), 'chassisDark', bank, [(cabFrontX - 0.15 + driveAxleX - 0.82) * 0.5, 0.78, 0], null, true, meshes);
    addPart(T, group, new T.CylinderGeometry(0.42, 0.44, 0.12, 16), 'chassisDark', bank, [driveAxleX, bedY - 0.06, 0], null, false, meshes);
    addPart(T, group, new T.BoxGeometry(1.12, 0.06, 1.88), 'rimGrey', bank, [halfL + 0.04, 0.92, 0], null, false, meshes);
    [-0.92, 0.92].forEach((z) => addPart(T, group, new T.BoxGeometry(1.18, 0.08, 0.56), 'chassisDark', bank, [driveAxleX, WHEEL_RADIUS * 2 + 0.03, z], null, false, meshes));

    const skirtLen = Math.max(0.9, (steerAxleX - 0.64) - (driveAxleX + 0.62)), skirtX = driveAxleX + 0.62 + skirtLen * 0.5;
    [-cabW * 0.48, cabW * 0.48].forEach((z) => {
      addPart(T, group, new T.BoxGeometry(skirtLen, 0.54, 0.09), 'cabWhite', bank, [skirtX, 0.62, z], null, true, meshes);
      addPart(T, group, new T.BoxGeometry(skirtLen, 0.08, 0.10), 'royalBlue', bank, [skirtX, 0.90, z], null, false, meshes);
    });

    const cabPivot = new T.Group();
    cabPivot.position.set(steerAxleX, 1.02, 0); group.add(cabPivot);
    const lx = (wx) => wx - steerAxleX;

    addPart(T, cabPivot, new T.BoxGeometry(cabLen, 2.04, cabW), 'cabWhite', bank, [lx(cabCenterX), 1.06, 0], null, true, meshes);
    addPart(T, cabPivot, new T.BoxGeometry(cabLen * 0.90, 0.58, cabW * 0.96), 'cabWhite', bank, [lx(cabCenterX - 0.14), 2.18, 0], [0, 0, -0.14], true, meshes);
    addPart(T, cabPivot, new T.BoxGeometry(0.68, 0.05, 0.86), 'glassDark', bank, [lx(cabCenterX + 0.18), 2.42, 0], [0, 0, -0.14], false, meshes);
    addPart(T, cabPivot, new T.BoxGeometry(0.28, 0.46, cabW + 0.02), 'cabWhite', bank, [lx(cabFrontX + 0.06), -0.34, 0], null, true, meshes);
    addPart(T, cabPivot, new T.BoxGeometry(cabLen * 0.96, 0.24, cabW + 0.04), 'royalBlue', bank, [lx(cabCenterX + 0.04), 0.12, 0], null, false, meshes);
    [-cabW * 0.495, cabW * 0.495].forEach((z) => {
      addPart(T, cabPivot, new T.BoxGeometry(1.18, 0.30, 0.08), 'royalBlue', bank, [lx(steerAxleX + 0.02), -0.02, z], null, false, meshes);
      addPart(T, cabPivot, new T.BoxGeometry(0.54, 0.28, 0.08), 'royalBlue', bank, [lx(cabBackX + 0.34), 0.34, z], null, false, meshes);
    });

    // 深炭灰 5 层立体横幅前格栅 + 镀铬饰条
    addPart(T, cabPivot, new T.BoxGeometry(0.08, 1.18, cabW * 0.62), 'grilleDark', bank, [lx(cabFrontX + 0.02), 0.46, 0], null, false, meshes);
    for (let i = 0; i < 5; i++) {
      const gy = 0.02 + i * 0.22;
      const gw = cabW * (0.48 + i * 0.035);
      addPart(T, cabPivot, new T.BoxGeometry(0.11, 0.075, gw), 'chassisDark', bank, [lx(cabFrontX + 0.05), gy, 0], null, false, meshes);
      addPart(T, cabPivot, new T.BoxGeometry(0.12, 0.022, gw * 0.92), 'chrome', bank, [lx(cabFrontX + 0.06), gy + 0.04, 0], null, false, meshes);
    }

    // 熏黑前挡风、侧窗、外摆双后视镜与 LED 大灯组
    addPart(T, cabPivot, new T.BoxGeometry(0.08, 0.84, cabW * 0.88), 'glassDark', bank, [lx(cabFrontX + 0.01), 1.54, 0], [0, 0, -0.06], false, meshes);
    [-cabW * 0.502, cabW * 0.502].forEach((z) => {
      const s = z > 0 ? 1 : -1;
      addPart(T, cabPivot, new T.BoxGeometry(1.28, 0.72, 0.04), 'glassDark', bank, [lx(cabCenterX + 0.44), 1.50, z], null, false, meshes);
      addPart(T, cabPivot, new T.BoxGeometry(0.12, 0.46, 0.08), 'grilleDark', bank, [lx(cabFrontX - 0.14), 1.46, s * (cabW * 0.5 + 0.20)], null, false, meshes);
      addPart(T, cabPivot, new T.BoxGeometry(0.05, 0.04, 0.22), 'chassisDark', bank, [lx(cabFrontX - 0.14), 1.62, s * (cabW * 0.5 + 0.10)], null, false, meshes);
      addPart(T, cabPivot, new T.BoxGeometry(0.05, 0.04, 0.22), 'chassisDark', bank, [lx(cabFrontX - 0.14), 1.28, s * (cabW * 0.5 + 0.10)], null, false, meshes);
    });
    [-cabW * 0.36, cabW * 0.36].forEach((z) => {
      addPart(T, cabPivot, new T.BoxGeometry(0.08, 0.16, 0.36), 'headlight', bank, [lx(cabFrontX + 0.16), -0.22, z], null, false, meshes);
      addPart(T, cabPivot, new T.BoxGeometry(0.08, 0.08, 0.14), 'amber', bank, [lx(cabFrontX + 0.16), -0.38, z], null, false, meshes);
    });
    return cabPivot;
  }

    function createRig(options) {
      const opts = options || {}, T = resolveThree(opts.THREE), group = new T.Group();
      group.name = 'SemiTruckRigGroup';
      const bank = createMaterialBank(T);
    let meshes = [], wheelRotors = [], cabPivot = null, mode = 'ghost', rafId = null, lastIntroOpts = null;
    let hq = null, showHQShell = false, currentDims = { L: 12.19, W: 2.44, H: 2.89, bedY: 1.22 };

    function clearProcedural() {
      const disposed = new Set();
      meshes.forEach((m) => { if (m.geometry && !disposed.has(m.geometry)) { disposed.add(m.geometry); m.geometry.dispose(); } });
      meshes.forEach((m) => { if (m.parent) m.parent.remove(m); });
      wheelRotors.forEach((r) => { if (r.parent) r.parent.remove(r); });
      if (cabPivot && cabPivot.parent) cabPivot.parent.remove(cabPivot);
      meshes = []; wheelRotors = []; cabPivot = null;
    }

    function applyOpacity(val, shellFlag, shellOp) {
      if (hq) {
        hq.syncVisualState(val, shellFlag !== undefined ? shellFlag : showHQShell, shellOp);
        return;
      }
      const solid = val >= 0.995;
      Object.keys(bank.ghost).forEach((k) => { bank.ghost[k].opacity = val; });
      meshes.forEach((m) => {
        const target = solid ? bank.solid[m.userData.truckMatKey] : bank.ghost[m.userData.truckMatKey];
        if (m.material !== target) m.material = target;
        m.castShadow = solid;
      });
    }

    function setMode(nextMode) {
      mode = (nextMode === 'solid' || nextMode === 'hidden') ? nextMode : 'ghost';
      group.visible = (mode !== 'hidden');
      if (group.visible) applyOpacity(mode === 'solid' ? 1.0 : GHOST_OPACITY, mode === 'solid' && showHQShell);
      if (typeof root.wakeSceneRender === 'function') root.wakeSceneRender(6);
      return mode;
    }

    function setShowHQShell(flag) {
      showHQShell = Boolean(flag);
      if (hq && group.visible && rafId === null) hq.syncVisualState(mode === 'solid' ? 1.0 : GHOST_OPACITY, mode === 'solid' && showHQShell);
    }

    function mountHQModel(ctrl) {
      hq = ctrl; clearProcedural();
      const front = hq.frontMesh || hq.cabMesh, rear = hq.rearMesh || hq.chassisMesh;
      [front, rear, hq.spineGroup, hq.shellMesh].forEach((n) => { if (n) group.add(n); });
      hq.align(currentDims); setMode(mode);
    }

    function cycleTruckVisibility() {
      const order = ['ghost', 'solid', 'hidden'];
      return setMode(order[(order.indexOf(mode) + 1) % order.length]);
    }

    function rebuild(dims) {
      currentDims = {
        L: (dims && dims.L) || 12.19, W: (dims && dims.W) || 2.44,
        H: (dims && dims.H) || 2.89, bedY: (dims && dims.bedY !== undefined) ? dims.bedY : 1.22
      };
      if (hq) {
        hq.align(currentDims);
        setMode(mode);
        return group;
      }
      clearProcedural();
      const { L, W, bedY } = currentDims;
      const geos = {
        axleBar: new T.CylinderGeometry(0.065, 0.065, 2.08, 10),
        tireDual: new T.CylinderGeometry(WHEEL_RADIUS, WHEEL_RADIUS, 0.25, 20),
        rimDual: new T.CylinderGeometry(WHEEL_RADIUS * 0.54, WHEEL_RADIUS * 0.54, 0.26, 14),
        tireSingle: new T.CylinderGeometry(WHEEL_RADIUS, WHEEL_RADIUS, 0.34, 20),
        rimSingle: new T.CylinderGeometry(WHEEL_RADIUS * 0.54, WHEEL_RADIUS * 0.54, 0.35, 14)
      };
      buildChassis(T, group, L, W, bedY, bank, geos, meshes, wheelRotors);
      cabPivot = buildTractor(T, group, L, W, bedY, bank, geos, meshes, wheelRotors);
      setMode(mode);
      return group;
    }

    function stopIntro() { if (rafId !== null && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafId); rafId = null; }

    function playIntroAnimation(animOpts) {
      const cfg = animOpts || lastIntroOpts || {};
      lastIntroOpts = cfg;
      stopIntro();
      const containerGroup = cfg.containerGroup || null;
      const onUpdate = typeof cfg.onUpdate === 'function' ? cfg.onUpdate : null;
      const onComplete = typeof cfg.onComplete === 'function' ? cfg.onComplete : null;
      const wake = typeof cfg.wakeRender === 'function' ? cfg.wakeRender : (typeof root.wakeSceneRender === 'function' ? root.wakeSceneRender : null);

      const reduced = Boolean(root && typeof root.matchMedia === 'function' && root.matchMedia('(prefers-reduced-motion: reduce)').matches);
      if (reduced || typeof requestAnimationFrame !== 'function') {
        group.position.x = 0;
        if (containerGroup) containerGroup.position.x = 0;
        if (cabPivot) cabPivot.rotation.z = 0;
        setMode('ghost');
        if (onUpdate) onUpdate({ phase: 'done', progress: 1, offsetX: 0, cutawaySuspended: false });
        if (onComplete) onComplete();
        return;
      }

      group.visible = true;
      applyOpacity(1.0, true, 1.0);
      group.position.x = INTRO_OFFSET_X;
      if (containerGroup) containerGroup.position.x = INTRO_OFFSET_X;
      const startMs = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();

      function tick(nowMs) {
        const elapsed = Math.max(0, (nowMs - startMs) / 1000);
        if (elapsed < DRIVE_DURATION) {
          const t1 = Math.min(1, elapsed / DRIVE_DURATION);
          const offsetX = INTRO_OFFSET_X * Math.pow(1 - t1, 3);
          group.position.x = offsetX;
          if (containerGroup) containerGroup.position.x = offsetX;
          const rotZ = -(offsetX - INTRO_OFFSET_X) / WHEEL_RADIUS;
          for (let i = 0; i < wheelRotors.length; i++) wheelRotors[i].rotation.z = rotZ;
          if (cabPivot) {
            const bt = Math.max(0, (t1 - 0.72) / 0.28);
            cabPivot.rotation.z = bt > 0 ? (-0.024 * Math.sin(bt * Math.PI * 1.6) * Math.exp(-bt * 2.2)) : 0;
          }
          if (onUpdate) onUpdate({ phase: 'driving', progress: t1, offsetX, cutawaySuspended: true, hqShellActive: Boolean(hq && hq.shellMesh) });
          if (wake) wake(4);
          rafId = requestAnimationFrame(tick);
          return;
        }
        if (elapsed < TOTAL_DURATION) {
          const t2 = Math.min(1, (elapsed - DRIVE_DURATION) / FADE_DURATION);
          const smooth = t2 * t2 * (3 - 2 * t2);
          group.position.x = 0;
          if (containerGroup) containerGroup.position.x = 0;
          if (cabPivot) cabPivot.rotation.z *= (1 - smooth);
          applyOpacity(1.0 + (GHOST_OPACITY - 1.0) * smooth, true, 1.0 - smooth);
          if (onUpdate) onUpdate({ phase: 'fading', progress: t2, offsetX: 0, cutawaySuspended: false, hqShellActive: false });
          if (wake) wake(4);
          rafId = requestAnimationFrame(tick);
          return;
        }
        rafId = null;
        group.position.x = 0;
        if (containerGroup) containerGroup.position.x = 0;
        if (cabPivot) cabPivot.rotation.z = 0;
        setMode('ghost');
        if (onUpdate) onUpdate({ phase: 'done', progress: 1, offsetX: 0, cutawaySuspended: false, hqShellActive: false });
        if (wake) wake(4);
        if (onComplete) onComplete();
      }
      rafId = requestAnimationFrame(tick);
    }

    function dispose() {
      stopIntro();
      clearProcedural();
      Object.keys(bank.solid).forEach((k) => { bank.solid[k].dispose(); bank.ghost[k].dispose(); });
    }

    if (opts.dims) rebuild(opts.dims);
    return {
      group, rebuild, setMode, getMode: () => mode, cycleTruckVisibility,
      mountHQModel, setShowHQShell, isHQMounted: () => Boolean(hq), getHQController: () => hq,
      hasHQShell: () => Boolean(hq && hq.shellMesh), isShowingHQShell: () => Boolean(hq && hq.shellMesh && hq.shellMesh.visible),
      playIntroAnimation, replayIntro: () => playIntroAnimation(lastIntroOpts || {}),
      stopIntro, dispose, getMeshCount: () => (hq ? (2 + (hq.spineMeshCount || 0)) : meshes.length), getAxleCount: () => (hq ? 5 : wheelRotors.length)
    };
  }

  return { WHEEL_RADIUS, GHOST_OPACITY, INTRO_OFFSET_X, DRIVE_DURATION, FADE_DURATION, TOTAL_DURATION, COLORS, createRig };
});
