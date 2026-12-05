/**
 * hqTruckGltfLoader.js — 产品级高精度 PBR GLB 重卡与集装箱外壳加载与展厅级材质增强器
 * 自动加载 /frontend/assets/models/scania_truck_hq.glb（含 TractorCab / TrailerChassis / ContainerShell 三部件），
 * 无缝替换低多边形占位几何，支持丝滑牵引入场、半透明幽灵隐身与空柜实体展厅模式，静止态 0 FPS。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.HQTruckGltfLoader = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const DEFAULT_GLB_URL = '/frontend/assets/models/scania_truck_hq.glb';
  let cachedPromise = null;

  function loadTemplate(THREE, url) {
    if (cachedPromise) return cachedPromise;
    if (!THREE || typeof THREE.GLTFLoader !== 'function') {
      return Promise.reject(new Error('THREE.GLTFLoader unavailable'));
    }
    cachedPromise = new Promise((resolve, reject) => {
      const loader = new THREE.GLTFLoader();
      loader.load(
        url || DEFAULT_GLB_URL,
        (gltf) => resolve(gltf),
        undefined,
        (err) => { cachedPromise = null; reject(err); }
      );
    });
    return cachedPromise;
  }

  function buildShowroomMaterials(THREE, srcMat, ghostOpacity) {
    const MatCtor = THREE.MeshPhysicalMaterial || THREE.MeshStandardMaterial;
    const baseCfg = {
      color: srcMat && srcMat.color ? srcMat.color.clone() : new THREE.Color(0xffffff),
      map: (srcMat && srcMat.map) || null,
      normalMap: (srcMat && srcMat.normalMap) || null,
      roughnessMap: (srcMat && srcMat.roughnessMap) || null,
      metalnessMap: (srcMat && srcMat.metalnessMap) || null,
      metalness: srcMat && typeof srcMat.metalness === 'number' ? srcMat.metalness : 1.0,
      roughness: srcMat && typeof srcMat.roughness === 'number' ? srcMat.roughness : 1.0,
      envMapIntensity: 0.92,
      side: THREE.DoubleSide
    };
    if (THREE.MeshPhysicalMaterial) {
      baseCfg.clearcoat = 0.32;
      baseCfg.clearcoatRoughness = 0.20;
    }
    const solidTruckMat = new MatCtor(baseCfg);
    const ghostTruckMat = new MatCtor(Object.assign({}, baseCfg, {
      transparent: true,
      opacity: ghostOpacity || 0.16,
      depthWrite: false,
      envMapIntensity: 0.48
    }));
    const shellMat = new MatCtor(Object.assign({}, baseCfg, {
      transparent: false,
      opacity: 1.0,
      depthWrite: true
    }));
    return { solidTruckMat, ghostTruckMat, shellMat };
  }

  function attachToRig(options) {
    const opts = options || {};
    const THREE = opts.THREE || (root && root.THREE);
    const rig = opts.rig;
    if (!THREE || !rig || typeof THREE.GLTFLoader !== 'function') return Promise.resolve(false);

    return loadTemplate(THREE, opts.url).then((gltf) => {
      if (!gltf || !gltf.scene) return false;
      const nodes = {};
      let srcMat = null;
      gltf.scene.traverse((obj) => {
        if (obj.isMesh && obj.name) {
          nodes[obj.name] = obj;
          if (!srcMat && obj.material) srcMat = obj.material;
        }
      });
      if (!nodes.TractorCab || !nodes.TrailerChassis) return false;

      const mats = buildShowroomMaterials(THREE, srcMat, opts.ghostOpacity || 0.16);
      const cabMesh = new THREE.Mesh(nodes.TractorCab.geometry, mats.solidTruckMat);
      const chassisMesh = new THREE.Mesh(nodes.TrailerChassis.geometry, mats.solidTruckMat);
      const shellMesh = nodes.ContainerShell
        ? new THREE.Mesh(nodes.ContainerShell.geometry, mats.shellMat)
        : null;

      [cabMesh, chassisMesh, shellMesh].forEach((m) => {
        if (!m) return;
        m.castShadow = true;
        m.receiveShadow = true;
      });

      const hqController = {
        cabMesh,
        chassisMesh,
        shellMesh,
        mats,
        align(dims) {
          const L = (dims && dims.L) || 12.19;
          const W = (dims && dims.W) || 2.44;
          const H = (dims && dims.H) || 2.89;
          const bedY = (dims && dims.bedY !== undefined) ? dims.bedY : 1.22;
          const scaleY = bedY / 0.1215;
          const scaleZ = W / 0.2495;
          cabMesh.scale.set(scaleY, scaleY, scaleZ);
          cabMesh.position.set(L * 0.5 - 0.3985 * scaleY, 0, 0);
          chassisMesh.scale.set(L / 0.800, scaleY, scaleZ);
          chassisMesh.position.set(0, 0, 0);
          if (shellMesh) {
            const sx = L / 0.7956;
            const sy = H / 0.2579;
            shellMesh.scale.set(sx, sy, scaleZ);
            shellMesh.position.set(-0.0011 * sx, bedY - 0.1211 * sy, 0);
          }
        },
        syncVisualState(opacity, showShell, shellOpacity) {
          const isSolid = opacity >= 0.995;
          mats.ghostTruckMat.opacity = opacity;
          const targetMat = isSolid ? mats.solidTruckMat : mats.ghostTruckMat;
          cabMesh.material = targetMat;
          chassisMesh.material = targetMat;
          cabMesh.castShadow = isSolid;
          chassisMesh.castShadow = isSolid;
          if (shellMesh) {
            const sOp = shellOpacity !== undefined ? shellOpacity : (showShell ? 1.0 : 0.0);
            shellMesh.visible = Boolean(showShell && sOp > 0.01);
            if (shellMesh.visible) {
              const fading = sOp < 0.995;
              if (mats.shellMat.transparent !== fading) {
                mats.shellMat.transparent = fading;
                mats.shellMat.depthWrite = !fading;
                mats.shellMat.needsUpdate = true;
              }
              mats.shellMat.opacity = sOp;
              shellMesh.castShadow = !fading;
            }
          }
        }
      };

      if (typeof rig.mountHQModel === 'function') {
        rig.mountHQModel(hqController);
      }
      if (typeof opts.onLoaded === 'function') {
        opts.onLoaded(hqController);
      }
      if (typeof root.wakeSceneRender === 'function') {
        root.wakeSceneRender(20);
      }
      return true;
    }).catch((err) => {
      console.warn('[3D-AICIVS] HQ GLB 加载回退至程序化模型:', err && err.message ? err.message : err);
      return false;
    });
  }

  return { DEFAULT_GLB_URL, loadTemplate, attachToRig };
});
