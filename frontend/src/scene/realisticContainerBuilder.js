(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.RealisticContainerBuilder = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const DEFAULT_PALETTE = Object.freeze({
    panelHex: '#a4acb6', frameHex: '#6e7682', rubberHex: '#1b2026',
    galvanizedHex: '#c8d0d8', hingeHex: '#4f5762', slotHex: '#11161b'
  });

  function resolveThree(THREE) {
    const lib = THREE || (root && root.THREE);
    if (!lib) throw new Error('RealisticContainerBuilder requires THREE');
    return lib;
  }

  /** 工业级梯形深波纹面板（平坦波峰 + 斜腹板 + 平坦波谷 + 硬朗金属折光法线） */
  function createTrapezoidalCorrugatedGeometry(spanU, spanV, numWaves, depth, THREE) {
    const T = resolveThree(THREE);
    const waves = Math.max(2, Math.round(numWaves || 12));
    const halfD = (depth || 0.032) * 0.5;
    const stepsPerWave = 6;
    const segU = waves * stepsPerWave;
    const geo = new T.PlaneGeometry(spanU, spanV, segU, 1);
    const pos = geo.attributes.position;
    const uv = geo.attributes.uv;
    const phaseU = [0.0, 0.18, 0.30, 0.70, 0.82, 1.0];
    const phaseZ = [-halfD, -halfD, halfD, halfD, -halfD, -halfD];
    const waveSpan = spanU / waves;
    const cols = segU + 1;

    for (let row = 0; row < 2; row++) {
      for (let col = 0; col < cols; col++) {
        const idx = row * cols + col;
        const wIdx = Math.min(waves - 1, Math.floor(col / stepsPerWave));
        const st = col === segU ? 5 : (col % stepsPerWave);
        const uNorm = (wIdx + phaseU[st]) / waves;
        pos.setX(idx, -spanU * 0.5 + (wIdx + phaseU[st]) * waveSpan);
        pos.setZ(idx, (col === 0 || col === segU) ? 0 : phaseZ[st]);
        if (uv) uv.setX(idx, uNorm);
      }
    }
    pos.needsUpdate = true;
    if (uv) uv.needsUpdate = true;
    geo.computeVertexNormals();
    return geo;
  }

  /** 2048×768 超清集装箱侧壁工业贴图（波谷 AO 立体阴影渐变 + 精细金属拉丝噪点 + 401/AICIVS Corporate + ISO 6346 丝印） */
  function createContainerSideTexture(spec, options, THREE) {
    const T = resolveThree(THREE), opts = options || {};
    const doc = opts.document || (root && root.document);
    if (!doc || typeof doc.createElement !== 'function') return null;
    const W = 2048, H = 768, canvas = doc.createElement('canvas');
    canvas.width = W; canvas.height = H;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;

    const grad = ctx.createLinearGradient(0, 0, 0, H);
    grad.addColorStop(0, '#bcc4ce');
    grad.addColorStop(0.16, opts.baseColor || DEFAULT_PALETTE.panelHex);
    grad.addColorStop(0.84, '#979faa');
    grad.addColorStop(1, '#7d8590');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, W, H);

    // 与梯形深波纹 UV 相位严格对齐的波谷 AO 立体阴影与波峰折光高光
    const waves = Math.max(2, Math.round(opts.numWaves || (((spec && spec.extL) || 12.192) * 3.0)));
    const wPx = W / waves;
    for (let w = 0; w < waves; w++) {
      const x0 = w * wPx, wg = ctx.createLinearGradient(x0, 0, x0 + wPx, 0);
      [
        [0.00, 'rgba(15,21,30,0.14)'], [0.17, 'rgba(12,18,26,0.21)'], [0.30, 'rgba(255,255,255,0.08)'],
        [0.69, 'rgba(255,255,255,0.06)'], [0.83, 'rgba(12,18,26,0.21)'], [1.00, 'rgba(15,21,30,0.14)']
      ].forEach(([p, c]) => wg.addColorStop(p, c));
      ctx.fillStyle = wg;
      ctx.fillRect(x0, 0, wPx + 0.6, H);
    }

    // 确定性精细金属拉丝纹与微颗粒噪点
    let seed = 0x41494356;
    const rnd = () => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed / 4294967296; };
    for (let i = 0; i < 320; i++) {
      ctx.fillStyle = i % 2 === 0 ? 'rgba(255,255,255,0.028)' : 'rgba(18,24,32,0.026)';
      ctx.fillRect(0, Math.floor(rnd() * H), W, 1 + (i % 3 === 0 ? 1 : 0));
    }
    for (let j = 0; j < 1600; j++) {
      ctx.fillStyle = j % 2 === 0 ? 'rgba(255,255,255,0.035)' : 'rgba(16,22,30,0.035)';
      ctx.fillRect(Math.floor(rnd() * W), Math.floor(rnd() * H), 3 + (j % 7), 1);
    }
    const drawAO = (y0, y1, a0, a1, ry, rh) => {
      const g = ctx.createLinearGradient(0, y0, 0, y1);
      g.addColorStop(0, `rgba(16,22,30,${a0})`); g.addColorStop(1, `rgba(16,22,30,${a1})`);
      ctx.fillStyle = g; ctx.fillRect(0, ry, W, rh);
    };
    drawAO(0, 52, 0.25, 0, 0, 52);
    drawAO(H - 56, H, 0, 0.28, H - 56, 56);

    const tractorOnRight = Boolean(opts.tractorOnRight);
    const badgeX = tractorOnRight ? 1428 : 108, isoX = tractorOnRight ? 92 : 1696;

    // 前上方深炭灰底反白 `401 | AICIVS Corporate` 超清丝印标识
    ctx.fillStyle = '#303741'; ctx.fillRect(badgeX, 106, 184, 92);
    ctx.strokeStyle = 'rgba(236,241,247,0.55)'; ctx.lineWidth = 2.5;
    ctx.strokeRect(badgeX + 1.5, 107.5, 181, 89);
    ctx.fillStyle = '#f4f7fb'; ctx.textBaseline = 'middle';
    ctx.font = '700 64px Inter, "Helvetica Neue", Arial, sans-serif';
    ctx.fillText('401', badgeX + 32, 154);
    ctx.fillStyle = '#47505e'; ctx.fillRect(badgeX + 202, 112, 4, 80);
    ctx.fillStyle = '#252c35'; ctx.font = '700 46px Inter, "Helvetica Neue", Arial, sans-serif';
    ctx.fillText('AICIVS', badgeX + 220, 134);
    ctx.fillStyle = '#434b57'; ctx.font = '600 30px Inter, "Helvetica Neue", Arial, sans-serif';
    ctx.fillText('Corporate', badgeX + 222, 178);

    // 后侧 ISO 6346 标准箱号（带校验位方框）、铭牌矩阵与高柜黄黑警示标贴
    const extL = (spec && spec.extL) || 12.192, isHighCube = Boolean(spec && (spec.extH || 2.59) > 2.7);
    const sizeCode = extL > 13.0 ? 'L5G1' : (isHighCube ? '45G1' : (extL < 8.0 ? '22G1' : '42G1'));
    const maxKg = spec && spec.maxPayloadTons ? Math.round((spec.maxPayloadTons + 3.85) * 1000) : 32500;
    ctx.fillStyle = '#232931'; ctx.font = '700 30px "SF Mono", "Courier New", monospace';
    ctx.fillText('AICU 401829', isoX, 128);
    ctx.strokeStyle = '#232931'; ctx.lineWidth = 3;
    ctx.strokeRect(isoX + 214, 108, 34, 38); ctx.fillText('7', isoX + 222, 128);
    ctx.font = '700 26px "SF Mono", "Courier New", monospace'; ctx.fillText(sizeCode, isoX, 168);
    ctx.fillStyle = '#2f3640'; ctx.font = '600 21px "SF Mono", "Courier New", monospace';
    ctx.fillText(`MAX GROSS ${maxKg.toLocaleString()} KG`, isoX, 224);
    ctx.fillText('TARE       3,850 KG', isoX, 256);
    ctx.fillText(`NET       ${Math.max(18000, maxKg - 3850).toLocaleString()} KG`, isoX, 288);
    ctx.fillText(`CU.CAP      ${spec && spec.nominalVol ? spec.nominalVol.toFixed(1) : '76.4'} M3`, isoX, 320);

    const warnY = 468;
    ctx.fillStyle = '#f4c215'; ctx.fillRect(isoX, warnY, 196, 88);
    ctx.fillStyle = '#161a20';
    for (let sx = 0; sx < 196; sx += 32) {
      ctx.fillRect(isoX + sx, warnY, 16, 16); ctx.fillRect(isoX + sx + 16, warnY + 72, 16, 16);
    }
    ctx.font = '700 26px Inter, Arial, sans-serif';
    ctx.fillText(isHighCube ? "2.9m / 9'6\"" : "2.6m / 8'6\"", isoX + 22, warnY + 46);
    ctx.fillStyle = '#293038'; ctx.fillRect(isoX, 604, 132, 46);
    ctx.fillStyle = '#e6ecf2'; ctx.font = '700 20px "SF Mono", monospace';
    ctx.fillText('ISO 6346', isoX + 16, 628);

    const tex = new T.CanvasTexture(canvas);
    if (T.sRGBEncoding) tex.encoding = T.sRGBEncoding;
    if (T.LinearMipmapLinearFilter) tex.minFilter = T.LinearMipmapLinearFilter;
    if (T.LinearFilter) tex.magFilter = T.LinearFilter;
    tex.anisotropy = 16; tex.needsUpdate = true;
    return tex;
  }

  function pushDoorMesh(T, parent, geo, mat, pos, list, castShadow) {
    const m = new T.Mesh(geo, mat);
    if (pos) m.position.set(pos[0], pos[1], pos[2]);
    if (castShadow) m.castShadow = true;
    m.userData.defaultMat = mat;
    parent.add(m);
    list.push(m);
    return m;
  }

  function addLockRod(T, parent, zPos, h, rodMat, brkMat, list) {
    const sign = zPos >= 0 ? -1 : 1;
    pushDoorMesh(T, parent, new T.CylinderGeometry(0.017, 0.017, h - 0.06, 12), rodMat, [-0.036, 0, zPos], list, true);
    const camGeo = new T.BoxGeometry(0.044, 0.056, 0.046);
    const guideGeo = new T.BoxGeometry(0.038, 0.034, 0.052);
    [-(h * 0.5 - 0.035), h * 0.5 - 0.035].forEach((y) => pushDoorMesh(T, parent, camGeo, brkMat, [-0.032, y, zPos], list));
    [-h * 0.30, 0, h * 0.30].forEach((y) => pushDoorMesh(T, parent, guideGeo, brkMat, [-0.028, y, zPos], list));
    const handleY = -h * 0.20;
    pushDoorMesh(T, parent, new T.BoxGeometry(0.022, 0.036, 0.24), rodMat, [-0.052, handleY, zPos + sign * 0.09], list);
    pushDoorMesh(T, parent, new T.BoxGeometry(0.032, 0.064, 0.052), brkMat, [-0.038, handleY, zPos + sign * 0.18], list);
  }

  function buildDoorLeaf(T, dir, postX, postZ, doorH, mats, doorGeo, list) {
    const leafW = postZ + 0.003;
    const bt = 0.038;
    const bw = 0.048;
    const group = new T.Group();
    group.position.set(-postX, 0, -dir * postZ);

    const leaf = pushDoorMesh(T, group, doorGeo, mats.solidBackMat, [0, 0, dir * leafW * 0.5], list, true);
    leaf.rotation.y = Math.PI * 0.5;

    const frameGroup = new T.Group();
    frameGroup.position.set(0, 0, dir * leafW * 0.5);
    const barSpecs = [
      [[bt, bw, leafW], [0, doorH * 0.5 - bw * 0.5, 0], mats.frameSolidMat],
      [[bt, bw, leafW], [0, -doorH * 0.5 + bw * 0.5, 0], mats.frameSolidMat],
      [[bt, doorH, bw], [0, 0, -dir * (leafW * 0.5 - bw * 0.5)], mats.frameSolidMat],
      [[bt, doorH, bw], [0, 0, dir * (leafW * 0.5 - bw * 0.5)], mats.frameSolidMat],
      // 黑色橡胶门封边框
      [[bt + 0.008, 0.016, leafW + 0.008], [-0.004, doorH * 0.5 - 0.004, 0], mats.rubberMat],
      [[bt + 0.008, 0.016, leafW + 0.008], [-0.004, -doorH * 0.5 + 0.004, 0], mats.rubberMat],
      [[bt + 0.008, doorH + 0.008, 0.016], [-0.004, 0, dir * (leafW * 0.5 - 0.002)], mats.rubberMat]
    ];
    barSpecs.forEach(([g, p, m]) => pushDoorMesh(T, frameGroup, new T.BoxGeometry(g[0], g[1], g[2]), m, p, list));
    group.add(frameGroup);

    const hingeGeo = new T.BoxGeometry(0.056, 0.082, 0.042);
    [-doorH * 0.39, -doorH * 0.13, doorH * 0.13, doorH * 0.39].forEach((hy) => {
      pushDoorMesh(T, group, hingeGeo, mats.hingeMat, [-0.026, hy, dir * 0.018], list);
    });
    [dir * leafW * 0.28, dir * leafW * 0.74].forEach((rz) => addLockRod(T, group, rz, doorH, mats.rodMat, mats.hingeMat, list));
    return group;
  }

  function buildContainerAssembly(ctx) {
    const T = resolveThree(ctx.THREE);
    const { containerGroup, currentSpec, renderConfig, dims, materials, registerDynamicSkeleton, dynamicWalls, dynamicDoorComponents } = ctx;
    const { cs, postW, railH, railD } = dims;
    const postZ = currentSpec.intW * 0.5 + 0.024;
    const halfW = postZ + cs * 0.5;
    const W = halfW * 2;
    const postX = currentSpec.intL * 0.5 + 0.028;
    const halfL = postX + cs * 0.5;
    const L = halfL * 2;
    const halfH = currentSpec.intH * 0.5 + railH * 0.5 + 0.020;
    const H = halfH * 2;

    const { frameSolidMat, foregroundCutawayMat, solidBackMat, steelFloorMat } = materials;
    const rubberMat = new T.MeshStandardMaterial({ color: DEFAULT_PALETTE.rubberHex, metalness: 0.05, roughness: 0.85, side: T.DoubleSide });
    const rodMat = new T.MeshStandardMaterial({ color: DEFAULT_PALETTE.galvanizedHex, metalness: 0.88, roughness: 0.24, envMapIntensity: 0.9, side: T.DoubleSide });
    const hingeMat = new T.MeshStandardMaterial({ color: DEFAULT_PALETTE.hingeHex, metalness: 0.72, roughness: 0.35, side: T.DoubleSide });
    const slotMat = new T.MeshBasicMaterial({ color: DEFAULT_PALETTE.slotHex, side: T.DoubleSide });

    // 8 个精细角件（三面椭圆吊装孔）
    const cornerBoxGeo = new T.BoxGeometry(cs, cs, cs);
    const holeGeo = new T.CylinderGeometry(0.024, 0.024, 0.012, 12);
    const corners = [
      [-1, -1, -1, ['back', 'door', 'floor']], [ 1, -1, -1, ['back', 'rear', 'floor']],
      [-1, -1,  1, ['front', 'door', 'floor']], [ 1, -1,  1, ['front', 'rear', 'floor']],
      [-1,  1, -1, ['back', 'door', 'roof']], [ 1,  1, -1, ['back', 'rear', 'roof']],
      [-1,  1,  1, ['front', 'door', 'roof']], [ 1,  1,  1, ['front', 'rear', 'roof']]
    ];
    corners.forEach(([sx, sy, sz, faces]) => {
      const g = new T.Group();
      g.position.set(sx * (halfL - cs * 0.5), sy * (halfH - cs * 0.5), sz * (halfW - cs * 0.5));
      const addSkel = (geo, mat, pos, rot, scale) => {
        const m = new T.Mesh(geo, mat);
        if (pos) m.position.set(pos[0], pos[1], pos[2]);
        if (rot) m.rotation.set(rot[0], rot[1], rot[2]);
        if (scale) m.scale.set(scale[0], scale[1], scale[2]);
        g.add(m);
        registerDynamicSkeleton(m, faces);
      };
      addSkel(cornerBoxGeo, frameSolidMat);
      addSkel(holeGeo, slotMat, [0, sy * (cs * 0.5 + 0.001), 0], null, [1.45, 1, 0.85]);
      addSkel(holeGeo, slotMat, [0, 0, sz * (cs * 0.5 + 0.001)], [Math.PI * 0.5, 0, 0], [1.35, 1, 0.8]);
      addSkel(holeGeo, slotMat, [sx * (cs * 0.5 + 0.001), 0, 0], [0, 0, Math.PI * 0.5], [0.8, 1, 1.35]);
      containerGroup.add(g);
    });

    // 4 根角立柱与 8 根上下纵横梁
    const postGeo = new T.BoxGeometry(postW, H - cs * 2, postW);
    const sideRailGeo = new T.BoxGeometry(L - cs * 2, railH, railD);
    const endRailGeo = new T.BoxGeometry(railD, railH, W - cs * 2);
    const bY = -halfH + railH * 0.5;
    const tY = halfH - railH * 0.5;
    [
      [postGeo, [-postX, 0, -postZ], ['door', 'back']], [postGeo, [postX, 0, -postZ], ['rear', 'back']],
      [postGeo, [-postX, 0,  postZ], ['door', 'front']], [postGeo, [postX, 0,  postZ], ['rear', 'front']],
      [sideRailGeo, [0, bY, -postZ], ['back', 'floor']], [sideRailGeo, [0, bY, postZ], ['front', 'floor']],
      [endRailGeo,  [ postX, bY, 0], ['rear', 'floor']], [endRailGeo,  [-postX, bY, 0], ['door', 'floor']],
      [sideRailGeo, [0, tY, -postZ], ['back', 'roof']], [sideRailGeo, [0, tY, postZ], ['front', 'roof']],
      [endRailGeo,  [ postX, tY, 0], ['rear', 'roof']], [endRailGeo,  [-postX, tY, 0], ['door', 'roof']]
    ].forEach(([geo, pos, faces]) => {
      const m = new T.Mesh(geo, frameSolidMat);
      m.position.set(pos[0], pos[1], pos[2]);
      registerDynamicSkeleton(m, faces);
      containerGroup.add(m);
    });

    // 地板 + 梯形深波纹顶板/左右侧壁/前封头墙
    const floorMesh = new T.Mesh(new T.BoxGeometry(currentSpec.intL + 0.02, 0.028, currentSpec.intW + 0.02), steelFloorMat);
    floorMesh.position.set(0, -currentSpec.intH * 0.5 - 0.014, 0);
    floorMesh.receiveShadow = true;
    floorMesh.userData = { faceKey: 'floor', normal: new T.Vector3(0, -1, 0), defaultMat: steelFloorMat };
    dynamicWalls.push(floorMesh);
    containerGroup.add(floorMesh);

    const panelSpanH = H - railH * 2 + 0.02;
    const panelSpanL = L - postW * 2 + 0.02;
    const panelSpanW = W - postW * 2 + 0.02;
    const numWavesLong = Math.round(L * 3.0);

    const sideTexFront = createContainerSideTexture(currentSpec, { baseColor: renderConfig.backColor, tractorOnRight: true, numWaves: numWavesLong }, T);
    const sideTexBack = createContainerSideTexture(currentSpec, { baseColor: renderConfig.backColor, tractorOnRight: false, numWaves: numWavesLong }, T);
    const makeSideMat = (tex) => new T.MeshStandardMaterial({ color: 0xffffff, map: tex, roughness: 0.40, metalness: 0.42, envMapIntensity: 0.56, side: T.FrontSide });
    const interiorLiningMat = new T.MeshStandardMaterial({ color: 0xb0b7c0, roughness: 0.52, metalness: 0.28, envMapIntensity: 0.36, side: T.BackSide });
    const sideMatFront = sideTexFront ? makeSideMat(sideTexFront) : solidBackMat;
    const sideMatBack = sideTexBack ? makeSideMat(sideTexBack) : solidBackMat;

    const addWall = (geo, initMat, defaultMat, pos, rot, faceKey, normal, recvShadow, addInteriorLining) => {
      const m = new T.Mesh(geo, initMat);
      m.position.set(pos[0], pos[1], pos[2]);
      if (rot) m.rotation.set(rot[0], rot[1], rot[2]);
      m.castShadow = true;
      if (recvShadow) m.receiveShadow = true;
      m.userData = { faceKey, normal: new T.Vector3(normal[0], normal[1], normal[2]), defaultMat };
      if (addInteriorLining) {
        const inner = new T.Mesh(geo, interiorLiningMat);
        inner.receiveShadow = Boolean(recvShadow);
        m.add(inner);
      }
      dynamicWalls.push(m);
      containerGroup.add(m);
    };
    const sideGeo = createTrapezoidalCorrugatedGeometry(panelSpanL, panelSpanH, numWavesLong, 0.032, T);
    addWall(createTrapezoidalCorrugatedGeometry(panelSpanL, panelSpanW, numWavesLong, 0.026, T), foregroundCutawayMat, solidBackMat, [0, halfH - railH * 0.5, 0], [-Math.PI * 0.5, 0, 0], 'roof', [0, 1, 0], false, false);
    addWall(sideGeo, foregroundCutawayMat, sideMatFront, [0, 0, postZ], null, 'front', [0, 0, 1], false, true);
    addWall(sideGeo, sideMatBack, sideMatBack, [0, 0, -postZ], [0, Math.PI, 0], 'back', [0, 0, -1], true, true);
    addWall(createTrapezoidalCorrugatedGeometry(panelSpanW, panelSpanH, 10, 0.030, T), solidBackMat, solidBackMat, [postX, 0, 0], [0, -Math.PI * 0.5, 0], 'rear', [1, 0, 0], true, false);

    // 后双开门（位于 -postX，含橡胶门封、4 根镀锌锁杆、每侧 4 枚铰链）
    const doorGeo = createTrapezoidalCorrugatedGeometry(postZ + 0.003 - 0.096, panelSpanH - 0.096, 6, 0.028, T);
    const doorMats = { solidBackMat, frameSolidMat, rubberMat, rodMat, hingeMat };
    const doorLeftGroup = buildDoorLeaf(T, 1, postX, postZ, panelSpanH, doorMats, doorGeo, dynamicDoorComponents);
    const doorRightGroup = buildDoorLeaf(T, -1, postX, postZ, panelSpanH, doorMats, doorGeo, dynamicDoorComponents);
    containerGroup.add(doorLeftGroup);
    containerGroup.add(doorRightGroup);

    return { doorLeftGroup, doorRightGroup, sideMatFront, sideMatBack, L, W, H, halfL, halfW, halfH, postX, postZ };
  }

  return { DEFAULT_PALETTE, createTrapezoidalCorrugatedGeometry, createContainerSideTexture, buildContainerAssembly };
});
