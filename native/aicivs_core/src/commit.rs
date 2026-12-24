//! `PlacementState.try_commit_block` 的 Rust 逐位等价实现（提交校验热路径）。
//!
//! 语义严格对齐 `backend/solver_v2/engine/construct.py`：
//! `try_commit_block` / `_chk` / `_lifo_ok` / `_has_fwd_sup` / `_query` / `_add_meta`。
//! 所有容差、比较顺序、累加顺序与 Python 侧逐一镜像，保证 `AICIVS_ACCEL=auto|off`
//! 的整解 placements / score 哈希完全一致（由 tests/test_accel_parity.py 守护）。

use pyo3::prelude::*;
use std::collections::{HashMap, HashSet};

const TOL: f64 = 1e-4;
const Z_TOL: f64 = 1e-3;
const LIFO_Z_TOL: f64 = 0.02;
const BUCKET_W: f64 = 1.0;

type MetaNum = (f64, f64, f64, f64, f64, f64, f64, f64, f64, f64, f64);
type MetaInt = (i64, i64, i64, i64, i64, i64);
type MetaStr = (String, String, Vec<String>);
type MetaPack = (MetaNum, MetaInt, MetaStr);

type ItemGeom = (f64, f64, f64, f64, f64, f64);
type ItemNum = (f64, f64, f64, f64, f64, f64);
type ItemInt = (i64, i64);
type ItemFlagA = (bool, bool, bool, bool, bool, bool, bool, bool);
type ItemFlagB = (bool, bool, bool, bool, bool, bool, bool);
type ItemStr = (String, String, Vec<String>);
type ItemPack = (ItemGeom, ItemNum, ItemInt, ItemFlagA, ItemFlagB, ItemStr);

#[derive(Clone)]
pub struct Meta {
    pub x0: f64,
    pub y0: f64,
    pub z0: f64,
    pub x1: f64,
    pub y1: f64,
    pub z1: f64,
    pub weight: f64,
    pub sku_id: String,
    pub is_fragile: bool,
    pub allow_top: bool,
    pub max_bearing: f64,  // <0 表示 None
    pub max_pressure: f64, // <0 表示 None
    pub max_layers: i64,   // <0 表示 None
    pub layer_idx: i64,
    pub top_load: f64,
    pub seg_tag: Option<String>,
    pub incompat: Vec<String>,
    pub min_sep: f64,
    pub unload_stop: i64, // <0 表示 None
    pub is_heavy: bool,
}

#[derive(Clone)]
struct Item {
    lx: f64,
    ly: f64,
    lz: f64,
    odx: f64,
    ody: f64,
    odz: f64,
    weight: f64,
    max_bearing: f64,
    max_pressure: f64,
    max_layers: i64,
    min_support: f64,
    max_lift: f64,
    min_sep: f64,
    unload_stop: i64,
    is_upright: bool,
    is_fragile: bool,
    is_heavy: bool,
    allow_upright: bool,
    allow_flat: bool,
    allow_side: bool,
    must_floor: bool,
    floor_only_zone: bool,
    target_door: bool,
    door_seal: bool,
    allow_top: bool,
    door_forbidden: bool,
    rear_forbidden: bool,
    has_zone_policy: bool,
    zone_allowed_door: bool,
    sku_id: String,
    seg_tag: Option<String>,
    incompat: Vec<String>,
}

struct Support {
    is_staged: bool,
    ref_idx: usize,
    overlap: f64,
    meta: Meta,
}

struct Acc {
    sup_area: f64,
    same_bl: i64,
    supporters: Vec<Support>,
}

fn meta_from_pack(pack: MetaPack) -> Meta {
    let (num, ints, strings) = pack;
    Meta {
        x0: num.0,
        y0: num.1,
        z0: num.2,
        x1: num.3,
        y1: num.4,
        z1: num.5,
        weight: num.6,
        max_bearing: num.7,
        max_pressure: num.8,
        min_sep: num.9,
        top_load: num.10,
        max_layers: ints.0,
        layer_idx: ints.1,
        unload_stop: ints.2,
        is_fragile: ints.3 != 0,
        allow_top: ints.4 != 0,
        is_heavy: ints.5 != 0,
        sku_id: strings.0,
        seg_tag: if strings.1.is_empty() { None } else { Some(strings.1) },
        incompat: strings.2,
    }
}

fn item_from_pack(pack: ItemPack) -> Item {
    let (geom, num, ints, fa, fb, strings) = pack;
    Item {
        lx: geom.0,
        ly: geom.1,
        lz: geom.2,
        odx: geom.3,
        ody: geom.4,
        odz: geom.5,
        weight: num.0,
        max_bearing: num.1,
        max_pressure: num.2,
        min_support: num.3,
        max_lift: num.4,
        min_sep: num.5,
        max_layers: ints.0,
        unload_stop: ints.1,
        is_upright: fa.0,
        is_fragile: fa.1,
        is_heavy: fa.2,
        allow_upright: fa.3,
        allow_flat: fa.4,
        allow_side: fa.5,
        must_floor: fa.6,
        floor_only_zone: fa.7,
        target_door: fb.0,
        door_seal: fb.1,
        allow_top: fb.2,
        door_forbidden: fb.3,
        rear_forbidden: fb.4,
        has_zone_policy: fb.5,
        zone_allowed_door: fb.6,
        sku_id: strings.0,
        seg_tag: if strings.1.is_empty() { None } else { Some(strings.1) },
        incompat: strings.2,
    }
}

/// 多站 LIFO 实时硬门禁（镜像 Python `_lifo_ok`）。
fn lifo_ok(x0: f64, y0: f64, z0: f64, x1: f64, y1: f64, z1: f64, s_c: i64, m: &Meta) -> bool {
    if m.unload_stop < 0 || s_c == m.unload_stop {
        return true;
    }
    let (lx0, ly0, lz0, lx1, ly1, lz1, ex0, ey0, ez0, ex1, ey1, ez1) = if s_c > m.unload_stop {
        (x0, y0, z0, x1, y1, z1, m.x0, m.y0, m.z0, m.x1, m.y1, m.z1)
    } else {
        (m.x0, m.y0, m.z0, m.x1, m.y1, m.z1, x0, y0, z0, x1, y1, z1)
    };
    if lx0 > ex1 + 1e-3 {
        return false;
    }
    let oy = ly1.min(ey1) - ly0.max(ey0);
    let oz = lz1.min(ez1) - lz0.max(ez0);
    if oy > 1e-3 && oz > 1e-3 && lx1 > ex0 + 1e-3 {
        return false;
    }
    !(oy > 1e-3 && (lx1.min(ex1) - lx0.max(ex0)) > 1e-3 && lz0 >= ez1 - LIFO_Z_TOL)
}

/// 单箱体对既有 meta 的硬约束校验（镜像 Python `_chk` + 支撑/承重累加）。
fn check_meta(
    it: &Item,
    x0: f64,
    y0: f64,
    z0: f64,
    x1: f64,
    y1: f64,
    z1: f64,
    m: &Meta,
    acc: &mut Acc,
    is_staged: bool,
    ref_idx: usize,
) -> bool {
    if x0 < m.x1 - TOL
        && x1 > m.x0 + TOL
        && y0 < m.y1 - TOL
        && y1 > m.y0 + TOL
        && z0 < m.z1 - TOL
        && z1 > m.z0 + TOL
    {
        return false;
    }
    let seg_hit = it
        .seg_tag
        .as_ref()
        .map(|s| m.incompat.iter().any(|t| t == s))
        .unwrap_or(false)
        || m
            .seg_tag
            .as_ref()
            .map(|s| it.incompat.iter().any(|t| t == s))
            .unwrap_or(false);
    if seg_hit {
        let gx = 0.0f64.max(m.x0 - x1).max(x0 - m.x1);
        let gy = 0.0f64.max(m.y0 - y1).max(y0 - m.y1);
        let gz = 0.0f64.max(m.z0 - z1).max(z0 - m.z1);
        if (gx * gx + gy * gy + gz * gz).sqrt() < it.min_sep.max(m.min_sep) - TOL {
            return false;
        }
    }
    if z0 > 1e-3 && (z0 - m.z1).abs() <= Z_TOL {
        let ox = x1.min(m.x1) - x0.max(m.x0);
        let oy = y1.min(m.y1) - y0.max(m.y0);
        if ox > 1e-4 && oy > 1e-4 {
            if !m.allow_top || (m.is_fragile && (it.is_heavy || it.weight > m.weight * 1.4)) {
                return false;
            }
            if it.weight >= 12.0 && m.weight > 1e-6 && it.weight > m.weight * 1.4 {
                return false;
            }
            acc.sup_area += ox * oy;
            if m.sku_id == it.sku_id {
                acc.same_bl = acc.same_bl.max(m.layer_idx);
            }
            acc.supporters.push(Support {
                is_staged,
                ref_idx,
                overlap: ox * oy,
                meta: m.clone(),
            });
        }
    }
    if m.z0 > 1e-3 && (m.z0 - z1).abs() <= 0.0205 {
        let ox = x1.min(m.x1) - x0.max(m.x0);
        let oy = y1.min(m.y1) - y0.max(m.y0);
        if ox > 1e-4 && oy > 1e-4 {
            if !it.allow_top
                || (it.is_fragile && (m.is_heavy || m.weight > it.weight * 1.4))
                || (m.weight >= 12.0 && it.weight > 1e-6 && m.weight > it.weight * 1.4)
            {
                return false;
            }
        }
    }
    true
}

#[pyclass]
#[derive(Clone)]
pub struct CommitState {
    lx: f64,
    ly: f64,
    eff_lz: f64,
    door_start: f64,
    rear_len: f64,
    has_door_skus: bool,
    has_multistop: bool,
    metas: Vec<Meta>,
    stop_indices: Vec<usize>,
    buckets: HashMap<i64, Vec<usize>>,
}

impl CommitState {
    fn push_meta(&mut self, m: Meta) {
        let idx = self.metas.len();
        if m.unload_stop >= 0 {
            self.stop_indices.push(idx);
        }
        let bx0 = (m.x0 / BUCKET_W).floor() as i64;
        let bx1 = (m.x1 / BUCKET_W).floor() as i64;
        for b in bx0..=bx1 {
            self.buckets.entry(b).or_default().push(idx);
        }
        self.metas.push(m);
    }

    fn query(&self, x0: f64, x1: f64, pad: f64) -> Vec<usize> {
        let lo = ((x0 - pad) / BUCKET_W).floor() as i64;
        let hi = ((x1 + pad) / BUCKET_W).floor() as i64;
        let mut seen: HashSet<usize> = HashSet::new();
        let mut out: Vec<usize> = Vec::new();
        for b in lo..=hi {
            if let Some(list) = self.buckets.get(&b) {
                for &idx in list {
                    if seen.insert(idx) {
                        out.push(idx);
                    }
                }
            }
        }
        out
    }

    fn has_fwd_sup(&self, x1: f64, y0: f64, y1: f64, z0: f64, z1: f64, extra: &[Meta]) -> bool {
        let my = 0.20 * (y1 - y0) - TOL;
        let mz = 0.20 * (z1 - z0) - TOL;
        for i in self.query(x1 - 0.04, x1 + 0.04, 0.0) {
            let m = &self.metas[i];
            if (m.x0 - x1).abs() <= 0.03
                && (y1.min(m.y1) - y0.max(m.y0)) >= my
                && (z1.min(m.z1) - z0.max(m.z0)) >= mz
            {
                return true;
            }
        }
        for m in extra {
            if (m.x0 - x1).abs() <= 0.03
                && (y1.min(m.y1) - y0.max(m.y0)) >= my
                && (z1.min(m.z1) - z0.max(m.z0)) >= mz
            {
                return true;
            }
        }
        false
    }
}

#[pymethods]
impl CommitState {
    #[new]
    fn new(
        container: (f64, f64, f64, f64, f64, bool, bool),
        metas: Vec<MetaPack>,
        stop_indices: Vec<usize>,
    ) -> Self {
        let mut state = CommitState {
            lx: container.0,
            ly: container.1,
            eff_lz: container.2,
            door_start: container.3,
            rear_len: container.4,
            has_door_skus: container.5,
            has_multistop: container.6,
            metas: Vec::with_capacity(metas.len()),
            stop_indices: Vec::new(),
            buckets: HashMap::new(),
        };
        for pack in metas {
            state.push_meta(meta_from_pack(pack));
        }
        if !stop_indices.is_empty() {
            state.stop_indices = stop_indices;
        }
        state
    }

    fn clone_state(&self) -> CommitState {
        self.clone()
    }

    fn add_meta(&mut self, pack: MetaPack) {
        self.push_meta(meta_from_pack(pack));
    }

    /// 返回 `(ok, staged, load_deltas)`：
    /// - `staged`：每箱体 `(x0,y0,z0,x1,y1,z1,layer_idx,top_load)`（已应用 staged 承重累加）；
    /// - `load_deltas`：既有 meta 的 `(index, delta)` 承重增量（调用方负责回加）。
    fn commit_block(
        &mut self,
        items: Vec<ItemPack>,
        ems: (f64, f64, f64, f64),
        by0: f64,
        strict_tipping: bool,
    ) -> PyResult<(bool, Vec<(f64, f64, f64, f64, f64, f64, i64, f64)>, Vec<(usize, f64)>)> {
        let (bx0, _ems_y0, bz0, _ems_y1) = ems;
        let parsed: Vec<Item> = items.into_iter().map(item_from_pack).collect();
        let mut staged: Vec<Meta> = Vec::new();
        let mut staged_out: Vec<(f64, f64, f64, f64, f64, f64, i64, f64)> = Vec::new();
        let mut load_d: HashMap<usize, f64> = HashMap::new();
        let mut st_d: HashMap<usize, f64> = HashMap::new();

        for it in &parsed {
            let x0 = bx0 + it.lx;
            let y0 = by0 + it.ly;
            let z0 = bz0 + it.lz;
            let x1 = x0 + it.odx;
            let y1 = y0 + it.ody;
            let z1 = z0 + it.odz;
            if x0 < -TOL
                || y0 < -TOL
                || z0 < -TOL
                || x1 > self.lx + TOL
                || y1 > self.ly + TOL
                || z1 > self.eff_lz + TOL
            {
                return Ok((false, Vec::new(), Vec::new()));
            }
            if it.allow_upright && !it.allow_flat && !it.allow_side && !it.is_upright {
                return Ok((false, Vec::new(), Vec::new()));
            }
            if z0 > 1e-3 && (it.must_floor || it.floor_only_zone) {
                return Ok((false, Vec::new(), Vec::new()));
            }
            if (it.door_forbidden && x1 > self.door_start + TOL)
                || (it.rear_forbidden && x0 <= self.rear_len + TOL)
            {
                return Ok((false, Vec::new(), Vec::new()));
            }
            if self.has_door_skus
                && x1 > self.door_start + TOL
                && !it.target_door
                && !it.door_seal
                && (!it.has_zone_policy || !it.zone_allowed_door)
            {
                return Ok((false, Vec::new(), Vec::new()));
            }
            if it.max_lift >= 0.0 && z0 > it.max_lift + TOL {
                return Ok((false, Vec::new(), Vec::new()));
            }
            if self.has_multistop && it.unload_stop >= 0 {
                for mi in self.stop_indices.clone() {
                    if !lifo_ok(x0, y0, z0, x1, y1, z1, it.unload_stop, &self.metas[mi]) {
                        return Ok((false, Vec::new(), Vec::new()));
                    }
                }
                for m in &staged {
                    if !lifo_ok(x0, y0, z0, x1, y1, z1, it.unload_stop, m) {
                        return Ok((false, Vec::new(), Vec::new()));
                    }
                }
            }

            let mut acc = Acc {
                sup_area: 0.0,
                same_bl: 0,
                supporters: Vec::new(),
            };
            let pad = if it.seg_tag.is_some() || !it.incompat.is_empty() {
                it.min_sep.max(0.05)
            } else {
                0.0
            };
            for mi in self.query(x0, x1, pad) {
                if !check_meta(it, x0, y0, z0, x1, y1, z1, &self.metas[mi], &mut acc, false, mi) {
                    return Ok((false, Vec::new(), Vec::new()));
                }
            }
            for (si, m) in staged.iter().enumerate() {
                if !check_meta(it, x0, y0, z0, x1, y1, z1, m, &mut acc, true, si) {
                    return Ok((false, Vec::new(), Vec::new()));
                }
            }

            let area = (it.odx * it.ody).max(1e-9);
            let mut layer_idx: i64 = 1;
            if z0 > 1e-3 {
                if acc.sup_area / area < 0.70f64.max(it.min_support) - 1e-4 {
                    return Ok((false, Vec::new(), Vec::new()));
                }
                layer_idx = acc.same_bl + 1;
                if it.max_layers >= 0 && layer_idx > it.max_layers {
                    return Ok((false, Vec::new(), Vec::new()));
                }
                for sup in &acc.supporters {
                    let share = it.weight * (sup.overlap / acc.sup_area.max(1e-9));
                    let prev = if sup.is_staged {
                        st_d.get(&sup.ref_idx).copied().unwrap_or(0.0)
                    } else {
                        load_d.get(&sup.ref_idx).copied().unwrap_or(0.0)
                    };
                    let m = &sup.meta;
                    let new_load = m.top_load + prev + share;
                    if (m.max_bearing >= 0.0 && new_load > m.max_bearing + 1e-4)
                        || (m.max_pressure >= 0.0
                            && new_load / ((m.x1 - m.x0) * (m.y1 - m.y0)).max(1e-6)
                                > m.max_pressure + 1e-4)
                    {
                        return Ok((false, Vec::new(), Vec::new()));
                    }
                    let bucket = if sup.is_staged { &mut st_d } else { &mut load_d };
                    *bucket.entry(sup.ref_idx).or_insert(0.0) += share;
                }
            }

            let meta = Meta {
                x0,
                y0,
                z0,
                x1,
                y1,
                z1,
                weight: it.weight,
                sku_id: it.sku_id.clone(),
                is_fragile: it.is_fragile,
                allow_top: it.allow_top,
                max_bearing: it.max_bearing,
                max_pressure: it.max_pressure,
                max_layers: it.max_layers,
                layer_idx,
                top_load: 0.0,
                seg_tag: it.seg_tag.clone(),
                incompat: it.incompat.clone(),
                min_sep: it.min_sep,
                unload_stop: it.unload_stop,
                is_heavy: it.is_heavy,
            };
            staged.push(meta.clone());
            staged_out.push((x0, y0, z0, x1, y1, z1, layer_idx, meta.top_load));
        }

        if strict_tipping {
            for m in &staged {
                if m.x1 < self.lx - 0.04 - TOL
                    && 2.0 * (m.x1 - m.x0) < 1.5 * (m.z1 - m.z0) - TOL
                    && !self.has_fwd_sup(m.x1, m.y0, m.y1, m.z0, m.z1, &staged)
                {
                    return Ok((false, Vec::new(), Vec::new()));
                }
            }
        }

        for (idx, delta) in &load_d {
            self.metas[*idx].top_load += delta;
        }
        let mut staged_out: Vec<(f64, f64, f64, f64, f64, f64, i64, f64)> = staged_out
            .into_iter()
            .enumerate()
            .map(|(i, mut row)| {
                if let Some(delta) = st_d.get(&i) {
                    row.7 += delta;
                }
                row
            })
            .collect();
        for (i, mut m) in staged.into_iter().enumerate() {
            if let Some(delta) = st_d.get(&i) {
                m.top_load += delta;
            }
            let top = m.top_load;
            self.push_meta(m);
            if let Some(row) = staged_out.get_mut(i) {
                row.7 = top;
            }
        }
        let load_vec: Vec<(usize, f64)> = load_d.into_iter().collect();
        Ok((true, staged_out, load_vec))
    }
}
