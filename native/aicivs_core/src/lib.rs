//! 3D-AICIVS Rust 加速核（PyO3 扩展）。
//!
//! 用途：
//! - 以 **逐位等价** 的 f64 语义重写 `EMSSet.place` 的热路径：
//!   6 面切分 → 碎片过滤与去重死腔累计 → 增量 Dominance Pruning → 均衡上限截断；
//! - 纯函数、无全局状态、无 I/O，便于审计；Python 侧 `_accel` 选择器在导入失败或 ABI 不匹配时
//!   自动回退纯 Python 实现，因此加速核缺失不影响任何正确性。
//!
//! 输入/输出：
//! - 输入：`spaces`（极大空闲长方体列表，每项 (x0,y0,z0,x1,y1,z1)）、`box6` 占用盒、
//!   `min_dim` 碎片边长阈值、`min_vol` 碎片体积阈值、`max_spaces` 上限
//! - 输出：`(new_spaces, pruned_dead_vol_delta)`（顺序语义与 `EMSSet._place_py` 完全一致）
//!
//! 被谁调用：
//! - backend/solver_v2/engine/_accel、backend/solver_v2/engine/ems.py

use std::collections::HashSet;

use pyo3::prelude::*;

mod commit;

const EPS: f64 = 1e-6;

type Space = (f64, f64, f64, f64, f64, f64);

#[inline]
fn space_min_dim(s: &Space) -> f64 {
    (s.3 - s.0).min(s.4 - s.1).min(s.5 - s.2)
}

#[inline]
fn space_volume(s: &Space) -> f64 {
    (s.3 - s.0) * (s.4 - s.1) * (s.5 - s.2)
}

#[inline]
fn contains(outer: &Space, inner: &Space) -> bool {
    outer.0 <= inner.0 + EPS
        && outer.3 >= inner.3 - EPS
        && outer.1 <= inner.1 + EPS
        && outer.4 >= inner.4 - EPS
        && outer.2 <= inner.2 + EPS
        && outer.5 >= inner.5 - EPS
}

#[inline]
fn f64_key(value: f64) -> u64 {
    if value == 0.0 {
        0.0_f64.to_bits()
    } else {
        value.to_bits()
    }
}

#[inline]
fn space_key(s: &Space) -> [u64; 6] {
    [
        f64_key(s.0),
        f64_key(s.1),
        f64_key(s.2),
        f64_key(s.3),
        f64_key(s.4),
        f64_key(s.5),
    ]
}

#[inline]
fn round2(value: f64) -> f64 {
    // 与 CPython round(x, 2) 的 half-even 语义对齐（0.625 -> 0.62，避免截断排序漂移）
    let scaled = value * 100.0;
    let floor = scaled.floor();
    let frac = scaled - floor;
    let rounded = if frac > 0.5 {
        floor + 1.0
    } else if frac < 0.5 {
        floor
    } else if (floor as i64) % 2 == 0 {
        floor
    } else {
        floor + 1.0
    };
    rounded / 100.0
}

/// 去重累计被 min_dim/min_vol 剪枝丢弃的碎片空腔体积（与 Python `_accumulate_pruned` 等价）。
fn accumulate_pruned(mut pruned_new: Vec<Space>, unaffected: &[Space], kept_new: &[Space]) -> f64 {
    if pruned_new.is_empty() {
        return 0.0;
    }
    pruned_new.sort_by(|a, b| {
        let (va, vb) = (space_volume(a), space_volume(b));
        vb.partial_cmp(&va).unwrap_or(std::cmp::Ordering::Equal)
    });
    let mut counted: Vec<Space> = Vec::with_capacity(pruned_new.len());
    let mut dead_vol: f64 = 0.0;
    for cand in pruned_new {
        if unaffected.iter().any(|u| contains(u, &cand))
            || kept_new.iter().any(|k| contains(k, &cand))
        {
            continue;
        }
        if counted.iter().any(|p| contains(p, &cand)) {
            continue;
        }
        dead_vol += space_volume(&cand);
        counted.push(cand);
    }
    dead_vol
}

/// 放入占用盒并对相交 EMS 做 6 面切分 + 去包含剪枝 + 均衡截断（与 Python `EMSSet._place_py` 等价）。
#[pyfunction]
#[pyo3(signature = (spaces, box6, min_dim = 1e-3, min_vol = 0.0, max_spaces = 0))]
pub fn ems_place(
    spaces: Vec<Space>,
    box6: Space,
    min_dim: f64,
    min_vol: f64,
    max_spaces: i64,
) -> (Vec<Space>, f64) {
    let (bx0, by0, bz0, bx1, by1, bz1) = box6;
    let md = min_dim.max(EPS) - EPS;
    let mv = min_vol.max(0.0) - 1e-9;

    let mut unaffected: Vec<Space> = Vec::with_capacity(spaces.len());
    let mut raw_new: Vec<Space> = Vec::new();
    let mut pruned_new: Vec<Space> = Vec::new();

    for s in &spaces {
        let (sx0, sy0, sz0, sx1, sy1, sz1) = *s;
        if sx1 <= bx0 + EPS
            || sx0 >= bx1 - EPS
            || sy1 <= by0 + EPS
            || sy0 >= by1 - EPS
            || sz1 <= bz0 + EPS
            || sz0 >= bz1 - EPS
        {
            unaffected.push(*s);
            continue;
        }

        // 6 面切分：-X / +X / -Y / +Y / -Z / +Z
        let cuts: [(f64, Space); 6] = [
            (bx0 - sx0, (sx0, sy0, sz0, bx0, sy1, sz1)),
            (sx1 - bx1, (bx1, sy0, sz0, sx1, sy1, sz1)),
            (by0 - sy0, (sx0, sy0, sz0, sx1, by0, sz1)),
            (sy1 - by1, (sx0, by1, sz0, sx1, sy1, sz1)),
            (bz0 - sz0, (sx0, sy0, sz0, sx1, sy1, bz0)),
            (sz1 - bz1, (sx0, sy0, bz1, sx1, sy1, sz1)),
        ];
        for (span, cand) in cuts {
            if span <= EPS {
                continue;
            }
            let vol = space_volume(&cand);
            if span > md && space_min_dim(&cand) > md && vol > mv {
                raw_new.push(cand);
            } else if vol > 1e-9 {
                pruned_new.push(cand);
            }
        }
    }

    if raw_new.is_empty() {
        let pruned_vol = accumulate_pruned(pruned_new, &unaffected, &[]);
        return (unaffected, pruned_vol);
    }

    // 增量 Dominance Pruning：unaffected 不可能被 raw_new 包含，只需过滤新空间
    raw_new.sort_by(|a, b| {
        let (va, vb) = (space_volume(a), space_volume(b));
        vb.partial_cmp(&va).unwrap_or(std::cmp::Ordering::Equal)
    });
    let mut kept_new: Vec<Space> = Vec::with_capacity(raw_new.len());
    for cand in raw_new {
        if unaffected.iter().any(|u| contains(u, &cand)) {
            continue;
        }
        if kept_new.iter().any(|prev| contains(prev, &cand)) {
            continue;
        }
        kept_new.push(cand);
    }

    let pruned_vol = accumulate_pruned(pruned_new, &unaffected, &kept_new);

    let mut merged: Vec<Space> = unaffected;
    merged.extend(kept_new);
    let limit = if max_spaces <= 0 {
        usize::MAX
    } else {
        max_spaces as usize
    };
    if merged.len() > limit {
        // 均衡保留：一半配额保留最大体积空间（防止中后段大空间被截断），一半按靠内靠底保留
        let vol_quota = (limit / 2).max(1);
        let mut by_vol = merged.clone();
        by_vol.sort_by(|a, b| {
            let ka = (-space_volume(a), round2(a.0), round2(a.2));
            let kb = (-space_volume(b), round2(b.0), round2(b.2));
            ka.partial_cmp(&kb).unwrap_or(std::cmp::Ordering::Equal)
        });
        by_vol.truncate(vol_quota);

        let mut seen: HashSet<[u64; 6]> = by_vol.iter().map(space_key).collect();
        let mut by_front = merged;
        by_front.sort_by(|a, b| {
            let ka = (round2(a.0), round2(a.2), -space_volume(a));
            let kb = (round2(b.0), round2(b.2), -space_volume(b));
            ka.partial_cmp(&kb).unwrap_or(std::cmp::Ordering::Equal)
        });
        for sp in by_front {
            if by_vol.len() >= limit {
                break;
            }
            if seen.insert(space_key(&sp)) {
                by_vol.push(sp);
            }
        }
        return (by_vol, pruned_vol);
    }
    (merged, pruned_vol)
}

/// 返回加速核版本号，供 `_accel` 选择器与运维自检打印。
#[pyfunction]
pub fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn aicivs_core(_py: Python<'_>, m: &PyModule) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ems_place, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_class::<commit::CommitState>()?;
    Ok(())
}
