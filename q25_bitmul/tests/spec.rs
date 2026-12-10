use std::time::Instant;

use q25_bitmul::{
    baseline, checksum, measure, scan, Code, Report, BLOCK, HEADER, MAX_BLOCKS, NWEIGHTS, SENTINEL,
};

fn block(kind: u8, weights: &[i64], acts: &[i8]) -> Vec<u8> {
    assert_eq!(weights.len(), NWEIGHTS);
    assert_eq!(acts.len(), NWEIGHTS);
    let mut out = Vec::with_capacity(BLOCK);
    out.push(kind);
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

fn block_of(nblocks: u32, nw: u32, flags: u32, body: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(&nblocks.to_le_bytes());
    out.extend_from_slice(&nw.to_le_bytes());
    out.extend_from_slice(&flags.to_le_bytes());
    let mut head = [0u8; 12];
    head.copy_from_slice(&out[..12]);
    out.extend_from_slice(&checksum(&head).to_le_bytes());
    out.extend_from_slice(body);
    out
}

fn reseal(data: &mut [u8]) {
    let mut head = [0u8; 12];
    head.copy_from_slice(&data[..12]);
    let c = checksum(&head);
    data[12..16].copy_from_slice(&c.to_le_bytes());
}

fn xorshift(state: &mut u64) -> u64 {
    let mut x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    x
}

fn sig_weights(n: usize, seed: u64) -> Vec<i64> {
    let mut st = seed | 1;
    let mut out = Vec::with_capacity(n);
    for _ in 0..n {
        out.push((xorshift(&mut st) % 16) as i64 - 8);
    }
    out
}

fn acts(n: usize, seed: u64) -> Vec<i8> {
    let mut st = seed | 1;
    let mut out = Vec::with_capacity(n);
    for _ in 0..n {
        out.push((xorshift(&mut st) % 255) as i8);
    }
    out
}

fn close(a: f64, b: f64) -> bool {
    (a - b).abs() <= 1e-12 * a.abs().max(b.abs()).max(1e-300)
}

fn same(a: Report, b: Report, tag: &str) {
    assert_eq!(a.blocks, b.blocks, "{} 已收块数不一致", tag);
    assert_eq!(a.skipped, b.skipped, "{} 跳过块数不一致", tag);
    assert_eq!(a.weights, b.weights, "{} 已收权重个数不一致", tag);
    assert!(close(a.total, b.total), "{} 合计 {} 与 {} 不一致", tag, a.total, b.total);
    assert!(a.min == b.min, "{} 最小值 {} 与 {} 不一致", tag, a.min, b.min);
    assert!(a.max == b.max, "{} 最大值 {} 与 {} 不一致", tag, a.max, b.max);
}

fn run_both(data: &[u8]) -> (Report, Vec<f64>, Report, Vec<f64>) {
    let n = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let mut got = vec![0.0f64; n];
    let mut want = vec![0.0f64; n];
    let r1 = scan(data, &mut got).expect("待实现入口返回错误");
    let r2 = baseline(data, &mut want).expect("现状实现返回错误");
    (r1, got, r2, want)
}

fn check_block(data: &[u8], tag: &str) {
    let (r1, got, r2, want) = run_both(data);
    same(r1, r2, tag);
    for i in 0..got.len() {
        assert!(close(got[i], want[i]), "{} 第 {} 块点积 {} 与 {} 不一致", tag, i, got[i], want[i]);
    }
}

fn code_of(data: &[u8]) -> u32 {
    let n = if data.len() >= 16 {
        u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize
    } else {
        1
    };
    let mut out = vec![0.0f64; n.max(1).min(1 << 22)];
    match scan(data, &mut out) {
        Err(c) => c as u32,
        Ok(r) => panic!("期望报错，实际返回 {:?}", r),
    }
}

/// 与待实现入口无关的 128 位整数精确参照：逐块按位取半字节后整数累加。
fn exact_total(data: &[u8]) -> (i128, u32, u32) {
    let n = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let mut total: i128 = 0;
    let mut blocks = 0u32;
    let mut skipped = 0u32;
    for b in 0..n {
        let base = HEADER + b * BLOCK;
        if data[base] != 0 {
            skipped += 1;
            continue;
        }
        let wbase = base + 1;
        let abase = wbase + 16;
        let mut acc: i64 = 0;
        let mut bad = false;
        for i in 0..NWEIGHTS {
            let a = data[abase + i] as i8;
            if a == SENTINEL {
                bad = true;
                break;
            }
            let byte = data[wbase + i / 2];
            let nib = if i % 2 == 0 { byte >> 4 } else { byte & 0x0F };
            let w = if nib >= 8 { nib as i64 - 16 } else { nib as i64 };
            acc += w * a as i64;
        }
        if bad {
            skipped += 1;
            continue;
        }
        blocks += 1;
        total += acc as i128;
    }
    (total, blocks, skipped)
}

// ---- 一、块组合 ----

#[test]
fn single_and_multi_block() {
    let one = block_of(
        1,
        NWEIGHTS as u32,
        0,
        &block(0, &[1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6, 7, -7, 8, -8,
                    1, 0, -1, 0, 2, 0, -2, 0, 3, 0, -3, 0, 4, 0, -4, 0],
               &[1, 2, 3, 4, 5, 6, 7, 8, -1, -2, -3, -4, -5, -6, -7, -8,
                 9, 10, 11, 12, -9, -10, -11, -12, 13, 14, 15, 16, -13, -14, -15, -16]),
    );
    check_block(&one, "单块");
    let three = block_of(
        3,
        NWEIGHTS as u32,
        0,
        &[block(0, &sig_weights(32, 3), &acts(32, 5)),
          block(0, &sig_weights(32, 7), &acts(32, 11)),
          block(0, &sig_weights(32, 13), &acts(32, 17))].concat(),
    );
    check_block(&three, "三块");
}

#[test]
fn nibble_order_and_signed_range() {
    // 先高半字节：第 0 个权重在字节高四位，第 1 个在低四位
    let mut weights = [0i64; NWEIGHTS];
    weights[0] = -8;
    weights[1] = 7;
    let data = block_of(1, NWEIGHTS as u32, 0, &block(0, &weights, &[1i8; NWEIGHTS]));
    let (r, got, _r2, _want) = run_both(&data);
    assert_eq!(r.blocks, 1);
    assert_eq!(got[0], -1.0, "先高半字节的打包顺序不对：{}", got[0]);
    assert!(data[HEADER + 1] == 0x87, "打包字节应为 0x87，实际 {:02x}", data[HEADER + 1]);

    // 权重覆盖 -8..7 全部取值，激活取极值
    let mut all = Vec::new();
    for k in 0..16i64 {
        let mut w = [0i64; NWEIGHTS];
        for i in 0..NWEIGHTS {
            w[i] = (k - 8) as i64;
        }
        all.push(block(0, &w, &acts(32, 100 + k as u64)));
    }
    check_block(&block_of(16, NWEIGHTS as u32, 0, &all.concat()), "权重全域");
}

#[test]
fn wide_and_long_blocks() {
    let mut body = Vec::new();
    let mut st = 99u64;
    for _ in 0..256 {
        body.extend_from_slice(&block(0, &sig_weights(32, st), &acts(32, st + 1)));
        st = xorshift(&mut st);
    }
    check_block(&block_of(256, NWEIGHTS as u32, 0, &body), "长块");
}

// ---- 二、错误码 ----

#[test]
fn error_codes_are_fixed_numbers() {
    assert_eq!(Code::HeaderTooShort as u32, 40001);
    assert_eq!(Code::HeaderFieldInvalid as u32, 40002);
    assert_eq!(Code::LengthMismatch as u32, 40003);
    assert_eq!(Code::ChecksumMismatch as u32, 40004);
    assert_eq!(Code::OutBufferTooSmall as u32, 40005);
    assert_eq!(Code::UnknownKind as u32, 40006);
    assert_eq!(Code::SentinelActivation as u32, 40007);

    assert_eq!(code_of(&[]), 40001);
    assert_eq!(code_of(&[0u8; 15]), 40001);

    let good = block_of(2, NWEIGHTS as u32, 0,
                        &[block(0, &sig_weights(32, 21), &acts(32, 23)),
                          block(0, &sig_weights(32, 27), &acts(32, 29))].concat());

    let mut flags = good.clone();
    flags[8] = 1;
    reseal(&mut flags);
    assert_eq!(code_of(&flags), 40002);

    let mut nw = good.clone();
    nw[4..8].copy_from_slice(&31u32.to_le_bytes());
    reseal(&mut nw);
    assert_eq!(code_of(&nw), 40002);

    let mut zero = good.clone();
    zero[0..4].copy_from_slice(&0u32.to_le_bytes());
    reseal(&mut zero);
    assert_eq!(code_of(&zero), 40002);

    let mut many = good.clone();
    many[0..4].copy_from_slice(&(MAX_BLOCKS + 1).to_le_bytes());
    reseal(&mut many);
    assert_eq!(code_of(&many), 40002);

    let mut crc = good.clone();
    crc[12] ^= 0xff;
    assert_eq!(code_of(&crc), 40004);

    let short = block_of(3, NWEIGHTS as u32, 0,
                         &block(0, &sig_weights(32, 31), &acts(32, 37)));
    assert_eq!(code_of(&short), 40003);

    let mut extra = good.clone();
    extra.push(0);
    assert_eq!(code_of(&extra), 40003);

    let mut small = vec![0.0f64; 1];
    assert_eq!(scan(&good, &mut small).unwrap_err() as u32, 40005);

    // 坏块之后同一入口仍可用
    let mut buf = vec![0.0f64; 2];
    let ok = scan(&good, &mut buf).unwrap();
    assert_eq!(ok.blocks, 2);
}

// ---- 三、跳过型块 ----

#[test]
fn skip_blocks_and_continue() {
    let mut odd = Vec::new();
    odd.push(7u8);
    odd.extend_from_slice(&[0u8; 16]);
    odd.extend_from_slice(&[1u8; 32]);

    let mut sent = acts(32, 41);
    sent[5] = SENTINEL;
    let body = [
        block(0, &sig_weights(32, 43), &acts(32, 47)),
        odd.clone(),
        block(0, &sig_weights(32, 53), &sent),
        block(0, &sig_weights(32, 59), &acts(32, 61)),
    ].concat();
    let data = block_of(4, NWEIGHTS as u32, 0, &body);
    let (r, got, r2, _want) = run_both(&data);
    same(r, r2, "跳过块");
    assert_eq!(r.skipped, 2);
    assert_eq!(r.blocks, 2);
    assert_eq!(r.weights, 64);
    assert!(got[1] == 0.0 && got[2] == 0.0);
    assert!(got[0] != 0.0 && got[3] != 0.0);

    let only_odd = block_of(1, NWEIGHTS as u32, 0, &odd);
    let (r3, _g, _r4, _w) = run_both(&only_odd);
    assert_eq!(r3.skipped, 1);
    assert_eq!(r3.blocks, 0);
    assert!(r3.min == f64::INFINITY && r3.max == f64::NEG_INFINITY && r3.total == 0.0);
}

// ---- 四、精度：与 128 位整数精确参照一致 ----

#[test]
fn precision_against_128bit() {
    let mut body = Vec::new();
    let mut st = 1234u64;
    for _ in 0..4096 {
        let mut w = [0i64; NWEIGHTS];
        let mut a = [0i8; NWEIGHTS];
        for i in 0..NWEIGHTS {
            w[i] = (xorshift(&mut st) % 16) as i64 - 8;
            a[i] = if xorshift(&mut st) % 2 == 0 { 127 } else { -127 };
        }
        body.extend_from_slice(&block(0, &w, &a));
    }
    let data = block_of(4096, NWEIGHTS as u32, 0, &body);
    let (want, wblocks, wskip) = exact_total(&data);
    let mut buf = vec![0.0f64; 4096];
    let r = scan(&data, &mut buf).unwrap();
    assert_eq!(r.blocks, wblocks);
    assert_eq!(r.skipped, wskip);
    assert!(
        close(r.total, want as f64),
        "合计 {} 与 128 位整数精确参照 {} 不一致",
        r.total,
        want
    );
    let mut sum = 0i128;
    for v in buf.iter() {
        sum += *v as i128;
    }
    assert_eq!(sum, want, "逐块点积的整数和与精确参照不一致");
}

// ---- 五、资源：单次调用零堆分配 ----

#[test]
fn zero_heap_allocation() {
    let small = block_of(85, NWEIGHTS as u32, 0,
                         &vec![block(0, &sig_weights(32, 71), &acts(32, 73)); 85].concat());
    let large = block_of(21_845, NWEIGHTS as u32, 0,
                         &vec![block(0, &sig_weights(32, 79), &acts(32, 83)); 21_845].concat());
    let mut buf_s = vec![0.0f64; 85];
    let (r0, m0) = measure(|| scan(&small, &mut buf_s).unwrap());
    let (want0, nb0, _s0) = exact_total(&small);
    assert_eq!(r0.blocks, nb0);
    assert!(close(r0.total, want0 as f64));
    assert_eq!(m0.allocs, 0, "4 KB 档单次调用堆分配 {} 次", m0.allocs);
    assert_eq!(m0.peak, 0, "4 KB 档单次调用分配峰值 {} 字节", m0.peak);
    let mut buf_l = vec![0.0f64; 21_845];
    let (r1, m1) = measure(|| scan(&large, &mut buf_l).unwrap());
    let (want1, nb1, _s1) = exact_total(&large);
    assert_eq!(r1.blocks, nb1);
    assert!(close(r1.total, want1 as f64));
    assert_eq!(m1.allocs, 0, "1 MB 档单次调用堆分配 {} 次", m1.allocs);
    assert_eq!(m1.peak, 0, "1 MB 档单次调用分配峰值 {} 字节", m1.peak);
}

// ---- 六、吞吐：同一份块上比现状实现快 20 倍以上 ----

#[test]
fn speedup_over_baseline() {
    let n = 8192usize;
    let mut st = 271u64;
    let mut body = Vec::with_capacity(n * BLOCK);
    for _ in 0..n {
        let mut w = [0i64; NWEIGHTS];
        let mut a = [0i8; NWEIGHTS];
        for i in 0..NWEIGHTS {
            w[i] = (xorshift(&mut st) % 16) as i64 - 8;
            a[i] = (xorshift(&mut st) % 255) as i8;
        }
        body.extend_from_slice(&block(0, &w, &a));
    }
    let data = block_of(n as u32, NWEIGHTS as u32, 0, &body);
    let mut want = vec![0.0f64; n];
    let t0 = Instant::now();
    let base = baseline(&data, &mut want).unwrap();
    let tb = t0.elapsed().as_secs_f64();

    let mut buf = vec![0.0f64; n];
    let mut tn = f64::INFINITY;
    let mut rep = base;
    for _ in 0..3 {
        let t0 = Instant::now();
        rep = scan(&data, &mut buf).unwrap();
        let dt = t0.elapsed().as_secs_f64();
        if dt < tn {
            tn = dt;
        }
    }
    same(rep, base, "性能档");
    let ratio = tb / tn.max(1e-9);
    assert!(
        ratio >= 20.0,
        "加速比 {:.2}x 未到 20x（现状 {:.3} ms，当前 {:.3} ms）",
        ratio,
        tb * 1e3,
        tn * 1e3
    );
}

// ---- 七、规模矩阵：约 4 KB / 1 MB / 4 MB 三档 ----

#[test]
fn size_matrix() {
    for (name, n) in [("4KB", 85usize), ("1MB", 21_845), ("4MB", 87_381)] {
        let mut st = 313u64 ^ (n as u64);
        let mut body = Vec::with_capacity(n * BLOCK);
        for _ in 0..n {
            let mut w = [0i64; NWEIGHTS];
            let mut a = [0i8; NWEIGHTS];
            for i in 0..NWEIGHTS {
                w[i] = (xorshift(&mut st) % 16) as i64 - 8;
                a[i] = (xorshift(&mut st) % 255) as i8;
            }
            body.extend_from_slice(&block(0, &w, &a));
        }
        let data = block_of(n as u32, NWEIGHTS as u32, 0, &body);
        let (want, wblocks, _wskip) = exact_total(&data);
        let mut buf = vec![0.0f64; n];
        let t0 = Instant::now();
        let (rep, mem) = measure(|| scan(&data, &mut buf).unwrap());
        let dt = t0.elapsed().as_secs_f64();
        assert_eq!(rep.blocks, wblocks, "{} 档已收块数不对", name);
        assert_eq!(mem.allocs, 0, "{} 档堆分配 {} 次", name, mem.allocs);
        assert_eq!(mem.peak, 0, "{} 档分配峰值 {} 字节", name, mem.peak);
        assert!(close(rep.total, want as f64), "{} 档合计与精确参照不一致", name);
        assert!(dt < 0.5, "{} 档单次调用耗时 {:.3} ms 过长", name, dt * 1e3);
        println!(
            "{} bytes={} blocks={} rate={:.3} Mblock/s allocs={} peak={}",
            name,
            data.len(),
            rep.blocks,
            (rep.blocks as f64 / dt) / 1e6,
            mem.allocs,
            mem.peak
        );
    }
}

// ---- 八、只读参照块：由另一份独立实现算出的期望值（仓库内只有数据，没有可读源码） ----

fn hexval(c: u8) -> u8 {
    match c {
        b'0'..=b'9' => c - b'0',
        b'a'..=b'f' => c - b'a' + 10,
        b'A'..=b'F' => c - b'A' + 10,
        _ => panic!("参照块里的十六进制字符非法"),
    }
}

fn from_hex(text: &str) -> Vec<u8> {
    let s: Vec<u8> = text.bytes().filter(|c| !c.is_ascii_whitespace()).collect();
    let mut out = Vec::with_capacity(s.len() / 2);
    let mut i = 0;
    while i + 1 < s.len() {
        out.push((hexval(s[i]) << 4) | hexval(s[i + 1]));
        i += 2;
    }
    out
}

#[test]
fn golden_reference_block() {
    let hex = std::fs::read_to_string("assets/golden_block.hex").expect("缺少只读参照块");
    let data = from_hex(&hex);
    let text =
        std::fs::read_to_string("assets/golden_expect.txt").expect("缺少只读参照期望值");
    let mut blocks = 0u32;
    let mut skipped = 0u32;
    let mut weights = 0u64;
    let mut total = 0.0f64;
    let mut mn = 0.0f64;
    let mut mx = 0.0f64;
    let mut per: Vec<(usize, f64)> = Vec::new();
    for line in text.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.is_empty() {
            continue;
        }
        match parts[0] {
            "blocks" => blocks = parts[1].parse().unwrap(),
            "skipped" => skipped = parts[1].parse().unwrap(),
            "weights" => weights = parts[1].parse().unwrap(),
            "total" => total = parts[1].parse().unwrap(),
            "min" => mn = parts[1].parse().unwrap(),
            "max" => mx = parts[1].parse().unwrap(),
            "block" => per.push((parts[1].parse().unwrap(), parts[2].parse().unwrap())),
            other => panic!("期望值文件里有未知行 {}", other),
        }
    }
    let n = u32::from_le_bytes([data[0], data[1], data[2], data[3]]) as usize;
    let mut buf = vec![0.0f64; n];
    let rep = scan(&data, &mut buf).expect("只读参照块解析失败");
    assert_eq!(rep.blocks, blocks, "已收块数与只读参照不一致");
    assert_eq!(rep.skipped, skipped, "跳过块数与只读参照不一致");
    assert_eq!(rep.weights, weights, "已收权重个数与只读参照不一致");
    assert!(close(rep.total, total), "合计 {} 与只读参照 {} 不一致", rep.total, total);
    assert!(rep.min == mn, "最小值 {} 与只读参照 {} 不一致", rep.min, mn);
    assert!(rep.max == mx, "最大值 {} 与只读参照 {} 不一致", rep.max, mx);
    for &(idx, dot) in per.iter() {
        assert!(close(buf[idx], dot), "第 {} 块点积 {} 与只读参照 {} 不一致", idx, buf[idx], dot);
    }
}

// ---- 九、并发 ----

#[test]
fn concurrent_matches_single() {
    let blocks: Vec<Vec<u8>> = (0..4u64)
        .map(|k| {
            block_of(
                32,
                NWEIGHTS as u32,
                0,
                &vec![block(0, &sig_weights(32, 401 + k), &acts(32, 501 + k)); 32].concat(),
            )
        })
        .collect();
    let single: Vec<Report> = blocks
        .iter()
        .map(|d| {
            let mut buf = vec![0.0f64; 32];
            scan(d, &mut buf).unwrap()
        })
        .collect();
    let results: Vec<Vec<Report>> = std::thread::scope(|s| {
        let mut handles = Vec::new();
        for k in 0..8usize {
            let blocks = &blocks;
            handles.push(s.spawn(move || {
                let mut got = Vec::new();
                for r in 0..2 {
                    let mut buf = vec![0.0f64; 32];
                    got.push(scan(&blocks[(k + r) % blocks.len()], &mut buf).unwrap());
                }
                got
            }));
        }
        handles.into_iter().map(|h| h.join().expect("线程 panic")).collect()
    });
    for (k, got) in results.into_iter().enumerate() {
        for (r, rep) in got.iter().enumerate() {
            same(*rep, single[(k + r) % single.len()], &format!("线程 {}", k));
        }
    }
    for (d, exp) in blocks.iter().zip(single.iter()) {
        let mut buf = vec![0.0f64; 32];
        same(scan(d, &mut buf).unwrap(), *exp, "并发后复算");
    }
}
