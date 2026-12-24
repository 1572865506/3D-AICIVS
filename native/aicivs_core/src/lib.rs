//! 3D-AICIVS Rust 加速核（PyO3 扩展）。
//!
//! 用途：
//! - 以 **逐位等价** 的 f64 语义重写 `EMSSet.place` 的热路径：
//!   6 面切分 → 碎片过滤 → 增量 Dominance Pruning → 上限截断；
//! - 纯函数、无全局状态、无 I/O，便于审计；Python 侧 `_accel` 选择器在导入失败时
//!   自动回退纯 Python 实现，因此加速核缺失不影响任何正确性。
//!
//! 输入/输出：
//! - 输入：`spaces`（极大空闲长方体列表，每项 (x0,y0,z0,x1,y1,z1)）、`box6` 占用盒、
//!   `min_dim` 碎片边长阈值、`min_vol` 碎片体积阈值
//! - 输出：切分并剪枝后的新空间列表（顺序语义与 Python 版完全一致）
//!
//! 被谁调用：
//! - backend/solver_v2/engine/_accel、backend/solver_v2/engine/ems.py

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

/// 放入占用盒并对相交 EMS 做 6 面切分 + 去包含剪枝（与 Python `EMSSet.place` 等价）。
#[pyfunction]
#[pyo3(signature = (spaces, box6, min_dim = 1e-3, min_vol = 0.0, max_spaces = 0))]
pub fn ems_place(
    spaces: Vec<Space>,
    box6: Space,
    min_dim: f64,
    min_vol: f64,
    max_spaces: i64,
) -> Vec<Space> {
    let (bx0, by0, bz0, bx1, by1, bz1) = box6;
    let md = min_dim.max(EPS) - EPS;
    let mv = min_vol.max(0.0) - 1e-9;

    let mut unaffected: Vec<Space> = Vec::with_capacity(spaces.len());
    let mut raw_new: Vec<Space> = Vec::new();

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

        let mut push = |cand: Space| {
            if space_min_dim(&cand) > md && space_volume(&cand) > mv {
                raw_new.push(cand);
            }
        };
        if bx0 - sx0 > md {
            push((sx0, sy0, sz0, bx0, sy1, sz1));
        }
        if sx1 - bx1 > md {
            push((bx1, sy0, sz0, sx1, sy1, sz1));
        }
        if by0 - sy0 > md {
            push((sx0, sy0, sz0, sx1, by0, sz1));
        }
        if sy1 - by1 > md {
            push((sx0, by1, sz0, sx1, sy1, sz1));
        }
        if bz0 - sz0 > md {
            push((sx0, sy0, sz0, sx1, sy1, bz0));
        }
        if sz1 - bz1 > md {
            push((sx0, sy0, bz1, sx1, sy1, sz1));
        }
    }

    if raw_new.is_empty() {
        return unaffected;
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

    let mut merged: Vec<Space> = unaffected;
    merged.extend(kept_new);
    let limit = if max_spaces <= 0 { i64::MAX } else { max_spaces } as usize;
    if merged.len() > limit {
        merged.sort_by(|a, b| {
            let ka = (round2(a.0), round2(a.2), -space_volume(a));
            let kb = (round2(b.0), round2(b.2), -space_volume(b));
            ka.partial_cmp(&kb).unwrap_or(std::cmp::Ordering::Equal)
        });
        merged.truncate(limit);
    }
    merged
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
