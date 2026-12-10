//! 位平面量化的分块点积：现状实现与待提速的高频调用段入口。
//!
//! 块布局：16 字节头（块数 u32 LE、每块权重个数 u32 LE、标志 u32 LE、
//! 前 12 字节按字节累加的校验值 u32 LE），随后逐块：
//! [块类型 u8][16 字节打包的 32 个 4 位有符号权重，先高半字节][32 字节 int8 激活]。
//! 块类型 0 是点积块，其它类型整块跳过并计数；激活值 -128 是哨兵，整块跳过并计数。
//! 每块的点积是 32 对「4 位有符号权重乘 int8 激活」的整数和。

use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;

// ---- 堆分配观测：记录本线程的新增峰值与分配次数 ----

thread_local! {
    static LIVE: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
    static ALLOCS: Cell<u64> = const { Cell::new(0) };
}

pub struct Tracker;

unsafe impl GlobalAlloc for Tracker {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc(layout);
        if !p.is_null() {
            count();
            bump(layout.size() as isize);
        }
        p
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        System.dealloc(ptr, layout);
        shrink(layout.size() as isize);
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        let p = System.realloc(ptr, layout, new_size);
        if !p.is_null() {
            count();
            bump(new_size as isize - layout.size() as isize);
        }
        p
    }
}

fn count() {
    let _ = ALLOCS.try_with(|c| c.set(c.get() + 1));
}

fn bump(d: isize) {
    let _ = LIVE.try_with(|live| {
        let n = live.get() + d;
        live.set(n);
        let _ = PEAK.try_with(|peak| {
            if n > peak.get() {
                peak.set(n);
            }
        });
    });
}

fn shrink(d: isize) {
    let _ = LIVE.try_with(|live| live.set(live.get() - d));
}

#[global_allocator]
static GLOBAL: Tracker = Tracker;

/// 一次调用的分配记账。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Mem {
    pub peak: usize,
    pub allocs: u64,
}

/// 在闭包执行期间记录本线程的新增分配峰值与分配次数。
pub fn measure<R>(f: impl FnOnce() -> R) -> (R, Mem) {
    let base = LIVE.with(|c| c.get());
    PEAK.with(|p| p.set(base));
    ALLOCS.with(|c| c.set(0));
    let r = f();
    let peak = PEAK.with(|p| p.get());
    let allocs = ALLOCS.with(|c| c.get());
    (r, Mem { peak: (peak - base).max(0) as usize, allocs })
}

pub const HEADER: usize = 16;
pub const BLOCK: usize = 49;
pub const NWEIGHTS: usize = 32;
pub const MAX_BLOCKS: u32 = 1_048_576;
pub const SENTINEL: i8 = -128;

// ---- 错误码 ----

#[repr(u32)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Code {
    /// 头部不足 16 字节。
    HeaderTooShort = 40001,
    /// 块数不在 1..=1048576、每块权重个数不是 32，或标志字段非零。
    HeaderFieldInvalid = 40002,
    /// 载荷字节数不等于块数乘 49。
    LengthMismatch = 40003,
    /// 头部校验值与前 12 字节不符。
    ChecksumMismatch = 40004,
    /// 输出缓冲小于块数。
    OutBufferTooSmall = 40005,
    /// 未知块类型：整块跳过并计数，本编号不入 Err。
    UnknownKind = 40006,
    /// 块内含哨兵激活：整块跳过并计数，本编号不入 Err。
    SentinelActivation = 40007,
}

/// 整块汇总：已收块数、跳过块数、已收权重个数、点积之和、块点积最小与最大。
/// 没有任何点积块时 min 取正无穷、max 取负无穷、total 取 0.0。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Report {
    pub blocks: u32,
    pub skipped: u32,
    pub weights: u64,
    pub total: f64,
    pub min: f64,
    pub max: f64,
}

/// 覆盖给定字节的按字节累加校验值（u32 回绕）。
pub fn checksum(bytes: &[u8]) -> u32 {
    let mut a: u32 = 0;
    for &b in bytes {
        a = a.wrapping_add(b as u32);
    }
    a
}

fn header(data: &[u8]) -> Result<(u32, u32), Code> {
    if data.len() < HEADER {
        return Err(Code::HeaderTooShort);
    }
    let nblocks = u32::from_le_bytes([data[0], data[1], data[2], data[3]]);
    let nw = u32::from_le_bytes([data[4], data[5], data[6], data[7]]);
    let flags = u32::from_le_bytes([data[8], data[9], data[10], data[11]]);
    let mut b = [0u8; 4];
    b.copy_from_slice(&data[12..16]);
    if checksum(&data[..12]) != u32::from_le_bytes(b) {
        return Err(Code::ChecksumMismatch);
    }
    if nblocks == 0 || nblocks > MAX_BLOCKS || nw as usize != NWEIGHTS || flags != 0 {
        return Err(Code::HeaderFieldInvalid);
    }
    Ok((nblocks, nw))
}

/// 把一个半字节按位拼回有符号四位整数（现状实现的做法）。
fn nibble_bitwise(byte: u8, high: bool) -> i64 {
    let mut v: u8 = 0;
    for k in 0..4u8 {
        let bit = if high { (byte >> (7 - k)) & 1 } else { (byte >> (3 - k)) & 1 };
        v = (v << 1) | bit;
    }
    if v >= 8 {
        v as i64 - 16
    } else {
        v as i64
    }
}

fn normalize(x: i64) -> f64 {
    let text = format!("{}", x);
    match text.trim().parse::<f64>() {
        Ok(v) => v,
        Err(_) => x as f64,
    }
}

/// 现状实现：每个半字节按位拼回，逐元素经十进制文本归一化后浮点累加。
pub fn baseline(data: &[u8], out: &mut [f64]) -> Result<Report, Code> {
    let (nblocks, nw) = header(data)?;
    let n = nblocks as usize;
    if out.len() < n {
        return Err(Code::OutBufferTooSmall);
    }
    if data.len() < HEADER + n * BLOCK {
        return Err(Code::LengthMismatch);
    }
    if data.len() != HEADER + n * BLOCK {
        return Err(Code::LengthMismatch);
    }
    let mut blocks = 0u32;
    let mut skipped = 0u32;
    let mut total = 0.0f64;
    let mut mn = f64::INFINITY;
    let mut mx = f64::NEG_INFINITY;
    for b in 0..n {
        let base = HEADER + b * BLOCK;
        let kind = data[base];
        let wbase = base + 1;
        let abase = wbase + 16;
        let mut w = [0i64; NWEIGHTS];
        for i in 0..NWEIGHTS {
            let byte = data[wbase + i / 2];
            w[i] = nibble_bitwise(byte, i % 2 == 0);
        }
        let mut dot = 0.0f64;
        let mut sentinel = false;
        for i in 0..NWEIGHTS {
            let a = data[abase + i] as i8;
            if a == SENTINEL {
                sentinel = true;
            }
            let wf = normalize(w[i]);
            let af = normalize(a as i64);
            dot += wf * af;
        }
        if kind != 0 || sentinel {
            skipped += 1;
            out[b] = 0.0;
            continue;
        }
        out[b] = dot;
        blocks += 1;
        total += dot;
        if dot < mn {
            mn = dot;
        }
        if dot > mx {
            mx = dot;
        }
    }
    let weights = blocks as u64 * nw as u64;
    Ok(Report { blocks, skipped, weights, total, min: mn, max: mx })
}

// ---- 待实现 ----

/// 一个点积块的整数结果，以及是否含哨兵激活。
///
/// 32 对乘积都是小整数（|w|≤8、|a|≤127，单项 |w·a|≤1016），按 8 条独立累加链
/// 相加后总和 ≤32512，远小于 2^53，故 `i64` 求和全程精确；转成 `f64` 也无舍入，
/// 与逐元素整数累加的参照逐位相同。
#[inline(always)]
fn dot_block(w: &[u8; 16], a: &[i8; 32]) -> (i64, bool) {
    let mut acc = [0i64; 8];
    let mut bad = false;
    // 先高半字节：权重 2i 在高四位、2i+1 在低四位。前 16 个权重压在前 8 字节，
    // 后 16 个压在后 8 字节，因此一次循环处理 4 对乘积。
    for k in 0..8 {
        let b0 = w[k] as i32;
        let b1 = w[k + 8] as i32;
        let hi0 = ((b0 >> 4) ^ 0x8) - 0x8;
        let lo0 = ((b0 & 0x0F) ^ 0x8) - 0x8;
        let hi1 = ((b1 >> 4) ^ 0x8) - 0x8;
        let lo1 = ((b1 & 0x0F) ^ 0x8) - 0x8;
        let a0 = a[2 * k] as i32;
        let a1 = a[2 * k + 1] as i32;
        let a2 = a[2 * k + 16] as i32;
        let a3 = a[2 * k + 17] as i32;
        bad |= (a0 == SENTINEL as i32) | (a1 == SENTINEL as i32)
            | (a2 == SENTINEL as i32) | (a3 == SENTINEL as i32);
        acc[k] += (hi0 * a0) as i64;
        acc[k] += (lo0 * a1) as i64;
        acc[k] += (hi1 * a2) as i64;
        acc[k] += (lo1 * a3) as i64;
    }
    let mut sum = 0i64;
    for v in acc {
        sum += v;
    }
    (sum, bad)
}

/// 返回整块汇总，并把每块点积写进 out（长度必须不小于块数；跳过块记 0）。
/// 错误码见 Code；未知类型与含哨兵激活的块按跳过处理，编号只用于计数口径。
///
/// 单次调用不申请任何堆内存：全部状态都在栈上，`out` 由调用方提供。
pub fn scan(data: &[u8], out: &mut [f64]) -> Result<Report, Code> {
    let (nblocks, nw) = header(data)?;
    let n = nblocks as usize;
    if out.len() < n {
        return Err(Code::OutBufferTooSmall);
    }
    if data.len() != HEADER + n * BLOCK {
        return Err(Code::LengthMismatch);
    }

    let mut blocks = 0u32;
    let mut skipped = 0u32;
    let mut total = 0.0f64;
    let mut mn = f64::INFINITY;
    let mut mx = f64::NEG_INFINITY;

    for (b, slot) in out.iter_mut().take(n).enumerate() {
        let rec = &data[HEADER + b * BLOCK..HEADER + b * BLOCK + BLOCK];
        let kind = rec[0];
        if kind != 0 {
            *slot = 0.0;
            skipped += 1;
            continue;
        }
        let mut w = [0u8; 16];
        w.copy_from_slice(&rec[1..17]);
        let mut a = [0i8; 32];
        for (dst, src) in a.iter_mut().zip(&rec[17..49]) {
            *dst = *src as i8;
        }
        let (dot, bad) = dot_block(&w, &a);
        if bad {
            *slot = 0.0;
            skipped += 1;
            continue;
        }
        let dot = dot as f64;
        *slot = dot;
        blocks += 1;
        total += dot;
        if dot < mn {
            mn = dot;
        }
        if dot > mx {
            mx = dot;
        }
    }

    let weights = blocks as u64 * nw as u64;
    Ok(Report { blocks, skipped, weights, total, min: mn, max: mx })
}
