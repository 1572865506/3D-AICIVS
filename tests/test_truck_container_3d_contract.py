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
