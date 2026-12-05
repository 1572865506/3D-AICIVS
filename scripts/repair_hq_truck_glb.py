#!/usr/bin/env python3
"""repair_hq_truck_glb.py — 高模斯堪尼亚重卡 GLB 离线精修编译器（角色 D · 前端资产管线）

用途:
    把 AI 四视图生成的高模重卡 + 集装箱 GLB（904k 顶点 / 150 万面 / xatlas 5000+ 碎 UV 岛）
    编译为前端可直接挂载的「无锯齿、无拉伸」两部件产品级资产:
      * FrontTractor —— 斯堪尼亚驾驶室 + 前转向轮 + 侧裙 + 驱动轮 + 鞍座 + 半挂前段/支腿
      * RearBogie    —— 半挂后车架 + 双轴轮组 + 挡泥板 + 尾梁尾灯车牌
    AI 集装箱外壳（含乱码字）整体剔除，由参数化 RealisticContainerBuilder 替代。

管线:
    1. 坐标系: 节点四元数 (+90°X) 后再绕 Y 旋转 180° → (X,Y,Z) = (-rx, -rz, -ry)，车头朝 +X；
    2. 法线: 跨 UV 缝同位置顶点做折角保护（>45° 保留硬边）的法线焊接，丢弃伪影 NormalMap；
    3. 切割: 精确平面裁剪三角形（边插值新顶点 + 坐标吸附到切割平面），断口笔直无犬牙；
    4. 贴图: UV 光栅化掩码 → 1px 内缩 + 3px 抗锯齿残余黑边剥离 → 24px 8邻域距离加权均值外扩 → Pull-Push 补满全图，
             BaseColor 输出 4096 无损 PNG；MetallicRoughness 去噪 + 粗糙度钳制 + 漆面金属度重映射 + R通道清漆遮罩；
    5. 输出: 米制坐标（甲板顶面 = 1.212m，比 1.22m 柜底低 8mm 防 Z-fighting），
             FrontTractor 原点 = 货柜前端面，RearBogie 原点 = 货柜后端面，便于前端等比定位。

输入/输出:
    python scripts/repair_hq_truck_glb.py [--src SRC.glb] [--out A.glb --out B.glb]

被谁调用:
    离线手动运行；产物由 frontend/src/scene/hqTruckGltfLoader.js 加载。
"""
from __future__ import annotations

import argparse
import io
import json
import struct
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = Path('/Users/anthony/WorkBuddy/2026-12-05-15-20-15/generated_model_20261205_153551_hq.glb')
DEFAULT_OUTS = [
    ROOT / 'frontend' / 'assets' / 'models' / 'scania_truck_hq.glb',
    Path('/Users/anthony/Desktop/3D-AICIVS/3D-AICIVS/frontend/assets/models/scania_truck_hq.glb'),
]

# ---- 结构分界（模型单位，世界坐标系，车头朝 +X）----
X_CAB_SPLIT = 0.27      # 货柜前端面(0.242)与驾驶室后围(0.310)之间的空隙
Y_DECK_CUT = 0.1262     # 半挂甲板顶面(0.1254)之上即 AI 货柜壳
X_FRONT_CUT = -0.075    # 支腿(-0.068..-0.038)之后：只剩纵梁/甲板的纯水平段
X_REAR_CUT = -0.255     # 侧防护 U 形框(-0.272..-0.262)之前：只剩纵梁/护栏的纯水平段
DECK_TARGET_M = 1.212   # 甲板顶面目标高度（米）
CREASE_DEG = 45.0
TEX_SIZE = 4096
MR_SIZE = 2048
DILATE_PX = 24


# ============================ GLB 读写 ============================
def read_glb(path: Path):
    blob = path.read_bytes()
    jlen = struct.unpack('<I', blob[12:16])[0]
    gltf = json.loads(blob[20:20 + jlen])
    off = 20 + jlen
    blen = struct.unpack('<I', blob[off:off + 4])[0]
    binc = blob[off + 8:off + 8 + blen]

    def view(i):
        bv = gltf['bufferViews'][i]
        s = bv.get('byteOffset', 0)
        return binc[s:s + bv['byteLength']]

    def acc(i):
        a = gltf['accessors'][i]
        n = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}[a['type']]
        dt = {5126: np.float32, 5125: np.uint32, 5123: np.uint16}[a['componentType']]
        arr = np.frombuffer(view(a['bufferView']), dt)
        return arr.reshape(-1, n) if n > 1 else arr

    prim = gltf['meshes'][0]['primitives'][0]
    pos = acc(prim['attributes']['POSITION']).astype(np.float64)
    nrm = acc(prim['attributes']['NORMAL']).astype(np.float64)
    uv = acc(prim['attributes']['TEXCOORD_0']).astype(np.float64)
    tri = acc(prim['indices']).reshape(-1, 3).astype(np.int64)
    mat = gltf['materials'][prim['material']]['pbrMetallicRoughness']
    img_of = lambda tex_idx: Image.open(io.BytesIO(view(gltf['images'][gltf['textures'][tex_idx]['source']]['bufferView'])))
    base = img_of(mat['baseColorTexture']['index']).convert('RGB')
    mr = img_of(mat['metallicRoughnessTexture']['index']).convert('RGB')
    return pos, nrm, uv, tri, base, mr


def _pad4(b: bytes, fill=b'\x00') -> bytes:
    return b + fill * ((4 - len(b) % 4) % 4)


def write_glb(path: Path, parts, base_png: bytes, mr_png: bytes, extras: dict):
    """parts: [(name, P(n,3) f32, N(n,3), UV(n,2), T(m,3), node_extras)]，量化: NORMAL→int16、UV→uint16 归一化。"""
    bin_chunks, views, accessors, meshes, nodes = [], [], [], [], []
    cursor = 0

    def add_view(data: bytes, target=None, stride=None):
        nonlocal cursor
        v = {'buffer': 0, 'byteOffset': cursor, 'byteLength': len(data)}
        if target:
            v['target'] = target
        if stride:
            v['byteStride'] = stride
        views.append(v)
        bin_chunks.append(_pad4(data))
        cursor += len(bin_chunks[-1])
        return len(views) - 1

    for name, P, N, UV, T, node_extras in parts:
        P = P.astype(np.float32)
        Nq = np.zeros((len(N), 4), np.int16)
        Nq[:, :3] = np.round(np.clip(N, -1, 1) * 32767).astype(np.int16)
        UVq = np.round(np.clip(UV, 0, 1) * 65535).astype(np.uint16)
        idx = T.astype(np.uint32).reshape(-1)
        a0 = len(accessors)
        accessors.append({'bufferView': add_view(P.tobytes(), 34962), 'componentType': 5126, 'count': len(P),
                          'type': 'VEC3', 'min': P.min(0).tolist(), 'max': P.max(0).tolist()})
        accessors.append({'bufferView': add_view(Nq.tobytes(), 34962, 8), 'componentType': 5122,
                          'normalized': True, 'count': len(P), 'type': 'VEC3'})
        accessors.append({'bufferView': add_view(UVq.tobytes(), 34962), 'componentType': 5123,
                          'normalized': True, 'count': len(P), 'type': 'VEC2'})
        accessors.append({'bufferView': add_view(idx.tobytes(), 34963), 'componentType': 5125,
                          'count': len(idx), 'type': 'SCALAR'})
        meshes.append({'name': name, 'primitives': [{
            'attributes': {'POSITION': a0, 'NORMAL': a0 + 1, 'TEXCOORD_0': a0 + 2},
            'indices': a0 + 3, 'material': 0}]})
        nodes.append({'name': name, 'mesh': len(meshes) - 1, 'extras': node_extras})

    img0 = add_view(base_png)
    img1 = add_view(mr_png)
    gltf = {
        'asset': {'version': '2.0', 'generator': '3D-AICIVS repair_hq_truck_glb.py', 'extras': extras},
        'extensionsUsed': ['KHR_mesh_quantization'],
        'extensionsRequired': ['KHR_mesh_quantization'],
        'scene': 0, 'scenes': [{'nodes': list(range(len(nodes)))}], 'nodes': nodes, 'meshes': meshes,
        'materials': [{'name': 'ScaniaShowroomPBR', 'doubleSided': True, 'pbrMetallicRoughness': {
            'baseColorTexture': {'index': 0}, 'metallicRoughnessTexture': {'index': 1},
            'metallicFactor': 1.0, 'roughnessFactor': 1.0}}],
        'samplers': [{'magFilter': 9729, 'minFilter': 9987, 'wrapS': 33071, 'wrapT': 33071}],
        'images': [{'bufferView': img0, 'mimeType': 'image/png', 'name': 'baseColor_dilated'},
                   {'bufferView': img1, 'mimeType': 'image/png', 'name': 'metalRough_dilated'}],
        'textures': [{'sampler': 0, 'source': 0}, {'sampler': 0, 'source': 1}],
        'accessors': accessors, 'bufferViews': views, 'buffers': [{'byteLength': cursor}],
    }
    jbytes = _pad4(json.dumps(gltf, separators=(',', ':')).encode('utf-8'), b' ')
    binary = b''.join(bin_chunks)
    total = 12 + 8 + len(jbytes) + 8 + len(binary)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'wb') as f:
        f.write(struct.pack('<III', 0x46546C67, 2, total))
        f.write(struct.pack('<II', len(jbytes), 0x4E4F534A)); f.write(jbytes)
        f.write(struct.pack('<II', len(binary), 0x004E4942)); f.write(binary)


# ============================ 几何精修 ============================
def weld_seam_normals(P, N, crease_deg=CREASE_DEG):
    """跨 UV 缝同位置顶点法线焊接：同位置组内仅与夹角 < crease 的法线求和，保留硬折角。"""
    N = N / np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-12)
    keys = np.round(P * 2e6).astype(np.int64)
    _, inv, cnt = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    inv = inv.reshape(-1)
    order = np.argsort(inv, kind='stable')
    gsize = cnt[inv[order]]
    starts = np.repeat(np.cumsum(cnt) - cnt, cnt)  # 按排序位置的组起点
    multi = gsize > 1
    ii = order[multi]
    s, g = starts[multi], gsize[multi]
    rep_i = np.repeat(ii, g)
    offs = np.arange(g.sum()) - np.repeat(np.cumsum(g) - g, g)
    rep_j = order[np.repeat(s, g) + offs]
    dots = np.einsum('ij,ij->i', N[rep_i], N[rep_j])
    ok = dots > np.cos(np.radians(crease_deg))
    acc = N.copy()
    acc[ii] = 0.0
    np.add.at(acc, rep_i[ok], N[rep_j[ok]])
    acc /= np.maximum(np.linalg.norm(acc, axis=1, keepdims=True), 1e-12)
    return acc, int(multi.sum())


def clip_mesh(mesh, axis, value, keep_below):
    """精确平面裁剪：保留 (P[axis] <= value) 或 (>= value) 一侧；跨越三角形在边上插值切开，
    新顶点坐标吸附到切割平面，共享边去重 → 断口为笔直连续线，无三角形犬牙锯齿。"""
    P, N, UV, T = mesh
    d = P[:, axis] - value
    if not keep_below:
        d = -d
    inside = d <= 0
    ins = inside[T]
    c = ins.sum(1)
    keep = T[c == 3]
    roll = lambda t, r: np.take_along_axis(t, (r[:, None] + np.arange(3)) % 3, 1)
    t1 = roll(T[c == 1], np.argmax(ins[c == 1], 1))   # (in, out, out)
    t2 = roll(T[c == 2], np.argmin(ins[c == 2], 1))   # (out, in, in)
    ein = np.concatenate([t1[:, 0], t1[:, 0], t2[:, 1], t2[:, 2]])
    eout = np.concatenate([t1[:, 1], t1[:, 2], t2[:, 0], t2[:, 0]])
    nv = len(P)
    ukeys, einv = np.unique(ein * nv + eout, return_inverse=True)
    ui, uo = ukeys // nv, ukeys % nv
    t = (d[ui] / (d[ui] - d[uo]))[:, None]
    newP = P[ui] + t * (P[uo] - P[ui])
    newP[:, axis] = value
    newN = N[ui] + t * (N[uo] - N[ui])
    newN /= np.maximum(np.linalg.norm(newN, axis=1, keepdims=True), 1e-12)
    newUV = UV[ui] + t * (UV[uo] - UV[ui])
    nid = nv + einv
    n1 = len(t1)
    n2 = len(t2)
    ab, ac = nid[:n1], nid[n1:2 * n1]
    ao, bo = nid[2 * n1:2 * n1 + n2], nid[2 * n1 + n2:]
    tris = [keep, np.stack([t1[:, 0], ab, ac], 1),
            np.stack([t2[:, 1], t2[:, 2], bo], 1), np.stack([t2[:, 1], bo, ao], 1)]
    T2 = np.concatenate(tris)
    P2, N2, UV2 = np.vstack([P, newP]), np.vstack([N, newN]), np.vstack([UV, newUV])
    return compact((P2, N2, UV2, T2))


def compact(mesh):
    P, N, UV, T = mesh
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    T = T[area > 1e-14]
    used, inv = np.unique(T, return_inverse=True)
    return P[used], N[used], UV[used], inv.reshape(-1, 3)


def merge(m1, m2):
    return (np.vstack([m1[0], m2[0]]), np.vstack([m1[1], m2[1]]), np.vstack([m1[2], m2[2]]),
            np.concatenate([m1[3], m2[3] + len(m1[0])]))


def subset(mesh, tri_mask):
    P, N, UV, T = mesh
    return compact((P, N, UV, T[tri_mask]))


# ============================ 贴图精修 ============================
def _shift(a, dy, dx, fill):
    out = np.full_like(a, fill)
    h, w = a.shape[:2]
    ys, yd = (slice(0, h - dy), slice(dy, h)) if dy >= 0 else (slice(-dy, h), slice(0, h + dy))
    xs, xd = (slice(0, w - dx), slice(dx, w)) if dx >= 0 else (slice(-dx, w), slice(0, w + dx))
    out[yd, xd] = a[ys, xs]
    return out


NEIGH8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
NEIGH8_W = [0.7071 if (dy and dx) else 1.0 for dy, dx in NEIGH8]


def raster_uv_mask(UV, T, size):
    img = Image.new('L', (size, size), 0)
    draw = ImageDraw.Draw(img)
    pts = UV[T] * size  # glTF UV 原点在左上，v 向下
    for tri in pts.tolist():
        draw.polygon([tuple(p) for p in tri], fill=255, outline=255)
    return np.asarray(img) > 0


def erode_trim(mask):
    """1px 内缩：剥离岛边缘混入黑底的脏像素；被完全腐蚀掉的微小岛原样保留。"""
    er = mask.copy()
    for dy, dx in NEIGH8:
        er &= _shift(mask, dy, dx, False)
    near = er.copy()
    for _ in range(2):
        grown = near.copy()
        for dy, dx in NEIGH8:
            grown |= _shift(near, dy, dx, False)
        near = grown
    return er | (mask & ~near)


def strip_dark_fringe(trusted, mask, base):
    """剔除距 ~mask 边界 ≤3px 内 max(R,G,B)≤42 且同岛邻域高分位亮度>85 的残余抗锯齿黑边像素。"""
    near_bg = ~mask
    for _ in range(3):
        g = near_bg.copy()
        for dy, dx in NEIGH8:
            g |= _shift(near_bg, dy, dx, True)
        near_bg = g
    val = base.max(axis=2)
    bpx = trusted & (val > 85)
    cnt = bpx.astype(np.uint8)
    for dy, dx in NEIGH8:
        cnt = cnt + _shift(bpx, dy, dx, False).astype(np.uint8)
    reach = trusted & (cnt >= 3)
    for _ in range(4):
        g = reach.copy()
        for dy, dx in NEIGH8:
            g |= _shift(reach, dy, dx, False)
        reach = g & mask  # 严格限制在当前 UV 岛内传播，绝不跨越 ~mask 误伤相邻黑轮胎岛
    fringe = trusted & near_bg & (val <= 42) & reach
    return trusted & ~fringe, int(fringe.sum())


def pull_push(img, valid):
    """Pull-Push 金字塔补满剩余空白，消除任意 Mipmap 层级的黑底渗色。"""
    levels = []
    c = img * valid[..., None]
    w = valid.astype(np.float32)
    while c.shape[0] > 1:
        levels.append((c, w))
        h2, w2 = c.shape[0] // 2, c.shape[1] // 2
        c = c[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2, -1).sum((1, 3))
        w = w[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).sum((1, 3))
    color = c / np.maximum(w, 1e-6)[..., None]
    for c_l, w_l in reversed(levels):
        up = np.repeat(np.repeat(color, 2, 0), 2, 1)[:c_l.shape[0], :c_l.shape[1]]
        own = c_l / np.maximum(w_l, 1e-6)[..., None]
        color = np.where((w_l > 0)[..., None], own, up)
    return color


def dilate_mean_inpaint(stacked_u8, trusted, steps):
    """8 邻域有效像素距离加权均值迭代外扩（消除单像素索引拷贝的 Voronoi 阶梯条纹）+ Pull-Push 补满全图。"""
    h, w, ch = stacked_u8.shape
    pad_v = np.pad(trusted, 1, mode='constant', constant_values=False)
    pad_img = np.pad(stacked_u8.astype(np.float32), ((1, 1), (1, 1), (0, 0)), mode='edge')
    front = ~pad_v[1:-1, 1:-1] & (
        pad_v[:-2, :-2] | pad_v[:-2, 1:-1] | pad_v[:-2, 2:] |
        pad_v[1:-1, :-2] | pad_v[1:-1, 2:] |
        pad_v[2:, :-2] | pad_v[2:, 1:-1] | pad_v[2:, 2:]
    )
    fy, fx = np.nonzero(front)
    fy += 1
    fx += 1
    for _ in range(steps):
        if len(fy) == 0:
            break
        wsum = np.zeros(len(fy), dtype=np.float32)
        acc = np.zeros((len(fy), ch), dtype=np.float32)
        for (dy, dx), nw in zip(NEIGH8, NEIGH8_W):
            nv = pad_v[fy + dy, fx + dx]
            wn = nv * nw
            wsum += wn
            acc += pad_img[fy + dy, fx + dx] * wn[:, None]
        ok = wsum > 0
        fy_ok, fx_ok = fy[ok], fx[ok]
        pad_img[fy_ok, fx_ok] = acc[ok] / wsum[ok, None]
        pad_v[fy_ok, fx_ok] = True
        cy = np.concatenate([fy_ok + dy for dy, _ in NEIGH8])
        cx = np.concatenate([fx_ok + dx for _, dx in NEIGH8])
        inb = (cy >= 1) & (cy <= h) & (cx >= 1) & (cx <= w)
        cy, cx = cy[inb], cx[inb]
        inv = ~pad_v[cy, cx]
        lin = np.unique(cy[inv] * (w + 2) + cx[inv])
        fy, fx = lin // (w + 2), lin % (w + 2)
    out = pad_img[1:-1, 1:-1]
    valid_after = pad_v[1:-1, 1:-1]
    if not valid_after.all():
        pp = pull_push(out, valid_after)
        out[~valid_after] = pp[~valid_after]
    return np.clip(out + 0.5, 0, 255).astype(np.uint8), valid_after


def refine_metal_rough(mr, base, trusted):
    """MR 去噪 + 物理重映射：3x3 岛内均值去镜面噪点，粗糙度钳制 [0.28, 0.92]，
    漆面金属度压到 ≤0.30（AI 把白漆烘成 0.96 金属导致发灰），深色橡胶/黑漆强制哑光；
    R 通道写入清漆遮罩（glTF 规范忽略 R，Three.js clearcoatMap 读取 R）。"""
    f = mr.astype(np.float32)
    wsum = trusted.astype(np.float32).copy()
    acc = f * trusted[..., None]
    for dy, dx in NEIGH8:
        wsum += _shift(trusted, dy, dx, False)
        acc += _shift(f * trusted[..., None], dy, dx, 0.0)
    f = np.where(trusted[..., None], acc / np.maximum(wsum, 1)[..., None], f)
    rough = np.clip(f[..., 1] / 255.0, 0.28, 0.92)
    metal = (f[..., 2] / 255.0) * 0.30
    lum = base.astype(np.float32).mean(2) / 255.0
    dark = np.clip((0.26 - lum) / 0.12, 0, 1)  # 轮胎/黑漆车架
    rough = rough * (1 - dark) + np.maximum(rough, 0.72) * dark
    metal = metal * (1 - dark) + np.minimum(metal, 0.06) * dark
    coat = 1.0 - dark  # R 通道（glTF 未使用）= 清漆遮罩，前端作 clearcoatMap：漆面亮、橡胶哑光
    out = np.stack([coat, rough, metal], -1)
    return np.clip(out * 255 + 0.5, 0, 255).astype(np.uint8)


def png_bytes(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format='PNG', optimize=True)
    return buf.getvalue()


# ============================ 主流程 ============================
def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--src', type=Path, default=DEFAULT_SRC)
    ap.add_argument('--out', type=Path, action='append')
    args = ap.parse_args()
    outs = args.out or DEFAULT_OUTS
    t0 = time.time()
    log = lambda msg: print(f'[{time.time() - t0:6.1f}s] {msg}', flush=True)

    rp, rn, uv, tri, base_img, mr_img = read_glb(args.src)
    P = np.stack([-rp[:, 0], -rp[:, 2], -rp[:, 1]], 1)
    N = np.stack([-rn[:, 0], -rn[:, 2], -rn[:, 1]], 1)
    log(f'读取 {len(P):,} 顶点 / {len(tri):,} 三角面')

    N, n_seam = weld_seam_normals(P, N)
    log(f'跨 UV 缝法线焊接: {n_seam:,} 个缝顶点（保留 >{CREASE_DEG:.0f}° 硬折角）')
    mesh = (P, N, uv, tri)

    # 1) 剔除 AI 货柜壳：货柜区(X<0.27)内平面裁剪到甲板顶面以下
    cx = P[tri].mean(1)[:, 0]
    zone = cx < X_CAB_SPLIT
    shell_probe = P[tri[zone]].reshape(-1, 3)
    shell_probe = shell_probe[shell_probe[:, 1] > Y_DECK_CUT + 0.01]
    box_front, box_rear = float(shell_probe[:, 0].max()), float(shell_probe[:, 0].min())
    chassis = clip_mesh(subset(mesh, zone), 1, Y_DECK_CUT, keep_below=True)
    body = merge(subset(mesh, ~zone), chassis)
    deck_sel = (body[0][:, 0] > -0.25) & (body[0][:, 0] < -0.11) & (np.abs(body[0][:, 2]) < 0.1) & (body[0][:, 1] > 0.12)
    deck_y = float(np.median(body[0][deck_sel, 1]))
    K = DECK_TARGET_M / deck_y
    log(f'货柜壳剔除: 前端 X={box_front:.4f} 后端 X={box_rear:.4f} 甲板 Y={deck_y:.4f} → 比例 {K:.4f} m/单位')

    # 2) 前后两部件精确平面切分（中段纯水平梁由前端 TelescopicSpine 规则几何替代）
    front = clip_mesh(body, 0, X_FRONT_CUT, keep_below=False)
    rear = clip_mesh(body, 0, X_REAR_CUT, keep_below=True)
    log(f'FrontTractor {len(front[0]):,} 顶点 / {len(front[3]):,} 面; RearBogie {len(rear[0]):,} 顶点 / {len(rear[3]):,} 面')

    # 3) 贴图：UV 掩码 → 1px 内缩 + 3px 抗锯齿残余黑边剥离 → 8 邻域均值迭代外扩 → Pull-Push
    all_uv = np.vstack([front[2], rear[2]])
    all_t = np.concatenate([front[3], rear[3] + len(front[2])])
    mask = raster_uv_mask(all_uv, all_t, TEX_SIZE)
    base = np.asarray(base_img.resize((TEX_SIZE, TEX_SIZE), Image.LANCZOS) if base_img.size[0] != TEX_SIZE else base_img)
    mr = np.asarray(mr_img.resize((TEX_SIZE, TEX_SIZE), Image.LANCZOS) if mr_img.size[0] != TEX_SIZE else mr_img)
    trusted0 = erode_trim(mask)
    trusted, n_fringe = strip_dark_fringe(trusted0, mask, base)
    log(f'UV 掩码覆盖 {mask.mean() * 100:.1f}% → 1px 内缩 {trusted0.mean() * 100:.1f}% → 剥离残余抗锯齿黑边 {n_fringe:,} px')
    mr_ref = refine_metal_rough(mr, base, trusted)
    filled, valid_after = dilate_mean_inpaint(np.concatenate([base, mr_ref], axis=2), trusted, DILATE_PX)
    base_f, mr_f = filled[..., :3], filled[..., 3:]
    bg_left = int(((base_f.max(2) <= 31) & ~mask).sum())
    log(f'8邻域均值外扩 {DILATE_PX}px 覆盖 {valid_after.mean() * 100:.1f}% → Pull-Push 补满；岛外残余纯黑底像素 {bg_left}')
    mr_small = np.asarray(Image.fromarray(mr_f).resize((MR_SIZE, MR_SIZE), Image.LANCZOS))
    base_png, mr_png = png_bytes(base_f), png_bytes(mr_small)
    log(f'BaseColor PNG {len(base_png) / 1e6:.1f}MB, MR PNG {len(mr_png) / 1e6:.1f}MB')

    # 4) 米制本地坐标：FrontTractor 原点=货柜前端面；RearBogie 原点=货柜后端面
    def to_local(m, x0):
        Pm = m[0].copy()
        Pm[:, 0] -= x0
        Pm *= K
        return Pm, m[1], m[2], m[3]

    fm, rm = to_local(front, box_front), to_local(rear, box_rear)
    spine = {
        'deckY': DECK_TARGET_M,
        'beamZ': round(0.0450 * K, 4), 'beamWidth': round(0.0200 * K, 4),
        'beamBottomY': round(0.0890 * K, 4),
        'railZ': round(0.1135 * K, 4), 'railUpperY': round(0.0895 * K, 4), 'railLowerY': round(0.0535 * K, 4),
        'railHeight': round(0.0130 * K, 4), 'railDepth': round(0.0070 * K, 4),
        'pipeZ': round(0.1050 * K, 4), 'pipeY': round(0.0925 * K, 4), 'wheelRadius': round(0.0500 * K, 4),
    }
    common = {'metersPerUnit': round(K, 6), 'spine': spine}
    parts = [
        ('FrontTractor', *fm, dict(common, anchor='containerFront', cutX=round((X_FRONT_CUT - box_front) * K, 4),
                                   axles=2, minX=float(fm[0][:, 0].min()), maxX=float(fm[0][:, 0].max()))),
        ('RearBogie', *rm, dict(common, anchor='containerRear', cutX=round((X_REAR_CUT - box_rear) * K, 4),
                                axles=2, minX=float(rm[0][:, 0].min()), maxX=float(rm[0][:, 0].max()))),
    ]
    extras = {'source': args.src.name, 'normalMap': 'removed (seam artifacts)', 'seamWeldedVertices': n_seam,
              'textureDilationPx': DILATE_PX, 'units': 'meters', 'up': '+Y', 'forward': '+X'}
    for out in outs:
        write_glb(out, parts, base_png, mr_png, extras)
        log(f'写出 {out} ({out.stat().st_size / 1e6:.1f}MB)')
    print(json.dumps({'FrontTractor.cutX': parts[0][5]['cutX'], 'RearBogie.cutX': parts[1][5]['cutX'], 'spine': spine}))


if __name__ == '__main__':
    main()
