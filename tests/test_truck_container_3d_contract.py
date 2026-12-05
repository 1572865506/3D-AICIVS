"""3D 逼真银灰集装箱 + 欧系蓝白重卡牵引入场与半透明隐身契约测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
CONTAINER_JS = ROOT / "frontend" / "src" / "scene" / "realisticContainerBuilder.js"
TRUCK_JS = ROOT / "frontend" / "src" / "scene" / "semiTruckRig.js"
I18N_JS = ROOT / "frontend" / "src" / "i18n.js"


def test_module_files_and_line_budgets():
    assert CONTAINER_JS.exists() and TRUCK_JS.exists()
    assert len(CONTAINER_JS.read_text(encoding="utf-8").splitlines()) <= 330
    assert len(TRUCK_JS.read_text(encoding="utf-8").splitlines()) <= 350


def test_index_html_and_i18n_wiring():
    html = INDEX.read_text(encoding="utf-8")
    for token in (
        'src="/frontend/src/scene/realisticContainerBuilder.js"',
        'src="/frontend/src/scene/semiTruckRig.js"',
        'src="/frontend/src/scene/hqTruckGltfLoader.js"',
        "const CHASSIS_BED_H = 1.22;",
        "elevationY = halfH + CHASSIS_BED_H;",
        "containerGroup ? containerGroup.position.y",
        'id="btn-truck-mode"',
        'data-i18n="dock.truck"',
        "playSemiTruckIntro();",
    ):
        assert token in html, f"index.html 缺少集成片段: {token}"
    i18n_src = I18N_JS.read_text(encoding="utf-8")
    assert "'dock.truck': '🚛 重卡'" in i18n_src
    assert "'dock.truck': '🚛 Truck'" in i18n_src


def test_runtime_geometry_container_and_truck_intro():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用，跳过运行时测试")
    for js_file in (CONTAINER_JS, TRUCK_JS, I18N_JS):
        chk = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True, timeout=15)
        assert chk.returncode == 0, f"{js_file.name} 语法错误:\n{chk.stderr}"

    script = r"""
    const assert = require('assert');
    class Vec3 { constructor(x=0,y=0,z=0){this.x=x;this.y=y;this.z=z;} set(x,y,z){this.x=x;this.y=y;this.z=z;} }
    class Obj3D {
      constructor(){ this.children=[]; this.position=new Vec3(); this.rotation=new Vec3(); this.scale=new Vec3(1,1,1); this.userData={}; this.visible=true; }
      add(c){ this.children.push(c); }
      remove(c){ const i=this.children.indexOf(c); if(i>=0) this.children.splice(i,1); }
    }
    class Attr { constructor(n,s){this.arr=new Float32Array(n*s);this.s=s;} setX(i,v){this.arr[i*this.s]=v;} setZ(i,v){this.arr[i*this.s+2]=v;} getZ(i){return this.arr[i*this.s+2];} }
    class Geo { dispose(){this.disposed=true;} computeVertexNormals(){this.normalsComputed=true;} }
    class PlaneGeo extends Geo { constructor(u,v,su,sv){ super(); const n=(su+1)*(sv+1); this.attributes={position:new Attr(n,3), uv:new Attr(n,2)}; } }
    class Mat { constructor(p){Object.assign(this,p||{});} dispose(){this.disposed=true;} }
    const THREE = {
      DoubleSide: 2, sRGBEncoding: 3001, Vector3: Vec3, Group: Obj3D,
      Mesh: class extends Obj3D { constructor(g,m){super();this.geometry=g;this.material=m;} },
      BoxGeometry: Geo, CylinderGeometry: Geo, PlaneGeometry: PlaneGeo,
      MeshStandardMaterial: Mat, MeshBasicMaterial: Mat, CanvasTexture: class { constructor(c){this.image=c;} }
    };

    const builder = require('./frontend/src/scene/realisticContainerBuilder.js');
    const truck = require('./frontend/src/scene/semiTruckRig.js');

    const trapGeo = builder.createTrapezoidalCorrugatedGeometry(12.0, 2.5, 20, 0.032, THREE);
    assert(trapGeo.normalsComputed, '梯形波纹未计算法线');
    const zs = Array.from({length: 12}, (_, i) => trapGeo.attributes.position.getZ(i));
    assert(zs.some(z => z > 0.015) && zs.some(z => z < -0.015), '梯形波纹缺少波峰/波谷');

    const cGroup = new THREE.Group();
    const walls = [], doors = [], skels = [];
    const mats = { frameSolidMat: new Mat(), foregroundCutawayMat: new Mat(), solidBackMat: new Mat(), steelFloorMat: new Mat() };
    const built = builder.buildContainerAssembly({
      THREE, containerGroup: cGroup,
      currentSpec: { intL: 12.032, intW: 2.352, intH: 2.698, extL: 12.192, extW: 2.438, extH: 2.896, nominalVol: 76.4, maxPayloadTons: 28.6 },
      renderConfig: { backColor: '#a4acb6' }, dims: { cs: 0.16, postW: 0.09, railH: 0.09, railD: 0.11 },
      materials: mats, registerDynamicSkeleton: (m, f) => { m.userData.adjacentFaces = f; skels.push(m); },
      dynamicWalls: walls, dynamicDoorComponents: doors
    });
    assert.strictEqual(walls.length, 5);
    assert(doors.length >= 28 && skels.length >= 44 && built.doorLeftGroup && built.doorRightGroup);

    const rig = truck.createRig({ THREE, dims: { L: 12.19, W: 2.44, H: 2.89, bedY: 1.04 } });
    assert.strictEqual(rig.getAxleCount(), 5);
    rig.rebuild({ L: 6.06, W: 2.44, H: 2.59, bedY: 1.04 });
    assert.strictEqual(rig.getAxleCount(), 5);
    assert.strictEqual(rig.getMode(), 'ghost');
    assert.strictEqual(rig.cycleTruckVisibility(), 'solid');
    assert.strictEqual(rig.cycleTruckVisibility(), 'hidden');
    assert.strictEqual(rig.group.visible, false);
    assert.strictEqual(rig.cycleTruckVisibility(), 'ghost');

    let pendingCb = null, rafCalls = 0, wakeCalls = 0, doneCount = 0;
    const phases = [];
    globalThis.performance = { now: () => 1000 };
    globalThis.requestAnimationFrame = (cb) => { rafCalls++; pendingCb = cb; return rafCalls; };
    globalThis.cancelAnimationFrame = () => { pendingCb = null; };
    rig.playIntroAnimation({ containerGroup: cGroup, wakeRender: () => wakeCalls++, onUpdate: (s) => phases.push(s.phase), onComplete: () => doneCount++ });
    assert.strictEqual(rig.group.position.x, -15.0);
    pendingCb(1900); assert(rig.group.position.x > -15.0 && rig.group.position.x < 0);
    pendingCb(3200); assert.strictEqual(rig.group.position.x, 0);
    const fin = pendingCb; pendingCb = null; fin(3800);
    assert.strictEqual(pendingCb, null, '2.7s 动画结束后不得继续请求 rAF');
    assert.strictEqual(rig.getMode(), 'ghost');
    assert(doneCount === 1 && wakeCalls >= 3 && phases.includes('driving') && phases.includes('fading') && phases.includes('done'));
    console.log('TRUCK_3D_CONTRACT_OK');
    """
    res = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, f"Node 契约测试失败:\n{res.stderr}\n{res.stdout}"
    assert "TRUCK_3D_CONTRACT_OK" in res.stdout


def test_hq_two_part_uniform_scale_and_telescopic_spine():
    """验证 HQ 两部件(FrontTractor + RearBogie)严格 1:1:1 等比缩放、伸缩车架与 2048 丝印贴图契约。"""
    hq_js = ROOT / "frontend" / "src" / "scene" / "hqTruckGltfLoader.js"
    repair_py = ROOT / "scripts" / "repair_hq_truck_glb.py"
    assert hq_js.exists() and repair_py.exists()
    assert len(hq_js.read_text(encoding="utf-8").splitlines()) <= 220
    assert len(repair_py.read_text(encoding="utf-8").splitlines()) <= 500
    assert "semiTruckRig.hasHQShell" in INDEX.read_text(encoding="utf-8")

    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不可用")
    chk = subprocess.run([node, "--check", str(hq_js)], capture_output=True, text=True, timeout=15)
    assert chk.returncode == 0, f"hqTruckGltfLoader.js 语法错误:\n{chk.stderr}"

    script = r"""
    const assert = require('assert');
    class Vec3 { constructor(x=0,y=0,z=0){this.x=x;this.y=y;this.z=z;} set(x,y,z){this.x=x;this.y=y;this.z=z;} }
    class Obj3D {
      constructor(){ this.children=[]; this.position=new Vec3(); this.rotation=new Vec3(); this.scale=new Vec3(1,1,1); this.userData={}; this.visible=true; }
      add(c){ this.children.push(c); } remove(c){ const i=this.children.indexOf(c); if(i>=0) this.children.splice(i,1); }
      traverse(fn){ fn(this); this.children.forEach(c => c.traverse && c.traverse(fn)); }
    }
    class Geo { dispose(){this.disposed=true;} }
    class Mat { constructor(p){Object.assign(this,p||{});} dispose(){this.disposed=true;} }
    const THREE = {
      DoubleSide: 2, FrontSide: 0, BackSide: 1, sRGBEncoding: 3001,
      LinearFilter: 1006, LinearMipmapLinearFilter: 1008,
      Color: class { constructor(v){this.v=v;} clone(){return new this.constructor(this.v);} },
      Vector3: Vec3, Group: Obj3D,
      Mesh: class extends Obj3D { constructor(g,m){super();this.geometry=g;this.material=m;this.isMesh=true;} },
      BoxGeometry: Geo, CylinderGeometry: Geo,
      MeshStandardMaterial: Mat, MeshPhysicalMaterial: Mat,
      CanvasTexture: class { constructor(c){this.image=c;} }
    };
    const loader = require('./frontend/src/scene/hqTruckGltfLoader.js');
    const truck = require('./frontend/src/scene/semiTruckRig.js');
    const builder = require('./frontend/src/scene/realisticContainerBuilder.js');

    const baseTex = {}, mrTex = {};
    const srcMat = { map: baseTex, roughnessMap: mrTex, metalnessMap: mrTex, normalMap: { bad: true } };
    const scene = new Obj3D();
    const fNode = new THREE.Mesh(new Geo(), srcMat); fNode.name = 'FrontTractor'; fNode.userData = { cutX: -3.0659 };
    const rNode = new THREE.Mesh(new Geo(), srcMat); rNode.name = 'RearBogie'; rNode.userData = { cutX: 2.8846 };
    scene.add(fNode); scene.add(rNode);

    const ctrl = loader.createHQController(THREE, { scene }, { ghostOpacity: 0.16, maxAnisotropy: 16 });
    assert(ctrl && !ctrl.hasShell && ctrl.shellMesh === null);
    assert.strictEqual(baseTex.anisotropy, 16);
    assert.strictEqual(mrTex.anisotropy, 16);
    assert.strictEqual(ctrl.mats.solidTruckMat.normalMap, null);
    assert.strictEqual(ctrl.mats.solidTruckMat.clearcoatMap, mrTex);

    const rig = truck.createRig({ THREE, dims: { L: 12.192, W: 2.438, H: 2.896, bedY: 1.22 } });
    rig.mountHQModel(ctrl);
    assert.strictEqual(rig.hasHQShell(), false);

    const lengths = [6.058, 12.192, 13.716]; // 20GP, 40GP/40HQ, 45HQ
    let prevDist = 0;
    for (const L of lengths) {
      rig.rebuild({ L, W: 2.438, H: 2.896, bedY: 1.22 });
      const fs = ctrl.frontMesh.scale, rs = ctrl.rearMesh.scale;
      assert(Math.abs(fs.x - fs.y) < 1e-9 && Math.abs(fs.y - fs.z) < 1e-9, '车头必须严格 1:1:1 等比缩放');
      assert(Math.abs(rs.x - rs.y) < 1e-9 && Math.abs(rs.y - rs.z) < 1e-9, '后车架必须严格 1:1:1 等比缩放');
      assert(Math.abs(fs.x - 1.0) < 1e-9 && Math.abs(rs.x - 1.0) < 1e-9, '切换柜型不得改变车头/后轮组尺寸');
      const st = ctrl.getState();
      assert(st.spineGap >= 0.08, '前后车架净距不得穿模');
      const dist = ctrl.frontMesh.position.x - ctrl.rearMesh.position.x;
      assert(dist > prevDist, '柜长增加时前后总成间距应递增');
      prevDist = dist;
    }

    // 验证 2048x768 丝印贴图生成
    const mockCtx = {
      createLinearGradient: () => ({ addColorStop() {} }),
      fillRect() {}, strokeRect() {}, fillText() {}
    };
    const mockDoc = { createElement: () => ({ width: 0, height: 0, getContext: () => mockCtx }) };
    const sideTex = builder.createContainerSideTexture({ extL: 12.192, extH: 2.896 }, { document: mockDoc, tractorOnRight: true }, THREE);
    assert.strictEqual(sideTex.image.width, 2048);
    assert.strictEqual(sideTex.image.height, 768);
    assert.strictEqual(sideTex.anisotropy, 16);
    console.log('HQ_TWO_PART_OK');
    """
    res = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"HQ 两部件测试失败:\n{res.stderr}\n{res.stdout}"
    assert "HQ_TWO_PART_OK" in res.stdout


def test_compiled_hq_glb_asset_contract():
    """若工作区存在已编译的 scania_truck_hq.glb，校验其包含无锯齿两部件且已剔除伪影法线贴图与 AI 外壳。"""
    import json
    import struct

    glb_path = ROOT / "frontend" / "assets" / "models" / "scania_truck_hq.glb"
    if not glb_path.exists():
        pytest.skip("scania_truck_hq.glb 在 .gitignore 中，CI 环境未生成时跳过")
    with glb_path.open("rb") as f:
        header = f.read(20)
        magic, version, _ = struct.unpack("<III", header[:12])
        jlen, jtype = struct.unpack("<II", header[12:20])
        assert magic == 0x46546C67 and version == 2 and jtype == 0x4E4F534A
        gltf = json.loads(f.read(jlen))
    node_names = {n["name"] for n in gltf.get("nodes", [])}
    assert node_names == {"FrontTractor", "RearBogie"}
    mat = gltf["materials"][0]
    assert "normalTexture" not in mat
    mimes = {im["mimeType"] for im in gltf.get("images", [])}
    assert mimes == {"image/png"}

