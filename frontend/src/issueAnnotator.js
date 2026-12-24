/**
 * issueAnnotator.js
 * 3D-AICIVS 3D 问题点勘误标注台（Issue Pin & Errata Reporter）
 *
 * 职责：
 * - 在 3D 装柜视图中直接点击箱体或空腔空间插入带编号的 3D 图钉（#1, #2, ...）
 * - 自动换算精确求解器坐标系 (x, y, z)、所在区域（头区/主区/门区）与箱体 SKU/尺寸/层信息
 * - 支持逐点分类、备注、点击聚焦镜头、3D 图钉开关与 localStorage 本地持久化
 * - 一键复制结构化 Markdown 勘误报告（可直接粘给 AI 定位算法问题）、导出带编号 3D 截图 PNG、下载 JSON
 */
(function (root) {
  'use strict';

  const STORAGE_KEY = 'aicivs_issue_pins_v1';
  const ISSUE_TYPES = [
    { id: 'CAVITY', label: '空腔浪费', color: '#ea580c' },
    { id: 'DOOR', label: '门区异常', color: '#dc2626' },
    { id: 'UNSTABLE', label: '悬空/不稳', color: '#b91c1c' },
    { id: 'ORIENTATION', label: '朝向/堆叠不当', color: '#7c3aed' },
    { id: 'COLLISION', label: '碰撞/穿模', color: '#be123c' },
    { id: 'UNPLACED', label: '刚性漏装', color: '#d97706' },
    { id: 'OTHER', label: '其他问题', color: '#0f766e' },
  ];

  const state = {
    open: false,
    picking: true,
    targetMode: 'auto', // 'auto' (箱体优先，未命中则落空腔) | 'void' (强制落空腔平面)
    voidPlaneZ: 0.0, // 求解器高度 Z (m)，默认地面 0m
    pins: [],
    nextId: 1,
    summaryNote: '',
  };

  let markerGroup = null;
  let panelEl = null;
  let styleInjected = false;

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const round3 = (v) => Math.round(Number(v || 0) * 1000) / 1000;
  const getTypeMeta = (typeId) => ISSUE_TYPES.find(t => t.id === typeId) || ISSUE_TYPES[0];
  const getZoneLabel = (x, L) => (x >= L - 1.2 ? '门区' : (x <= 1.2 ? '头区' : '主区'));

  function getSpecDims() {
    const spec = root.currentSpec || {};
    return {
      L: Number(spec.intL || spec.extL || 12.029),
      W: Number(spec.intW || spec.extW || 2.330),
      H: Number(spec.intH || spec.extH || 2.655),
      floorY: Number(spec.floorThickness || 0.16),
      code: spec.code || '40HQ',
    };
  }

  function worldToSolver(worldPt) {
    const { L, W, H, floorY } = getSpecDims();
    return {
      x: round3(clamp(L / 2 - worldPt.x, 0, L)),
      y: round3(clamp(worldPt.z + W / 2, 0, W)),
      z: round3(clamp(worldPt.y - floorY, 0, H)),
    };
  }

  function saveState() {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify({ nextId: state.nextId, pins: state.pins, summaryNote: state.summaryNote })); } catch (_) {}
  }

  function loadState() {
    try {
      const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
      if (parsed && Array.isArray(parsed.pins)) {
        state.pins = parsed.pins;
        state.nextId = Number(parsed.nextId || (state.pins.length + 1));
        state.summaryNote = String(parsed.summaryNote || '');
      }
    } catch (_) {}
  }

  function makeBadgeSprite(num, colorHex) {
    const THREE = root.THREE;
    const canvas = document.createElement('canvas');
    canvas.width = 128; canvas.height = 128;
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, 128, 128);
    ctx.beginPath(); ctx.arc(64, 58, 44, 0, Math.PI * 2);
    ctx.fillStyle = colorHex || '#dc2626'; ctx.fill();
    ctx.lineWidth = 7; ctx.strokeStyle = '#ffffff'; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(48, 96); ctx.lineTo(80, 96); ctx.lineTo(64, 122); ctx.closePath();
    ctx.fillStyle = colorHex || '#dc2626'; ctx.fill();
    ctx.fillStyle = '#ffffff'; ctx.font = 'bold 46px -apple-system, BlinkMacSystemFont, sans-serif';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillText('#' + num, 64, 59);
    const tex = new THREE.CanvasTexture(canvas);
    tex.needsUpdate = true;
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false, depthWrite: false, transparent: true }));
    sprite.center.set(0.5, 0);
    sprite.scale.set(0.46, 0.46, 1);
    sprite.renderOrder = 9999;
    return sprite;
  }

  function ensureMarkerGroup() {
    const THREE = root.THREE;
    if (!root.scene || !THREE) return null;
    if (!markerGroup) {
      markerGroup = new THREE.Group();
      markerGroup.name = 'issue_annotator_pins';
      root.scene.add(markerGroup);
    }
    return markerGroup;
  }

  function rebuildMarkers() {
    const grp = ensureMarkerGroup();
    const THREE = root.THREE;
    if (!grp || !THREE) return;
    while (grp.children.length > 0) {
      const child = grp.children.pop();
      if (child.material && child.material.map) child.material.map.dispose();
      if (child.material) child.material.dispose();
      if (child.geometry) child.geometry.dispose();
    }
    state.pins.forEach((pin, idx) => {
      const num = idx + 1;
      const meta = getTypeMeta(pin.type);
      const wp = pin.worldPos;
      if (!wp) return;
      const sprite = makeBadgeSprite(num, meta.color);
      sprite.position.set(wp.x, wp.y, wp.z);
      sprite.userData.pinId = pin.id;
      if (draggingPin && draggingPin.id === pin.id) sprite.scale.set(0.58, 0.58, 1);
      grp.add(sprite);

      const dot = new THREE.Mesh(
        new THREE.SphereGeometry(0.05, 14, 14),
        new THREE.MeshBasicMaterial({ color: meta.color, depthTest: true })
      );
      dot.position.set(wp.x, wp.y, wp.z);
      dot.userData.pinId = pin.id;
      dot.renderOrder = 9998;
      grp.add(dot);
    });
    if (root.renderer && root.scene && root.camera) {
      root.renderer.render(root.scene, root.camera);
    }
  }

  function updateToolbarBadge() {
    const badge = document.getElementById('issue-pin-badge');
    const btn = document.getElementById('btn-issue-annotator');
    if (badge) {
      badge.textContent = String(state.pins.length);
      badge.style.display = state.pins.length > 0 ? 'inline-flex' : 'none';
    }
    if (btn) btn.classList.toggle('active', state.open);
  }

  function getContextSnapshot() {
    const dims = getSpecDims();
    const res = root.lastLoadingResult || {};
    const metrics = res.metrics || {};
    const prov = metrics.algorithm_provenance || {};
    const cav = metrics.cavity_analysis || metrics.cavity || {};
    const cats = cav.exclusion_category_volumes || cav.categories || {};
    return {
      timestamp: new Date().toISOString(),
      container: { code: dims.code, L: dims.L, W: dims.W, H: dims.H },
      provenance: {
        solver: prov.solver || 'UnifiedSolver',
        profile: prov.profile || res.solverProfile || 'STRICT_A',
        doorOpenStability: prov.doorOpenStability ?? null,
        timeBudgetSec: prov.timeBudgetSec ?? null,
      },
      metrics: {
        placedCount: res.placedCount ?? metrics.placed_count ?? (root.boxMeshes ? root.boxMeshes.length : null),
        utilizationPct: metrics.utilization_pct ?? res.utilization ?? null,
        rigidRatioPct: metrics.rigid_ratio_pct ?? null,
        gateVerdict: res.gateVerdict || (res.delivery_gate && res.delivery_gate.verdict) || null,
        cavityTotalM3: cav.total_cavity_volume ?? cav.total ?? null,
        cavityAbandonedM3: cats.STRATEGY_ABANDONED ?? null,
        cavityMaxM3: cav.largest_cavity_volume ?? cav.largest ?? null,
      },
      cameraMode: root.camera && root.camera.isOrthographicCamera ? 'ortho' : 'perspective',
    };
  }

  function buildMarkdownReport() {
    const snap = getContextSnapshot();
    const m = snap.metrics;
    const p = snap.provenance;
    const c = snap.container;
    const lines = [
      `## 3D 装柜结果勘误反馈（共 ${state.pins.length} 个问题点）`,
      `- **环境配置**：\`${c.code}\` (${c.L}×${c.W}×${c.H}m) | \`${p.solver}/${p.profile}\` | \`doorOpenStability=${p.doorOpenStability}\` | \`budget=${p.timeBudgetSec ?? '—'}s\``,
      `- **当前指标**：放置 \`${m.placedCount ?? '—'}\` | 利用率 \`${m.utilizationPct ?? '—'}%\` | 刚性 \`${m.rigidRatioPct ?? '—'}%\` | 空腔 \`${m.cavityTotalM3 ?? '—'}m³\` (abandoned \`${m.cavityAbandonedM3 ?? '—'}m³\`) | Gate \`${m.gateVerdict ?? '—'}\``,
    ];
    if (state.summaryNote.trim()) {
      lines.push(`- **总体意见**：${state.summaryNote.trim()}`);
    }
    lines.push('', '### 标注问题点明细');
    if (state.pins.length === 0) {
      lines.push('（尚未标注具体问题点）');
    } else {
      state.pins.forEach((pin, idx) => {
        const meta = getTypeMeta(pin.type);
        const target = pin.kind === 'box'
          ? `箱体 \`${pin.sku}\`${pin.dims ? ` (${pin.dims})` : ''}${pin.wall != null ? ` W${pin.wall}/L${pin.layer ?? '-'}` : ''}`
          : `空腔/空间点`;
        const s = pin.solverPos;
        const note = pin.note && pin.note.trim() ? pin.note.trim() : '（未填备注）';
        lines.push(`${idx + 1}. **[#${idx + 1} ${meta.label}]** ${pin.zone} | ${target} | 坐标 \`x=${s.x}m, y=${s.y}m, z=${s.z}m\` — ${note}`);
      });
    }
    return lines.join('\n');
  }

  function focusPin(pinId) {
    const pin = state.pins.find(p => p.id === pinId);
    if (!pin || !pin.worldPos || !root.camera || !root.controls) return;
    const THREE = root.THREE;
    const target = new THREE.Vector3(pin.worldPos.x, pin.worldPos.y, pin.worldPos.z);
    const offset = root.camera.position.clone().sub(root.controls.target);
    root.controls.target.copy(target);
    root.camera.position.copy(target.clone().add(offset));
    root.controls.update();
    if (root.renderer && root.scene) root.renderer.render(root.scene, root.camera);
  }

  function copyReport() {
    const md = buildMarkdownReport();
    const done = () => {
      if (typeof root.showToast === 'function') {
        root.showToast('📋 已复制结构化勘误报告，直接粘贴发给 AI 即可定位！', 'success', '问题标注');
      }
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(md).then(done).catch(() => fallbackCopy(md, done));
    } else {
      fallbackCopy(md, done);
    }
  }

  function fallbackCopy(text, cb) {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.cssText = 'position:fixed;opacity:0';
    document.body.appendChild(ta); ta.select(); document.execCommand('copy'); document.body.removeChild(ta);
    if (cb) cb();
  }

  function exportScreenshot() {
    if (!root.renderer || !root.scene || !root.camera) return;
    rebuildMarkers(); root.renderer.render(root.scene, root.camera);
    const a = document.createElement('a');
    a.href = root.renderer.domElement.toDataURL('image/png');
    a.download = `aicivs-issues-${state.pins.length}pins-${Date.now()}.png`;
    a.click();
    if (typeof root.showToast === 'function') root.showToast('📸 已导出带编号图钉的 3D 截图', 'success', '问题标注');
  }

  function exportJson() {
    const payload = { ...getContextSnapshot(), summaryNote: state.summaryNote, pins: state.pins, markdown: buildMarkdownReport() };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob); a.download = `aicivs-errata-${Date.now()}.json`; a.click();
    URL.revokeObjectURL(a.href);
    if (typeof root.showToast === 'function') root.showToast('💾 已下载勘误 JSON 报告', 'info', '问题标注');
  }

  function injectStyles() {
    if (styleInjected) return;
    styleInjected = true;
    const style = document.createElement('style');
    style.textContent = '#issue-annotator-panel{position:fixed;right:var(--ui-space-4);top:4.5rem;width:22.25rem;max-height:calc(100vh - 9.375rem);background:var(--ui-bg-surface-alpha);border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-card);box-shadow:var(--ui-shadow-modal);z-index:var(--z-inspector);pointer-events:auto;display:none;flex-direction:column;overflow:hidden;font-family:inherit}body.ia-picking-active #webgl-container,body.ia-picking-active #webgl-container canvas{cursor:crosshair !important}body.ia-dragging-pin #webgl-container,body.ia-dragging-pin #webgl-container canvas{cursor:grabbing !important}#issue-annotator-panel.open{display:flex}.ia-header{display:flex;align-items:center;justify-content:space-between;padding:var(--ui-space-2) var(--ui-space-3);background:var(--ui-slate-900);color:var(--ui-text-inverse)}.ia-header h4{margin:0;font-size:var(--ui-text-md);font-weight:var(--ui-weight-bold);display:flex;align-items:center;gap:var(--ui-space-1)}.ia-close{background:none;border:none;color:var(--ui-slate-300);cursor:pointer;font-size:var(--ui-text-md);padding:2px var(--ui-space-1)}.ia-toolbar{display:flex;gap:var(--ui-space-1);padding:var(--ui-space-2) var(--ui-space-3);background:var(--ui-bg-subtle);border-bottom:1px solid var(--ui-border-subtle);flex-wrap:wrap;align-items:center}.ia-chip{border:1px solid var(--ui-border-default);background:var(--ui-bg-surface);color:var(--ui-text-secondary);border-radius:var(--ui-radius-control);padding:var(--ui-space-1) var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer}.ia-chip.active{background:var(--ui-accent);color:var(--ui-text-inverse);border-color:var(--ui-accent)}.ia-body{padding:var(--ui-space-2) var(--ui-space-3);overflow-y:auto;flex:1;display:flex;flex-direction:column;gap:var(--ui-space-2)}.ia-pin-card{border:1px solid var(--ui-border-subtle);border-radius:var(--ui-radius-md);padding:var(--ui-space-2);background:var(--ui-bg-surface);display:flex;flex-direction:column;gap:var(--ui-space-1)}.ia-pin-top{display:flex;align-items:center;gap:var(--ui-space-1);font-size:var(--ui-text-xs)}.ia-num{color:var(--ui-text-inverse);font-weight:var(--ui-weight-bold);border-radius:var(--ui-radius-pill);padding:1px var(--ui-space-2);font-size:var(--ui-text-xs);cursor:pointer}.ia-meta{color:var(--ui-text-secondary);font-size:var(--ui-text-xs);flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.ia-select{border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-control);padding:2px var(--ui-space-1);font-size:var(--ui-text-xs);background:var(--ui-bg-subtle)}.ia-note{width:100%;box-sizing:border-box;border:1px solid var(--ui-border-default);border-radius:var(--ui-radius-control);padding:var(--ui-space-1) var(--ui-space-2);font-size:var(--ui-text-xs);resize:vertical;min-height:2.375rem;font-family:inherit}.ia-footer{padding:var(--ui-space-2) var(--ui-space-3);background:var(--ui-bg-subtle);border-top:1px solid var(--ui-border-subtle);display:flex;flex-direction:column;gap:var(--ui-space-1)}.ia-actions{display:flex;gap:var(--ui-space-1)}.ia-btn{flex:1;border:1px solid var(--ui-border-default);background:var(--ui-bg-surface);color:var(--ui-text-primary);border-radius:var(--ui-radius-control);padding:var(--ui-space-1) var(--ui-space-2);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-semibold);cursor:pointer}.ia-btn.primary{background:var(--ui-accent);color:var(--ui-text-inverse);border-color:var(--ui-accent)}.ia-empty{text-align:center;padding:var(--ui-space-4) var(--ui-space-2);color:var(--ui-text-muted);font-size:var(--ui-text-xs);line-height:var(--ui-leading-normal);border:1px dashed var(--ui-border-default);border-radius:var(--ui-radius-md)}.ia-badge{display:none;align-items:center;justify-content:center;min-width:1rem;height:1rem;padding:0 var(--ui-space-1);border-radius:var(--ui-radius-pill);background:var(--ui-accent);color:var(--ui-text-inverse);font-size:var(--ui-text-xs);font-weight:var(--ui-weight-bold);margin-left:2px}.ia-del-btn{color:var(--ui-text-subtle);font-size:var(--ui-text-xs)}.ia-clear-btn{margin-left:auto;color:var(--ui-danger)}.ia-summary-input{min-height:var(--ui-h-sm)}';
    document.head.appendChild(style);
  }

  function renderPanel() {
    if (!panelEl) return;
    panelEl.classList.toggle('open', state.open);
    const listHtml = state.pins.length === 0
      ? `<div class="ia-empty">📍 <b>开启标注中</b>：点击 3D <b>箱体</b>或<b>空腔</b>插旗；<b>长按已有图钉</b>可拖动到新位置重新吸附。</div>`
      : state.pins.map((pin, idx) => {
          const num = idx + 1, meta = getTypeMeta(pin.type), s = pin.solverPos;
          const label = pin.kind === 'box' ? `${pin.sku} · ${pin.zone}` : `空腔点 · ${pin.zone}`;
          const opts = ISSUE_TYPES.map(t => `<option value="${t.id}"${t.id === pin.type ? ' selected' : ''}>${t.label}</option>`).join('');
          return `<div class="ia-pin-card"><div class="ia-pin-top"><span class="ia-num" style="background:${meta.color}" title="点击聚焦到该点" data-focus="${pin.id}">#${num}</span><span class="ia-meta" title="x=${s.x}, y=${s.y}, z=${s.z}">${label} (${s.x}, ${s.y}, ${s.z})</span><select class="ia-select" data-type="${pin.id}">${opts}</select><button class="ia-close ia-del-btn" data-del="${pin.id}" title="删除">✕</button></div><textarea class="ia-note" data-note="${pin.id}" placeholder="写一句具体问题，如：此处留 30cm 空腔，SKU-02 竖放可塞入...">${String(pin.note || '').replace(/</g, '&lt;')}</textarea></div>`;
        }).join('');

    panelEl.innerHTML = `<div class="ia-header"><h4>📍 3D 问题点勘误标注 (${state.pins.length})</h4><button class="ia-close" id="ia-btn-close" title="收起面板">✕</button></div>`
      + `<div class="ia-toolbar"><button class="ia-chip ${state.picking ? 'active' : ''}" id="ia-toggle-pick">${state.picking ? '● 正在采点' : '○ 暂停采点'}</button><button class="ia-chip ${state.targetMode === 'auto' ? 'active' : ''}" id="ia-mode-auto" title="点箱体标箱体，点空白标空腔">自动(箱+空腔)</button><button class="ia-chip ${state.targetMode === 'void' ? 'active' : ''}" id="ia-mode-void" title="穿透箱体直接标空腔平面">仅标空腔</button><button class="ia-chip ia-clear-btn" id="ia-clear-all">清空</button></div>`
      + `<div class="ia-body">${listHtml}</div>`
      + `<div class="ia-footer"><input id="ia-summary-input" type="text" class="ia-note ia-summary-input" placeholder="总体评价/期望改进方向（长按 3D 图钉可拖动微调）..." value="${String(state.summaryNote || '').replace(/"/g, '&quot;')}"><div class="ia-actions"><button class="ia-btn primary" id="ia-copy-md">📋 复制勘误报告</button><button class="ia-btn" id="ia-export-png">📸 编号截图</button><button class="ia-btn" id="ia-export-json">💾 JSON</button></div></div>`;

    panelEl.querySelector('#ia-btn-close').onclick = () => api.toggle(false);
    panelEl.querySelector('#ia-toggle-pick').onclick = () => { state.picking = !state.picking; syncPickingCursor(); renderPanel(); };
    panelEl.querySelector('#ia-mode-auto').onclick = () => { state.targetMode = 'auto'; renderPanel(); };
    panelEl.querySelector('#ia-mode-void').onclick = () => { state.targetMode = 'void'; renderPanel(); };
    panelEl.querySelector('#ia-clear-all').onclick = () => {
      state.pins = []; state.nextId = 1; saveState(); rebuildMarkers(); renderPanel(); updateToolbarBadge();
    };
    panelEl.querySelector('#ia-summary-input').oninput = (e) => { state.summaryNote = e.target.value; saveState(); };
    panelEl.querySelector('#ia-copy-md').onclick = copyReport;
    panelEl.querySelector('#ia-export-png').onclick = exportScreenshot;
    panelEl.querySelector('#ia-export-json').onclick = exportJson;
    panelEl.querySelectorAll('[data-focus]').forEach(el => { el.onclick = () => focusPin(Number(el.dataset.focus)); });
    panelEl.querySelectorAll('[data-del]').forEach(el => {
      el.onclick = () => {
        state.pins = state.pins.filter(p => p.id !== Number(el.dataset.del));
        saveState(); rebuildMarkers(); renderPanel(); updateToolbarBadge();
      };
    });
    panelEl.querySelectorAll('[data-type]').forEach(el => {
      el.onchange = () => {
        const pin = state.pins.find(p => p.id === Number(el.dataset.type));
        if (pin) { pin.type = el.value; saveState(); rebuildMarkers(); renderPanel(); }
      };
    });
    panelEl.querySelectorAll('[data-note]').forEach(el => {
      el.oninput = () => { const pin = state.pins.find(p => p.id === Number(el.dataset.note)); if (pin) { pin.note = el.value; saveState(); } };
    });
  }

  function ensurePanel() {
    if (panelEl) return panelEl;
    injectStyles();
    panelEl = document.createElement('div');
    panelEl.id = 'issue-annotator-panel';
    panelEl.className = 'interactive';
    document.body.appendChild(panelEl);
    return panelEl;
  }

  let lastPinTime = 0, downPos = null, holdTimer = null, draggingPin = null, prevControlsEnabled = true;

  function syncPickingCursor() {
    if (typeof document !== 'undefined' && document.body) {
      document.body.classList.toggle('ia-picking-active', Boolean(state.open && state.picking && !draggingPin));
      document.body.classList.toggle('ia-dragging-pin', Boolean(draggingPin));
    }
  }

  function clientToRaycaster(clientX, clientY, externalRaycaster) {
    if (!root.camera || !root.THREE || !root.renderer) return null;
    const rect = root.renderer.domElement.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const ndc = new root.THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1
    );
    const rc = externalRaycaster || new root.THREE.Raycaster();
    if (root.scene) root.scene.updateMatrixWorld(true);
    rc.setFromCamera(ndc, root.camera);
    return rc;
  }

  function hitExistingPin(clientX, clientY) {
    if (!markerGroup || !markerGroup.children.length) return null;
    const rc = clientToRaycaster(clientX, clientY);
    if (!rc) return null;
    const hits = rc.intersectObjects(markerGroup.children, false);
    if (!hits.length) return null;
    const pid = hits[0].object && hits[0].object.userData && hits[0].object.userData.pinId;
    return state.pins.find(p => p.id === pid) || null;
  }

  function resolveSnap(clientX, clientY, externalRaycaster) {
    const rc = clientToRaycaster(clientX, clientY, externalRaycaster);
    if (!rc) return null;
    const THREE = root.THREE, dims = getSpecDims();
    let hitWorld = null, kind = 'void', sku = '', dimsText = '', wall = null, layer = null;

    if (state.targetMode === 'auto' && Array.isArray(root.boxMeshes)) {
      const hits = rc.intersectObjects(root.boxMeshes.filter(b => b && b.visible), false);
      if (hits.length > 0) {
        const h = hits[0], u = h.object.userData || {};
        hitWorld = h.point.clone();
        if (h.face && h.face.normal) {
          hitWorld.addScaledVector(h.face.normal.clone().transformDirection(h.object.matrixWorld).normalize(), 0.015);
        }
        kind = 'box'; sku = u.sku || u.name || 'SKU';
        dimsText = u.occupiedDimensions || u.dimensions || ''; wall = u.wall ?? null; layer = u.layer ?? null;
      }
    }

    if (!hitWorld) {
      const innerBox = new THREE.Box3(
        new THREE.Vector3(-dims.L / 2, dims.floorY, -dims.W / 2),
        new THREE.Vector3(dims.L / 2, dims.floorY + dims.H, dims.W / 2)
      );
      const pt = new THREE.Vector3();
      if (rc.ray.intersectBox(innerBox, pt)) {
        hitWorld = innerBox.clampPoint(pt.clone().addScaledVector(rc.ray.direction, 0.05), new THREE.Vector3());
      } else {
        const floorPlane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -(dims.floorY + state.voidPlaneZ));
        if (!rc.ray.intersectPlane(floorPlane, pt)) return null;
        hitWorld = innerBox.clampPoint(pt, new THREE.Vector3());
      }
    }
    const solverPos = worldToSolver(hitWorld);
    return {
      kind, sku, dims: dimsText, wall, layer, zone: getZoneLabel(solverPos.x, dims.L), solverPos,
      worldPos: { x: round3(hitWorld.x), y: round3(hitWorld.y), z: round3(hitWorld.z) },
    };
  }

  function pickAtClientXY(clientX, clientY, externalRaycaster) {
    if (!state.open || !state.picking || draggingPin) return false;
    const now = Date.now();
    if (now - lastPinTime < 180) return true;
    const snap = resolveSnap(clientX, clientY, externalRaycaster);
    if (!snap) return false;
    lastPinTime = now;
    const pin = { id: state.nextId++, type: snap.zone === '门区' ? 'DOOR' : 'CAVITY', ...snap, note: '' };
    state.pins.push(pin);
    saveState(); rebuildMarkers(); renderPanel(); updateToolbarBadge();
    if (typeof root.showToast === 'function') {
      root.showToast(`📍 已标注 #${state.pins.length} (${pin.zone} x=${pin.solverPos.x}, y=${pin.solverPos.y}, z=${pin.solverPos.z})`, 'info', '问题标注');
    }
    return true;
  }

  function cancelHold() { if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; } }

  function finishDragPin() {
    if (!draggingPin) return;
    const moved = draggingPin;
    draggingPin = null;
    if (root.controls) root.controls.enabled = prevControlsEnabled;
    lastPinTime = Date.now();
    syncPickingCursor(); saveState(); rebuildMarkers(); renderPanel();
    const idx = state.pins.findIndex(p => p.id === moved.id) + 1;
    if (typeof root.showToast === 'function') {
      root.showToast(`📌 已重吸附 #${idx} → ${moved.zone} (${moved.solverPos.x}, ${moved.solverPos.y}, ${moved.solverPos.z})`, 'success', '问题标注');
    }
  }

  const api = {
    isActive: () => state.open && state.picking,
    toggle(force) {
      ensurePanel();
      state.open = typeof force === 'boolean' ? force : !state.open;
      syncPickingCursor(); renderPanel(); rebuildMarkers(); updateToolbarBadge();
    },
    handleCanvasClick: (event, mouse, rc) => (event && !draggingPin ? pickAtClientXY(event.clientX, event.clientY, rc) : false),
    getPins: () => state.pins.slice(),
    buildMarkdownReport,
  };

  root.issueAnnotator = api;
  root.toggleIssueAnnotator = () => api.toggle();
  if (typeof document !== 'undefined') {
    document.addEventListener('pointerdown', (e) => {
      cancelHold();
      if (e.button !== 0 || !state.open) { downPos = null; return; }
      const canvas = root.renderer && root.renderer.domElement;
      if (!canvas || e.target !== canvas) { downPos = null; return; }
      downPos = { x: e.clientX, y: e.clientY };
      const targetPin = hitExistingPin(e.clientX, e.clientY);
      if (targetPin) {
        holdTimer = setTimeout(() => {
          holdTimer = null; draggingPin = targetPin; downPos = null;
          if (root.controls) { prevControlsEnabled = root.controls.enabled; root.controls.enabled = false; }
          syncPickingCursor(); rebuildMarkers();
          if (typeof root.showToast === 'function') root.showToast('✋ 拖动图钉松手即可重新吸附', 'info', '问题标注');
        }, 220);
      }
    }, true);
    document.addEventListener('pointermove', (e) => {
      if (draggingPin) {
        const snap = resolveSnap(e.clientX, e.clientY);
        if (snap) { Object.assign(draggingPin, snap); rebuildMarkers(); }
        return;
      }
      if (holdTimer && downPos) {
        const dx = e.clientX - downPos.x, dy = e.clientY - downPos.y;
        if (dx * dx + dy * dy > 36) cancelHold();
      }
    }, true);
    document.addEventListener('pointerup', (e) => {
      cancelHold();
      if (draggingPin) { finishDragPin(); return; }
      if (!downPos || !api.isActive()) { downPos = null; return; }
      const dx = e.clientX - downPos.x, dy = e.clientY - downPos.y;
      downPos = null;
      if (dx * dx + dy * dy <= 36) pickAtClientXY(e.clientX, e.clientY);
    }, true);
    document.addEventListener('DOMContentLoaded', () => { loadState(); updateToolbarBadge(); setTimeout(rebuildMarkers, 800); });
  }
})(typeof window !== 'undefined' ? window : globalThis);
