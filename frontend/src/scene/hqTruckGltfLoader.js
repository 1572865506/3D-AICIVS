/**
 * hqTruckGltfLoader.js — 产品级高精度 PBR GLB 重卡两部件等比加载与伸缩车架装配器
 * 加载精修后的 /frontend/assets/models/scania_truck_hq.glb（FrontTractor + RearBogie），
 * 严格 1:1:1 等比缩放绝不拉伸，切换柜型仅平移前后总成间距并用规则 TelescopicSpine 无缝插接。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.HQTruckGltfLoader = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const DEFAULT_GLB_URL = '/frontend/assets/models/scania_truck_hq.glb', REF_BED_Y = 1.22;
  const DEFAULT_SPINE_SPEC = Object.freeze({
    deckY: 1.212, beamZ: 0.435, beamWidth: 0.1933, beamBottomY: 0.8603,
    railZ: 1.0972, railUpperY: 0.8652, railLowerY: 0.5172,
    railHeight: 0.1257, railDepth: 0.0677, pipeZ: 1.015, pipeY: 0.8942
  });
  let cachedPromise = null;

  function loadTemplate(THREE, url) {
    if (cachedPromise && !url) return cachedPromise;
    if (!THREE || typeof THREE.GLTFLoader !== 'function') return Promise.reject(new Error('THREE.GLTFLoader unavailable'));
    const p = new Promise((resolve, reject) => {
      new THREE.GLTFLoader().load(url || DEFAULT_GLB_URL, resolve, undefined, (err) => {
        if (!url) cachedPromise = null;
        reject(err);
      });
    });
    if (!url) cachedPromise = p;
    return p;
  }

  function enhanceTexture(THREE, tex, isSRGB, maxAniso) {
    if (!tex) return null;
    tex.anisotropy = maxAniso || 16;
    tex.generateMipmaps = true;
    if (THREE.LinearMipmapLinearFilter) tex.minFilter = THREE.LinearMipmapLinearFilter;
    if (THREE.LinearFilter) tex.magFilter = THREE.LinearFilter;
    if (isSRGB && THREE.sRGBEncoding) tex.encoding = THREE.sRGBEncoding;
    tex.needsUpdate = true;
    return tex;
  }

  function buildShowroomMaterials(THREE, srcMat, ghostOpacity, maxAniso) {
    const MatCtor = THREE.MeshPhysicalMaterial || THREE.MeshStandardMaterial;
    const map = enhanceTexture(THREE, srcMat && srcMat.map, true, maxAniso);
    const mrTex = enhanceTexture(THREE, srcMat && (srcMat.roughnessMap || srcMat.metalnessMap), false, maxAniso);
    const gOp = ghostOpacity || 0.16;
    const baseCfg = {
      color: new THREE.Color(0xffffff), map, normalMap: null, roughnessMap: mrTex, metalnessMap: mrTex,
      metalness: 1.0, roughness: 1.0, envMapIntensity: 0.96, side: THREE.DoubleSide
    };
    if (THREE.MeshPhysicalMaterial) {
      baseCfg.clearcoat = 0.38;
      baseCfg.clearcoatRoughness = 0.16;
      if (mrTex) baseCfg.clearcoatMap = mrTex; // R 通道为清漆遮罩：车漆高亮、轮胎橡胶哑光
    }
    const solidTruckMat = new MatCtor(baseCfg);
    const ghostTruckMat = new MatCtor(Object.assign({}, baseCfg, { transparent: true, opacity: gOp, depthWrite: false, envMapIntensity: 0.48 }));
    const beamDef = { color: new THREE.Color(0x1b2028), metalness: 0.46, roughness: 0.52, envMapIntensity: 0.70 };
    const railDef = { color: new THREE.Color(0x8f99a8), metalness: 0.78, roughness: 0.28, envMapIntensity: 0.85 };
    const mkGhost = (d) => new THREE.MeshStandardMaterial(Object.assign({}, d, { transparent: true, opacity: gOp, depthWrite: false }));
    return {
      solidTruckMat, ghostTruckMat,
      spineBeamSolid: new THREE.MeshStandardMaterial(beamDef), spineBeamGhost: mkGhost(beamDef),
      spineRailSolid: new THREE.MeshStandardMaterial(railDef), spineRailGhost: mkGhost(railDef)
    };
  }

  /** 构建规则光滑的中段伸缩车架（工字钢双纵梁 + 甲板桥 + 横梁池 + 铝合金双层防钻护栏 + 气管） */
  function buildTelescopicSpine(THREE, mats, spec) {
    const sp = Object.assign({}, DEFAULT_SPINE_SPEC, spec || {});
    const group = new THREE.Group();
    group.name = 'TelescopicSpine';
    const unitBox = new THREE.BoxGeometry(1, 1, 1), allMeshes = [];
    const mk = (isRail, cast) => {
      const m = new THREE.Mesh(unitBox, isRail ? mats.spineRailSolid : mats.spineBeamSolid);
      m.castShadow = Boolean(cast); m.receiveShadow = true; m.userData.isRail = Boolean(isRail);
      group.add(m); allMeshes.push(m); return m;
    };
    const setBox = (m, cx, cy, cz, sx, sy, sz) => {
      m.position.set(cx, cy, cz);
      m.scale.set(Math.max(0.001, sx), Math.max(0.001, sy), Math.max(0.001, sz));
    };
    const beams = [-1, 1].map((sign) => ({ sign, top: mk(false, true), web: mk(false, true), bot: mk(false, true), pipe: mk(false, false) }));
    const deckBridge = mk(false, false), crossPool = Array.from({ length: 6 }, () => mk(false, false));
    const guards = [-1, 1].map((sign) => ({ sign, upper: mk(true, true), lower: mk(true, true), postF: mk(false, false), postM: mk(false, false) }));

    function update(rearCutX, frontCutX, s) {
      const overlap = 0.28 * s, x0 = rearCutX - overlap, x1 = frontCutX + overlap;
      const beamLen = Math.max(0.08 * s, x1 - x0), beamMid = (x0 + x1) * 0.5;
      const topY = (sp.deckY - 0.004) * s, botY = (sp.beamBottomY + 0.004) * s;
      const flangeH = 0.024 * s, webH = Math.max(0.04 * s, (topY - botY) - flangeH * 2);
      const flangeW = (sp.beamWidth - 0.010) * s, webW = 0.030 * s, bz = sp.beamZ * s;
      beams.forEach((b) => {
        const z = b.sign * bz;
        setBox(b.top, beamMid, topY - flangeH * 0.5, z, beamLen, flangeH, flangeW);
        setBox(b.web, beamMid, (topY + botY) * 0.5, z, beamLen, webH, webW);
        setBox(b.bot, beamMid, botY + flangeH * 0.5, z, beamLen, flangeH, flangeW);
        setBox(b.pipe, beamMid, sp.pipeY * s, b.sign * sp.pipeZ * s, beamLen, 0.032 * s, 0.032 * s);
      });

      const gap = Math.max(0, frontCutX - rearCutX);
      deckBridge.visible = gap > 0.02 * s;
      if (deckBridge.visible) setBox(deckBridge, (rearCutX + frontCutX) * 0.5, (sp.deckY - 0.013) * s, 0, gap + 0.12 * s, 0.018 * s, 2.08 * s);

      const nCross = gap > 0.9 * s ? Math.min(crossPool.length, Math.max(1, Math.floor(gap / (1.35 * s)))) : 0;
      for (let i = 0; i < crossPool.length; i++) {
        crossPool[i].visible = i < nCross;
        if (i < nCross) setBox(crossPool[i], rearCutX + gap * ((i + 1) / (nCross + 1)), (topY + botY) * 0.5 + 0.04 * s, 0, 0.11 * s, webH * 0.72, (sp.railZ * 2 - 0.12) * s);
      }

      const showGuard = gap > 0.55 * s, gx0 = rearCutX - 0.06 * s, gx1 = frontCutX - 0.14 * s;
      const gLen = Math.max(0.1 * s, gx1 - gx0), gMid = (gx0 + gx1) * 0.5;
      const rh = sp.railHeight * s, rd = sp.railDepth * s, rz = sp.railZ * s, uy = sp.railUpperY * s, ly = sp.railLowerY * s;
      guards.forEach((g) => {
        const z = g.sign * rz, pz = g.sign * (rz - 0.028 * s);
        g.upper.visible = g.lower.visible = g.postF.visible = showGuard;
        g.postM.visible = showGuard && gLen > 3.2 * s;
        if (showGuard) {
          setBox(g.upper, gMid, uy, z, gLen, rh, rd);
          setBox(g.lower, gMid, ly, z, gLen, rh, rd);
          const postH = (sp.deckY * s) - ly + 0.04 * s, postY = ly + postH * 0.5 - 0.03 * s;
          setBox(g.postF, gx1 - 0.08 * s, postY, pz, 0.075 * s, postH, 0.055 * s);
          if (g.postM.visible) setBox(g.postM, gMid, postY, pz, 0.075 * s, postH, 0.055 * s);
        }
      });
      return gap;
    }
    return { group, meshes: allMeshes, update, dispose: () => unitBox.dispose() };
  }

  function createHQController(THREE, gltf, opts) {
    const nodes = {};
    let srcMat = null;
    gltf.scene.traverse((obj) => {
      if (obj.isMesh && obj.name) { nodes[obj.name] = obj; if (!srcMat && obj.material) srcMat = obj.material; }
    });
    const frontNode = nodes.FrontTractor || nodes.TractorCab, rearNode = nodes.RearBogie || nodes.TrailerChassis;
    if (!frontNode || !rearNode) return null;

    const mats = buildShowroomMaterials(THREE, srcMat, opts && opts.ghostOpacity, (opts && opts.maxAnisotropy) || 16);
    const frontMesh = new THREE.Mesh(frontNode.geometry, mats.solidTruckMat);
    const rearMesh = new THREE.Mesh(rearNode.geometry, mats.solidTruckMat);
    frontMesh.name = 'FrontTractor'; rearMesh.name = 'RearBogie';
    [frontMesh, rearMesh].forEach((m) => { m.castShadow = true; m.receiveShadow = true; });

    const fMeta = frontNode.userData || {}, rMeta = rearNode.userData || {};
    const spine = buildTelescopicSpine(THREE, mats, fMeta.spine);
    const frontCutLocal = typeof fMeta.cutX === 'number' ? fMeta.cutX : -3.0659;
    const rearCutLocal = typeof rMeta.cutX === 'number' ? rMeta.cutX : 2.8846;
    let state = { scale: 1, frontX: 6.096, rearX: -6.096, spineGap: 6.24 };

    return {
      frontMesh, rearMesh, cabMesh: frontMesh, chassisMesh: rearMesh,
      spineGroup: spine.group, spineMeshCount: spine.meshes.length, shellMesh: null, hasShell: false, mats,
      getState: () => Object.assign({}, state),
      align(dims) {
        const L = (dims && dims.L) || 12.192, bedY = (dims && dims.bedY !== undefined) ? dims.bedY : REF_BED_Y;
        const s = bedY / REF_BED_Y;
        frontMesh.scale.set(s, s, s); // 严格 1:1:1 等比缩放：绝不沿 X/Z 拉伸车头或后轮组
        rearMesh.scale.set(s, s, s);
        const frontX = L * 0.5, frontCutX = frontX + frontCutLocal * s;
        const rearX = Math.min(-L * 0.5, frontCutX - 0.08 * s - rearCutLocal * s);
        frontMesh.position.set(frontX, 0, 0);
        rearMesh.position.set(rearX, 0, 0);
        state = { scale: s, frontX, rearX, spineGap: spine.update(rearX + rearCutLocal * s, frontCutX, s) };
      },
      syncVisualState(opacity) {
        const isSolid = opacity >= 0.995;
        mats.ghostTruckMat.opacity = mats.spineBeamGhost.opacity = mats.spineRailGhost.opacity = opacity;
        frontMesh.material = rearMesh.material = isSolid ? mats.solidTruckMat : mats.ghostTruckMat;
        frontMesh.castShadow = rearMesh.castShadow = isSolid;
        spine.meshes.forEach((m) => {
          m.material = m.userData.isRail ? (isSolid ? mats.spineRailSolid : mats.spineRailGhost) : (isSolid ? mats.spineBeamSolid : mats.spineBeamGhost);
          m.castShadow = isSolid && Boolean(m.userData.isRail);
        });
      }
    };
  }

  function attachToRig(options) {
    const opts = options || {}, THREE = opts.THREE || (root && root.THREE), rig = opts.rig;
    if (!THREE || !rig || typeof THREE.GLTFLoader !== 'function') return Promise.resolve(false);
    return loadTemplate(THREE, opts.url).then((gltf) => {
      if (!gltf || !gltf.scene) return false;
      const ctrl = createHQController(THREE, gltf, opts);
      if (!ctrl) return false;
      if (typeof rig.mountHQModel === 'function') rig.mountHQModel(ctrl);
      if (typeof opts.onLoaded === 'function') opts.onLoaded(ctrl);
      if (typeof root.wakeSceneRender === 'function') root.wakeSceneRender(20);
      return true;
    }).catch((err) => {
      console.warn('[3D-AICIVS] HQ GLB 加载回退至程序化模型:', err && err.message ? err.message : err);
      return false;
    });
  }

  return { DEFAULT_GLB_URL, DEFAULT_SPINE_SPEC, loadTemplate, buildTelescopicSpine, createHQController, attachToRig };
});
