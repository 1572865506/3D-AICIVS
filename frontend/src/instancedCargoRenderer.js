/**
 * instancedCargoRenderer.js
 * 按 (SKU, Orientation) 分组的原生 6 面贴图 THREE.InstancedMesh 渲染器。
 * 保持 100% 原版 6 面全分辨率贴图（胶带、箭头、SKU 纹理零损失），将 ~9,800 Draw Calls 降至 ~90 次（降幅 >99%）。
 * 被谁调用：index.html（渲染、拾取、切片、SKU 筛选、装柜演示动画、人工编辑）。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.InstancedCargoRenderer = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  // 单位立方体 12 条棱 24 顶点（单次 Draw Call 合并选中/波次边框）
  const UNIT_EDGES = [
    -0.5,-0.5,-0.5, 0.5,-0.5,-0.5, 0.5,-0.5,-0.5, 0.5,0.5,-0.5, 0.5,0.5,-0.5,-0.5,0.5,-0.5, -0.5,0.5,-0.5,-0.5,-0.5,-0.5,
    -0.5,-0.5, 0.5, 0.5,-0.5, 0.5, 0.5,-0.5, 0.5, 0.5,0.5, 0.5, 0.5,0.5, 0.5,-0.5,0.5, 0.5, -0.5,0.5, 0.5,-0.5,-0.5, 0.5,
    -0.5,-0.5,-0.5,-0.5,-0.5, 0.5, 0.5,-0.5,-0.5, 0.5,-0.5, 0.5, 0.5,0.5,-0.5, 0.5,0.5, 0.5, -0.5,0.5,-0.5,-0.5,0.5, 0.5
  ];

  const isGhostMat = (mat) => {
    const m = Array.isArray(mat) ? mat[0] : mat;
    return Boolean(m && m.transparent && Number(m.opacity) < 0.99);
  };

  class InstancedCargoRenderer {
    constructor(THREE, opts) {
      this.THREE = THREE; this.opts = opts || {}; this.cargoGroup = null;
      this.groups = new Map(); this.proxies = [];
      this.hoverOutlineGroup = null; this.selectionOutline = null;
      this._dummy = new THREE.Object3D();
      this._zeroMat = new THREE.Matrix4().makeScale(0, 0, 0);
      this._v = new THREE.Vector3(); this._q = new THREE.Quaternion();
      this._box = new THREE.Box3(); this._mat = new THREE.Matrix4();
      this._batchDepth = 0;
    }

    /** 按 (SKU, Orientation) 分组构建原生 6 面贴图 THREE.InstancedMesh */
    build({ cargoGroup, items, geometryCache, materialCache, castShadow, receiveShadow }) {
      this.dispose();
      this.cargoGroup = cargoGroup;
      const THREE = this.THREE, buckets = new Map();
      items.forEach((item, index) => {
        const key = `${item.sku}::${item.orientation}`;
        if (!buckets.has(key)) {
          buckets.set(key, { key, sku: item.sku, orientation: item.orientation, baseSolidMats: item.baseSolidMats, baseGhostMats: item.baseGhostMats, entries: [] });
        }
        buckets.get(key).entries.push({ item, index });
      });

      this.proxies = new Array(items.length);
      buckets.forEach(b => {
        const count = b.entries.length;
        const geometry = geometryCache.get(b.orientation);
        const solidMats = materialCache.get(b.sku, b.orientation, b.baseSolidMats);
        const solidMesh = new THREE.InstancedMesh(geometry, solidMats, count);
        const entries = new Array(count);
        solidMesh.name = `inst_solid_${b.key}`;
        solidMesh.frustumCulled = false;
        solidMesh.castShadow = Boolean(castShadow);
        solidMesh.receiveShadow = Boolean(receiveShadow);
        solidMesh.userData = { isInstancedCargo: true, isGhostLayer: false, groupKey: b.key, sku: b.sku, orientation: b.orientation, instanceItems: entries };
        cargoGroup.add(solidMesh);

        const group = { key: b.key, sku: b.sku, orientation: b.orientation, geometry, solidMesh, ghostMesh: null, baseGhostMats: b.baseGhostMats, entries, dirtySolid: false, dirtyGhost: false };
        this.groups.set(b.key, group);
        b.entries.forEach(({ item, index }, instId) => {
          const proxy = this._makeProxy(item, index, group, instId, solidMats);
          entries[instId] = proxy;
          this.proxies[index] = proxy;
          this._writeMatrix(proxy, false);
        });
        solidMesh.instanceMatrix.needsUpdate = true;
      });
      this._initOutlines();
      return this.proxies;
    }

    _makeProxy(item, idx, group, instId, solidMats) {
      const self = this, THREE = this.THREE;
      let _vis = item.visible !== false, _ghost = Boolean(item.initialGhost);
      let _mat = _ghost ? (item.baseGhostMats || solidMats) : solidMats;
      let _cast = !_ghost && Boolean(group.solidMesh.castShadow), _recv = !_ghost && Boolean(group.solidMesh.receiveShadow);

      const proxy = {
        isObject3D: true, isInstancedProxy: true,
        name: item.name || item.objectId || `box_${idx}`,
        position: new THREE.Vector3(item.pos[0], item.pos[1], item.pos[2]),
        scale: new THREE.Vector3(item.scale[0], item.scale[1], item.scale[2]),
        rotation: new THREE.Euler(item.rot[0], item.rot[1], item.rot[2]),
        userData: Object.assign({}, item.userData, { _boxIndex: idx, _groupKey: group.key, _instanceId: instId, _isInstancedProxy: true }),
        get parent() { return self.cargoGroup; },
        get visible() { return _vis; },
        set visible(v) { const nv = Boolean(v); if (nv !== _vis) { _vis = nv; self._writeMatrix(proxy, self._batchDepth === 0); } },
        get material() { return _mat; },
        set material(v) { _mat = v; const ng = isGhostMat(v); if (ng !== _ghost) { _ghost = ng; self._writeMatrix(proxy, self._batchDepth === 0); } },
        get _isGhost() { return _ghost; },
        get castShadow() { return _cast; }, set castShadow(v) { _cast = Boolean(v); },
        get receiveShadow() { return _recv; }, set receiveShadow(v) { _recv = Boolean(v); },
        get matrixWorld() {
          self._q.setFromEuler(proxy.rotation);
          self._mat.compose(proxy.position, self._q, proxy.scale);
          if (self.cargoGroup) { self.cargoGroup.updateMatrixWorld(); self._mat.premultiply(self.cargoGroup.matrixWorld); }
          return self._mat;
        },
        // 兼容外部模块（如 issueAnnotator）直接对 window.boxMeshes 射线拾取
        raycast(raycaster, intersects) {
          if (!_vis) return;
          const hx = proxy.scale.x * 0.5, hy = proxy.scale.y * 0.5, hz = proxy.scale.z * 0.5;
          self._box.min.set(proxy.position.x - hx, proxy.position.y - hy, proxy.position.z - hz);
          self._box.max.set(proxy.position.x + hx, proxy.position.y + hy, proxy.position.z + hz);
          if (self.cargoGroup) { self.cargoGroup.updateMatrixWorld(); self._box.applyMatrix4(self.cargoGroup.matrixWorld); }
          const pt = raycaster.ray.intersectBox(self._box, new THREE.Vector3());
          if (pt) intersects.push({ distance: raycaster.ray.origin.distanceTo(pt), point: pt, object: proxy, face: null });
        }
      };
      return proxy;
    }

    _ensureGhost(group) {
      if (group.ghostMesh || !this.cargoGroup) return group.ghostMesh;
      const gm = new this.THREE.InstancedMesh(group.geometry, group.baseGhostMats || group.solidMesh.material, group.entries.length);
      gm.name = `inst_ghost_${group.key}`;
      gm.frustumCulled = false; gm.castShadow = false; gm.receiveShadow = false;
      gm.userData = { isInstancedCargo: true, isGhostLayer: true, groupKey: group.key, sku: group.sku, orientation: group.orientation, instanceItems: group.entries };
      for (let i = 0; i < group.entries.length; i++) gm.setMatrixAt(i, this._zeroMat);
      gm.instanceMatrix.needsUpdate = true;
      this.cargoGroup.add(gm);
      group.ghostMesh = gm;
      return gm;
    }

    _writeMatrix(proxy, immediate) {
      const g = this.groups.get(proxy.userData._groupKey);
      if (!g) return;
      const id = proxy.userData._instanceId;
      if (!proxy.visible) {
        g.solidMesh.setMatrixAt(id, this._zeroMat); g.dirtySolid = true;
        if (g.ghostMesh) { g.ghostMesh.setMatrixAt(id, this._zeroMat); g.dirtyGhost = true; }
      } else {
        this._dummy.position.copy(proxy.position);
        this._dummy.rotation.copy(proxy.rotation);
        this._dummy.scale.copy(proxy.scale);
        this._dummy.updateMatrix();
        if (proxy._isGhost) {
          const gm = this._ensureGhost(g);
          g.solidMesh.setMatrixAt(id, this._zeroMat); g.dirtySolid = true;
          if (gm) { gm.setMatrixAt(id, this._dummy.matrix); g.dirtyGhost = true; }
        } else {
          g.solidMesh.setMatrixAt(id, this._dummy.matrix); g.dirtySolid = true;
          if (g.ghostMesh) { g.ghostMesh.setMatrixAt(id, this._zeroMat); g.dirtyGhost = true; }
        }
      }
      if (immediate) this.flush();
    }

    beginBatch() { this._batchDepth += 1; }
    endBatch() { this._batchDepth = Math.max(0, this._batchDepth - 1); if (this._batchDepth === 0) this.flush(); }

    flush() {
      this.groups.forEach(g => {
        if (g.dirtySolid) { g.solidMesh.instanceMatrix.needsUpdate = true; g.dirtySolid = false; }
        if (g.ghostMesh && g.dirtyGhost) { g.ghostMesh.instanceMatrix.needsUpdate = true; g.dirtyGhost = false; }
        let hasSolid = false, hasGhost = false;
        for (let i = 0; i < g.entries.length; i++) {
          const p = g.entries[i];
          if (p && p.visible) { if (p._isGhost) hasGhost = true; else hasSolid = true; }
        }
        g.solidMesh.visible = hasSolid;
        if (g.ghostMesh) g.ghostMesh.visible = hasGhost;
      });
    }

    setBoxVisible(index, visible) { if (this.proxies[index]) this.proxies[index].visible = Boolean(visible); }
    updateBoxTransform(proxy) { if (proxy && proxy.isInstancedProxy) this._writeMatrix(proxy, false); }

    /** 批量同步可见性与变换（切片 / SKU 筛选 / 人工编辑） */
    syncVisibility(activeSet) {
      this.beginBatch();
      for (let i = 0; i < this.proxies.length; i++) {
        const p = this.proxies[i];
        if (!p) continue;
        if (activeSet && !activeSet.has(p)) p.visible = false;
        else this._writeMatrix(p, false);
      }
      this.endBatch();
    }
    syncAll(activeSet) { this.syncVisibility(activeSet); }

    setShadowState(cast, recv) {
      this.groups.forEach(g => { g.solidMesh.castShadow = Boolean(cast); g.solidMesh.receiveShadow = Boolean(recv); });
    }

    /** 切换牛皮纸/彩色模式时原地更新贴图材质，零重建 */
    refreshMaterials(skuReg, oriCache) {
      this.groups.forEach(g => {
        const set = skuReg.get(g.sku);
        if (!set) return;
        g.solidMesh.material = oriCache.get(g.sku, g.orientation, set.solidMats);
        g.baseGhostMats = set.ghostMats;
        if (g.ghostMesh) g.ghostMesh.material = set.ghostMats;
      });
    }

    getInstancedMeshes() {
      const out = [];
      this.groups.forEach(g => {
        if (g.solidMesh && g.solidMesh.visible) out.push(g.solidMesh);
        if (g.ghostMesh && g.ghostMesh.visible) out.push(g.ghostMesh);
      });
      return out;
    }

    /** 极速射线拾取：仅对 InstancedMesh 分组求交并映射回箱体元数据 */
    raycast(raycaster) {
      const targets = this.getInstancedMeshes();
      if (!targets.length) return [];
      const hits = raycaster.intersectObjects(targets, false), out = [];
      for (let i = 0; i < hits.length; i++) {
        const h = hits[i], items = h.object && h.object.userData && h.object.userData.instanceItems;
        const p = items && h.instanceId !== undefined ? items[h.instanceId] : null;
        if (!p || !p.visible || Boolean(h.object.userData.isGhostLayer) !== Boolean(p._isGhost)) continue;
        out.push({ distance: h.distance, point: h.point, face: h.face, instanceId: h.instanceId, object: p });
      }
      return out;
    }

    _initOutlines() {
      const THREE = this.THREE, o = this.opts;
      if (!this.cargoGroup) return;
      if (o.unitBoxEdgesGeoInner && o.unitBoxEdgesGeoOuter && o.hoverSingleOutlineMaterial) {
        const g = new THREE.Group(); g.name = 'sharedHoverOutline'; g.visible = false;
        g.add(new THREE.LineSegments(o.unitBoxEdgesGeoInner, o.hoverSingleOutlineMaterial));
        g.add(new THREE.LineSegments(o.unitBoxEdgesGeoOuter, o.hoverSingleOutlineMaterial));
        this.cargoGroup.add(g); this.hoverOutlineGroup = g;
      }
      if (o.highlightOutlineMaterial) {
        const geo = new THREE.BufferGeometry();
        geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(0), 3));
        const lines = new THREE.LineSegments(geo, o.highlightOutlineMaterial);
        lines.name = 'sharedSelectionOutlines'; lines.frustumCulled = false; lines.visible = false;
        this.cargoGroup.add(lines); this.selectionOutline = lines;
      }
    }

    /** 将单个共享悬停高亮边框精准套在命中箱体上 */
    setHoverOutline(proxy) {
      if (!this.hoverOutlineGroup) return;
      if (!proxy || !proxy.visible) { this.hoverOutlineGroup.visible = false; return; }
      this.hoverOutlineGroup.position.copy(proxy.position);
      this.hoverOutlineGroup.rotation.copy(proxy.rotation);
      this.hoverOutlineGroup.scale.copy(proxy.scale);
      this.hoverOutlineGroup.visible = true;
    }

    /** 单次 Draw Call 渲染所有选中/波次高亮箱体边框 */
    setSelectionOutlines(proxies) {
      if (!this.selectionOutline) return;
      const list = (proxies || []).filter(p => p && p.visible);
      if (!list.length) { this.selectionOutline.visible = false; return; }
      const pos = new Float32Array(list.length * 72), v = this._v, q = this._q;
      let ptr = 0;
      for (let i = 0; i < list.length; i++) {
        const p = list[i]; q.setFromEuler(p.rotation);
        const sx = p.scale.x * 1.008, sy = p.scale.y * 1.008, sz = p.scale.z * 1.008;
        for (let e = 0; e < 72; e += 3) {
          v.set(UNIT_EDGES[e] * sx, UNIT_EDGES[e + 1] * sy, UNIT_EDGES[e + 2] * sz).applyQuaternion(q).add(p.position);
          pos[ptr++] = v.x; pos[ptr++] = v.y; pos[ptr++] = v.z;
        }
      }
      this.selectionOutline.geometry.setAttribute('position', new this.THREE.BufferAttribute(pos, 3));
      this.selectionOutline.geometry.computeBoundingSphere();
      this.selectionOutline.visible = true;
    }

    getStats() {
      const totalBoxes = this.proxies.length, groupCount = this.groups.size;
      const drawCallsPerFrame = groupCount * 6, legacyDrawCalls = totalBoxes * 6;
      const reductionPct = legacyDrawCalls > 0 ? Number((((legacyDrawCalls - drawCallsPerFrame) / legacyDrawCalls) * 100).toFixed(2)) : 0;
      return { totalBoxes, groupCount, drawCallsPerFrame, legacyDrawCalls, reductionPct };
    }

    dispose() {
      this.groups.forEach(g => {
        if (g.solidMesh && g.solidMesh.parent) g.solidMesh.parent.remove(g.solidMesh);
        if (g.ghostMesh && g.ghostMesh.parent) g.ghostMesh.parent.remove(g.ghostMesh);
      });
      this.groups.clear();
      if (this.hoverOutlineGroup && this.hoverOutlineGroup.parent) this.hoverOutlineGroup.parent.remove(this.hoverOutlineGroup);
      if (this.selectionOutline) {
        if (this.selectionOutline.parent) this.selectionOutline.parent.remove(this.selectionOutline);
        if (this.selectionOutline.geometry) this.selectionOutline.geometry.dispose();
      }
      this.hoverOutlineGroup = null; this.selectionOutline = null;
      this.proxies = []; this.cargoGroup = null;
    }

    /** 轻量非破坏高亮：仅切换实例固/幽灵材质并绘制选中边框，不重建几何体与材质 */
    highlightBoxes(matchFn) {
      if (typeof matchFn !== 'function' || !this.proxies.length) {
        this.clearHighlight();
        return [];
      }
      if (!this._highlightSaved) {
        this._highlightSaved = new Map();
        for (let i = 0; i < this.proxies.length; i++) {
          const p = this.proxies[i];
          if (p) this._highlightSaved.set(p, p.material);
        }
      }
      const matched = [];
      this.beginBatch();
      for (let i = 0; i < this.proxies.length; i++) {
        const p = this.proxies[i];
        if (!p || !p.visible) continue;
        const g = this.groups.get(p.userData._groupKey);
        const skuMats = p.userData && p.userData.skuMaterials;
        const solid = (skuMats && skuMats.solidMats) || (g && g.solidMesh && g.solidMesh.material) || p.material;
        const ghost = (skuMats && skuMats.ghostMats) || (g && g.baseGhostMats) || p.material;
        if (matchFn(p)) {
          p.material = solid;
          matched.push(p);
        } else {
          p.material = ghost;
        }
      }
      this.endBatch();
      this.setSelectionOutlines(matched);
      return matched;
    }

    /** 恢复高亮前的原始材质并清除选中边框 */
    clearHighlight() {
      if (this._highlightSaved) {
        this.beginBatch();
        this._highlightSaved.forEach((mat, p) => {
          if (p) p.material = mat;
        });
        this._highlightSaved = null;
        this.endBatch();
      }
      this.setSelectionOutlines([]);
    }
  }

  return InstancedCargoRenderer;
});
