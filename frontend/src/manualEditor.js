/**
 * manualEditor.js — P2 最小人工编辑模式
 *
 * 能力：选中 3D 箱子 → 沿 X/Y/Z 微调 → 保存时走独立验证器 + 记录 edit_event；
 * 支持锁定事件；旋转/交换留给下一迭代。
 */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.manualEditor = api;
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const state = {
    active: false,
    selected: null,
    before: null,
    step: 0.05,
    action: 'move',
    swapSource: null,
    swapInfo: null,
    deleteInfo: null,
    addInfo: null,
    suggestions: [],
    dirty: false,
    saving: false,
  };

  function toast(msg, type) {
    if (root.showToast) root.showToast(msg, type || 'info');
  }

  function panel() {
    return root.document && root.document.getElementById('manual-edit-panel');
  }

  function toggle(force) {
    state.active = force === undefined ? !state.active : Boolean(force);
    const p = panel();
    if (p) p.style.display = state.active ? 'block' : 'none';
    const btn = root.document && root.document.getElementById('btn-manual-edit');
    if (btn) btn.classList.toggle('active', state.active);
    if (!state.active) cancel();
    toast(state.active ? '✏️ 人工编辑已开启：点击 3D 箱体选择' : '人工编辑已关闭', 'info');
    return state.active;
  }

  function isActive() { return state.active; }

  function poseOf(mesh) {
    const u = (mesh && mesh.userData) || {};
    return {
      x: Number(u.rawX || 0), y: Number(u.rawY || 0), z: Number(u.rawZ || 0),
      dx: Number(u.rawW || 0), dy: Number(u.rawD || 0), dz: Number(u.rawH || 0),
      orientation: u.orientation || 'UPRIGHT_NORMAL',
    };
  }

  function selectMesh(mesh) {
    if (!mesh) return;
    if (state.addInfo && state.addInfo.mesh !== mesh) { restoreAdd(); state.dirty = false; }
    if (state.swapInfo) { restoreSwap(); state.dirty = false; }
    if (state.swapSource && state.swapSource !== mesh) {
      const src = state.swapSource, dst = mesh;
      const beforeSrc = poseOf(src), beforeDst = poseOf(dst);
      const pSrc = poseOf(src), pDst = poseOf(dst);
      applyPose(src, { ...pSrc, x: pDst.x, y: pDst.y, z: pDst.z });
      applyPose(dst, { ...pDst, x: pSrc.x, y: pSrc.y, z: pSrc.z });
      state.swapInfo = { source: src, target: dst, beforeSource: beforeSrc, beforeTarget: beforeDst };
      state.selected = src;
      state.before = beforeSrc;
      state.action = 'swap';
      state.dirty = true;
      state.swapSource = null;
      state.suggestions = [];
      render();
      toast('已交换两个箱子的位置，保存时校验', 'info');
      return;
    }
    if (state.selected && state.selected !== mesh) restore(state.selected, state.before);
    state.selected = mesh;
    state.before = poseOf(mesh);
    state.action = 'move';
    state.swapInfo = null;
    state.dirty = false;
    state.suggestions = [];
    render();
    toast(`已选中 ${mesh.userData.sku || 'SKU'}，可微调后保存`, 'info');
  }

  function markSwapSource() {
    if (!state.selected) { toast('请先点击一个 3D 箱体', 'warning'); return; }
    state.swapSource = state.selected;
    toast('已设为交换源，再点击另一个箱子完成交换', 'info');
    render();
  }

  function restoreSwap() {
    if (!state.swapInfo) return;
    const info = state.swapInfo;
    applyPose(info.source, info.beforeSource);
    applyPose(info.target, info.beforeTarget);
    state.swapInfo = null;
    state.swapSource = null;
  }

  function nudge(axis, sign) {
    if (!state.selected) { toast('请先点击一个 3D 箱体', 'warning'); return; }
    const delta = state.step * (sign >= 0 ? 1 : -1);
    const mesh = state.selected;
    if (axis === 'x') { mesh.position.x -= delta; mesh.userData.rawX += delta; }
    if (axis === 'y') { mesh.position.z += delta; mesh.userData.rawY += delta; }
    if (axis === 'z') { mesh.position.y += delta; mesh.userData.rawZ += delta; }
    state.dirty = true;
    render();
  }

  function setStep(value) {
    const v = Number(value);
    state.step = Number.isFinite(v) && v > 0 ? v : 0.05;
  }

  function applyPose(mesh, pose) {
    if (!mesh || !pose) return;
    const u = mesh.userData || {};
    u.rawX = Number(pose.x || 0);
    u.rawY = Number(pose.y || 0);
    u.rawZ = Number(pose.z || 0);
    u.rawW = Number(pose.dx || 0);
    u.rawD = Number(pose.dy || 0);
    u.rawH = Number(pose.dz || 0);
    u.orientation = pose.orientation || u.orientation || 'UPRIGHT_NORMAL';
    const dims = containerPayload().usable;
    mesh.scale.set(
      Math.max(0.001, u.rawW - 0.003),
      Math.max(0.001, u.rawH - 0.003),
      Math.max(0.001, u.rawD - 0.003)
    );
    mesh.position.set(
      dims.L / 2 - (u.rawX + u.rawW / 2),
      -dims.H / 2 + (u.rawZ + u.rawH / 2),
      -dims.W / 2 + (u.rawY + u.rawD / 2)
    );
  }

  function rotate() {
    if (!state.selected) { toast('请先点击一个 3D 箱体', 'warning'); return; }
    const p = poseOf(state.selected);
    const next = {
      ...p,
      dx: p.dy,
      dy: p.dx,
      orientation: p.orientation.includes('ROTATED')
        ? p.orientation.replace('_ROTATED', '_NORMAL')
        : p.orientation.replace('_NORMAL', '_ROTATED'),
    };
    applyPose(state.selected, next);
    state.action = 'rotate';
    state.dirty = true;
    render();
    toast('已旋转 90°，保存时校验', 'info');
  }

  function restore(mesh, pose) {
    if (!mesh || !pose) return;
    applyPose(mesh, pose);
  }

  function deleteSelected() {
    if (!state.selected) { toast('请先点击一个 3D 箱体', 'warning'); return; }
    const mesh = state.selected;
    const parent = mesh.parent;
    const arr = root.boxMeshes || [];
    const index = arr.indexOf(mesh);
    state.deleteInfo = { mesh, parent, index, before: poseOf(mesh) };
    if (parent) parent.remove(mesh);
    if (index >= 0) arr.splice(index, 1);
    state.selected = null;
    state.action = 'delete';
    state.dirty = true;
    state.suggestions = [];
    render();
    toast('已移除选中箱，保存时确认并记录', 'info');
  }

  function restoreDelete() {
    if (!state.deleteInfo) return;
    const info = state.deleteInfo;
    if (info.parent) info.parent.add(info.mesh);
    const arr = root.boxMeshes || [];
    if (info.index >= 0 && arr.indexOf(info.mesh) < 0) arr.splice(info.index, 0, info.mesh);
    applyPose(info.mesh, info.before);
    state.deleteInfo = null;
  }

  function addSelectedSkuAt(startPose) {
    const start = startPose || {};
    const select = root.document && root.document.getElementById('manual-edit-add-sku');
    const skuId = select ? select.value : '';
    const manifest = (root.OrderPlanningBridge && root.OrderPlanningBridge.getManifest)
      ? root.OrderPlanningBridge.getManifest() : (root.activeManifest || []);
    const item = manifest.find(it => String(it.sku || it.skuId || it.id) === skuId);
    if (!item) { toast('没有可新增的 SKU', 'warning'); return; }
    const THREE = root.THREE;
    if (!THREE || !root.cargoGroup) { toast('3D 场景尚未就绪', 'warning'); return; }
    const color = item.color || '#94a3b8';
    const mesh = new THREE.Mesh(
      new THREE.BoxGeometry(1, 1, 1),
      new THREE.MeshStandardMaterial({ color, roughness: 0.7, metalness: 0.05 })
    );
    mesh.name = 'manual_add_' + Date.now();
    mesh.userData = {
      sku: skuId, name: item.name || skuId, weight: String(item.weight || 0) + ' kg',
      objectId: mesh.name, isCargoBox: true,
      rawX: 0, rawY: 0, rawZ: 0, rawW: 0, rawD: 0, rawH: 0,
      orientation: 'UPRIGHT_NORMAL', manualAdded: true,
    };
    applyPose(mesh, {
      x: Number(start.x || 0), y: Number(start.y || 0), z: Number(start.z || 0),
      dx: Number(item.w || item.length || 0.1),
      dy: Number(item.d || item.depth || item.width || 0.1),
      dz: Number(item.h || item.height || 0.1),
      orientation: 'UPRIGHT_NORMAL',
    });
    root.cargoGroup.add(mesh);
    (root.boxMeshes || []).push(mesh);
    state.selected = mesh;
    state.before = poseOf(mesh);
    state.addInfo = { mesh };
    state.action = 'add';
    state.dirty = true;
    state.suggestions = [];
    render();
    toast('已新增 ' + skuId + '，请微调位置后保存校验', 'info');
  }

  function addSelectedSku() {
    addSelectedSkuAt(null);
  }

  function restoreAdd() {
    if (!state.addInfo) return;
    const mesh = state.addInfo.mesh;
    if (mesh.parent) mesh.parent.remove(mesh);
    const arr = root.boxMeshes || [];
    const i = arr.indexOf(mesh);
    if (i >= 0) arr.splice(i, 1);
    state.addInfo = null;
  }

  function refreshAddOptions() {
    const select = root.document && root.document.getElementById('manual-edit-add-sku');
    if (!select) return;
    const manifest = (root.OrderPlanningBridge && root.OrderPlanningBridge.getManifest)
      ? root.OrderPlanningBridge.getManifest() : [];
    const counts = {};
    (root.boxMeshes || []).forEach(m => {
      const s = m.userData && m.userData.sku;
      if (s) counts[s] = (counts[s] || 0) + 1;
    });
    const current = select.value;
    const options = manifest
      .filter(it => Number(it.quantity || it.qty || 0) > (counts[String(it.sku || it.skuId || it.id)] || 0))
      .map(it => {
        const sku = String(it.sku || it.skuId || it.id);
        return `<option value="${sku.replace(/"/g, '&quot;')}">${sku}（剩余 ${Number(it.quantity || 0) - (counts[sku] || 0)}）</option>`;
      });
    select.innerHTML = options.length ? options.join('') : '<option value="">无剩余 SKU</option>';
    if (current && options.some(o => o.indexOf('value="' + current + '"') >= 0)) select.value = current;
  }

  function cancel() {
    if (state.swapInfo) restoreSwap();
    else if (state.selected && state.before) restore(state.selected, state.before);
    if (state.deleteInfo) restoreDelete();
    if (state.addInfo) restoreAdd();
    state.selected = null;
    state.before = null;
    state.action = 'move';
    state.dirty = false;
    render();
  }

  function manifestPayload() {
    const manifest = (root.OrderPlanningBridge && root.OrderPlanningBridge.getManifest)
      ? root.OrderPlanningBridge.getManifest()
      : (root.activeManifest || []);
    return manifest.map(item => ({
      sku: item.sku || item.skuId || item.id,
      name: item.name || item.sku || '',
      w: Number(item.w || item.length || 0),
      d: Number(item.d || item.depth || item.width || 0),
      h: Number(item.h || item.height || 0),
      weight: Number(item.weight || item.weightKg || 0),
      quantity: Number(item.quantity || item.qty || 0),
      requirement: item.requirement || '',
    }));
  }

  function containerPayload() {
    const spec = (root.OrderPlanningBridge && root.OrderPlanningBridge.getSpec)
      ? (root.OrderPlanningBridge.getSpec() || {})
      : (root.currentSpec || {});
    return {
      code: spec.code || '40HQ',
      usable: { L: spec.intL || 12.032, W: spec.intW || 2.352, H: spec.intH || 2.698 },
      maxPayloadKg: (spec.maxPayloadTons || 26.5) * 1000,
    };
  }

  function placementsPayload() {
    const boxes = (root.boxMeshes || []).filter(b => b && b.userData && b.userData.isCargoBox);
    return boxes.map((mesh, i) => {
      const p = poseOf(mesh);
      return {
        placement_id: mesh.userData.objectId || `p_${i}`,
        sku_id: mesh.userData.sku || '',
        x: p.x, y: p.y, z: p.z, dx: p.dx, dy: p.dy, dz: p.dz,
        weight_kg: parseFloat(String(mesh.userData.weight || '0')) || 0,
        orientation: p.orientation,
      };
    });
  }

  async function save(action) {
    if (!state.selected && !state.deleteInfo) { toast('请先点击一个 3D 箱体', 'warning'); return; }
    if (state.saving) return;
    state.saving = true;
    render();
    const planId = (root.lastLoadingResult && (root.lastLoadingResult.solutionId || root.lastLoadingResult.id))
      || (root.activeLoadingJobId || '');
    const target = state.selected || (state.deleteInfo && state.deleteInfo.mesh);
    const after = state.deleteInfo ? null : poseOf(target);
    const cargo = manifestPayload();
    const totalQty = cargo.reduce((n, c) => n + Number(c.quantity || 0), 0);
    const totalCbm = cargo.reduce((n, c) => n + Number(c.w) * Number(c.d) * Number(c.h) * Number(c.quantity || 0), 0);
    const body = {
      planId,
      action: action || (state.dirty ? state.action : 'lock'),
      context: {
        manifestSkuCount: cargo.length,
        manifestTotalQty: totalQty,
        manifestTotalCbm: Math.round(totalCbm * 1000) / 1000,
        selectedSku: (target && target.userData.sku) || '',
        swapWithBoxId: state.swapInfo ? (state.swapInfo.target.userData.objectId || '') : '',
        otherBefore: state.swapInfo ? state.swapInfo.beforeTarget : null,
        otherAfter: state.swapInfo ? poseOf(state.swapInfo.target) : null,
        container: containerPayload(),
      },
      skuId: (target && target.userData.sku) || '',
      boxId: (target && target.userData.objectId) || '',
      swapWithBoxId: state.swapInfo ? (state.swapInfo.target.userData.objectId || '') : '',
      otherBefore: state.swapInfo ? state.swapInfo.beforeTarget : null,
      otherAfter: state.swapInfo ? poseOf(state.swapInfo.target) : null,
      before: state.deleteInfo ? state.deleteInfo.before : state.before,
      after,
      reason: (root.document.getElementById('manual-edit-reason') || {}).value || '',
      operator: 'manual-editor',
      container: containerPayload(),
      cargo,
      placements: placementsPayload(),
    };
    try {
      const res = await root.fetch('/api/v1/feedback/edits', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok && data.accepted) {
        state.before = state.selected ? poseOf(state.selected) : null;
        state.action = 'move';
        state.swapInfo = null;
        state.deleteInfo = null;
        state.addInfo = null;
        state.dirty = false;
        toast('✅ 人工编辑已通过验证并记录', 'success');
      } else {
        if (state.swapInfo) restoreSwap();
        else if (state.deleteInfo) restoreDelete();
        else if (state.addInfo) restoreAdd();
        else restore(state.selected, state.before);
        const msg = data.validation && data.validation.violations && data.validation.violations[0]
          ? data.validation.violations[0].message : '编辑未通过验证';
        toast('❌ ' + msg, 'error');
      }
    } catch (err) {
      if (state.swapInfo) restoreSwap();
      else if (state.deleteInfo) restoreDelete();
      else if (state.addInfo) restoreAdd();
      else restore(state.selected, state.before);
      toast('❌ 编辑保存失败：' + (err.message || err), 'error');
    } finally {
      state.saving = false;
      render();
    }
  }

  async function finishSession() {
    const planId = (root.lastLoadingResult && (root.lastLoadingResult.solutionId || root.lastLoadingResult.id))
      || (root.activeLoadingJobId || '');
    const result = root.lastLoadingResult || {};
    const metrics = result.metrics || {};
    const initialUtil = metrics.utilization_pct ?? result.utilization ?? null;
    const initialGate = (metrics.delivery_gate && metrics.delivery_gate.verdict)
      || metrics.gateVerdict || result.gateVerdict || null;
    const qa = metrics.geometry_qa || {};
    const cav = qa.cavities || {};
    const cavCat = cav.category_volume_m3 || {};
    const body = {
      planId,
      operator: 'manual-editor',
      initialUtilization: initialUtil,
      initialGateVerdict: initialGate,
      initialCavityTotal: Number(cav.total_volume_m3 || 0),
      initialCavityAbandoned: Number(cavCat.STRATEGY_ABANDONED || 0),
      container: containerPayload(),
      cargo: manifestPayload(),
      placements: placementsPayload(),
    };
    try {
      const res = await root.fetch('/api/v1/feedback/edit-session', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        toast('✅ 编辑会话已记录：最终利用率 ' +
          (data.validation && data.validation.utilizationPct) + '% / ' +
          (data.validation && data.validation.gateVerdict), 'success');
      } else {
        toast('编辑会话已记录（最终布局未通过验证）', 'warning');
      }
    } catch (err) {
      toast('编辑会话记录失败：' + (err.message || err), 'error');
    }
  }

  async function suggest() {
    if (!state.selected) { toast('请先点击一个 3D 箱体', 'warning'); return; }
    const boxId = state.selected.userData.objectId || '';
    const body = {
      container: containerPayload(), cargo: manifestPayload(),
      placements: placementsPayload(), boxId, step: state.step,
    };
    try {
      const res = await root.fetch('/api/v1/feedback/suggest-edits', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      state.suggestions = (data.suggestions || []);
      renderSuggestions();
      toast(`已生成 ${state.suggestions.length} 条合法建议`, 'info');
    } catch (err) {
      toast('建议生成失败：' + (err.message || err), 'error');
    }
  }

  function renderSuggestions() {
    const box = root.document && root.document.getElementById('manual-edit-suggestions');
    if (!box) return;
    if (!state.suggestions || !state.suggestions.length) {
      box.innerHTML = '<span class="me-muted">暂无建议（先选中箱子并点“建议”）</span>';
      return;
    }
    box.innerHTML = state.suggestions.map((s, i) => {
      const p = s.pose || {};
      const label = String(s.label || s.action || '');
      return `<button type="button" class="ui-btn ui-btn--secondary ui-btn--sm me-sug-btn" data-sug="${i}">${label}</button>`;
    }).join('');
    box.querySelectorAll('[data-sug]').forEach(btn => {
      btn.onclick = () => {
        const s = state.suggestions[Number(btn.getAttribute('data-sug'))];
        if (s && s.pose) {
          applyPose(state.selected, s.pose);
          state.action = s.action || 'move';
          state.dirty = true;
          render();
          toast('已应用建议，保存时校验', 'info');
        }
      };
    });
  }

  function render() {
    refreshAddOptions();
    const p = panel();
    if (!p) return;
    const info = p.querySelector('#manual-edit-info');
    if (info) {
      if (!state.selected && state.deleteInfo) {
        info.innerHTML = '<span class="me-danger">已移除：' +
          (state.deleteInfo.mesh.userData.sku || '') + '</span><br>点击“保存并校验”确认删除';
      } else if (!state.selected) {
        info.textContent = '点击 3D 箱体选择一个货物';
      } else {
        const pose = poseOf(state.selected);
        const swap = state.swapInfo ? '<br><span class="me-success">已交换：' +
          (state.swapInfo.target.userData.sku || '') + '</span>' : '';
        info.innerHTML = `<strong>${pose.orientation}</strong><br>` +
          `X ${pose.x.toFixed(3)} · Y ${pose.y.toFixed(3)} · Z ${pose.z.toFixed(3)}<br>` +
          `尺寸 ${pose.dx.toFixed(3)} × ${pose.dy.toFixed(3)} × ${pose.dz.toFixed(3)} m` + swap;
      }
    }
    const applyBtn = p.querySelector('#manual-edit-save');
    if (applyBtn) applyBtn.disabled = state.saving || !state.selected;
  }

  return {
    init: render, toggle, isActive, selectMesh, markSwapSource, nudge, rotate, suggest,
    deleteSelected, addSelectedSku, addSelectedSkuAt, finishSession, cancel, save,
    setStep, render,
    getState: () => ({ ...state, before: state.before ? { ...state.before } : null }),
  };
});
