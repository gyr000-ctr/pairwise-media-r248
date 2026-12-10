use std::time::Instant;

use q25_bitmul::{baseline, checksum, measure, scan, Report, BLOCK, NWEIGHTS};

fn xorshift(state: &mut u64) -> u64 {
    let mut x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    x
}

fn block(weights: &[i64], acts: &[i8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(BLOCK);
    out.push(0u8);
    let mut packed = [0u8; 16];
    for i in 0..NWEIGHTS {
        let v = (weights[i] as u8) & 0x0F;
        if i % 2 == 0 {
            packed[i / 2] |= v << 4;
        } else {
            packed[i / 2] |= v;
        }
    }
    out.extend_from_slice(&packed);
    for a in acts {
        out.push(*a as u8);
    }
    out
}

fn dataset(n: usize, seed: u64) -> Vec<u8> {
    let mut st = seed | 1;
    let mut body: Vec<u8> = Vec::with_capacity(n * BLOCK);
    for _ in 0..n {
        let mut w = [0i64; NWEIGHTS];
        let mut a = [0i8; NWEIGHTS];
        for i in 0..NWEIGHTS {
            w[i] = (xorshift(&mut st) % 16) as i64 - 8;
            a[i] = (xorshift(&mut st) % 255) as i8;
        }
        body.extend_from_slice(&block(&w, &a));
    }
    let mut out = Vec::new();
    out.extend_from_slice(&(n as u32).to_le_bytes());
    out.extend_from_slice(&(NWEIGHTS as u32).to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    let mut head = [0u8; 12];
    head.copy_from_slice(&out[..12]);
    out.extend_from_slice(&checksum(&head).to_le_bytes());
    out.extend_from_slice(&body);
    out
}

fn main() {
    let n = 8192usize;
    let d = dataset(n, 17);
    let mut want = vec![0.0f64; n];
    let t0 = Instant::now();
    let base = baseline(&d, &mut want).unwrap();
    let tb = t0.elapsed().as_secs_f64();

    let mut buf = vec![0.0f64; n];
    let mut tn = f64::INFINITY;
    let mut peak = 0usize;
    let mut allocs = 0u64;
    let mut rep = Report { blocks: 0, skipped: 0, weights: 0, total: 0.0, min: 0.0, max: 0.0 };
    for _ in 0..3 {
        let t0 = Instant::now();
        let (r, mem) = measure(|| scan(&d, &mut buf).unwrap());
        let dt = t0.elapsed().as_secs_f64();
        if dt < tn {
            tn = dt;
        }
        peak = mem.peak;
        allocs = mem.allocs;
        rep = r;
    }
    println!(
        "bitmul bytes={} blocks={} base_ms={:.3} scan_ms={:.3} Mblock_per_s={:.3}",
        d.len(),
        rep.blocks,
        tb * 1e3,
        tn * 1e3,
        (rep.blocks as f64 / tn) / 1e6
    );
    println!(
        "bitmul ratio={:.2}x peak_extra={} B allocs={} total={:.17e} base_total={:.17e}",
        tb / tn.max(1e-9),
        peak,
        allocs,
        rep.total,
        base.total
    );
    for (name, m) in [("4KB", 85usize), ("1MB", 21_845), ("4MB", 87_381)] {
        let d = dataset(m, 29 + m as u64);
        let mut buf = vec![0.0f64; m];
        let t0 = Instant::now();
        let (r, mem) = measure(|| scan(&d, &mut buf).unwrap());
        let dt = t0.elapsed().as_secs_f64();
        println!(
            "bitmul {} bytes={} blocks={} rate={:.3} Mblock/s allocs={} peak={}",
            name,
            d.len(),
            r.blocks,
            (r.blocks as f64 / dt) / 1e6,
            mem.allocs,
            mem.peak
        );
    }
}
