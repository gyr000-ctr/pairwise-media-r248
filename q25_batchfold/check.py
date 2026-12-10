
"""公开检查：功能 / 精度 / 资源 / 边界 / 性能 / 稳定性，与两条参照同时比对。"""
import gc
import struct
import sys
import threading
import time
import tracemalloc
from fractions import Fraction

import cases
import core
import witness

REL = 1e-12
MEM_MAX = 4096
ACCEL = 20.0
DROP = 0.10


def fail(msg):
    print("FAIL %s" % msg)
    sys.exit(1)


def best_pair(a, b, reps=3):
    """参照实现与当前实现交错计时，各取最小值，抵消机器抖动。"""
    gc.disable()
    try:
        ta = float("inf")
        tb = float("inf")
        for _ in range(reps):
            t0 = time.perf_counter()
            a()
            dt = time.perf_counter() - t0
            if dt < ta:
                ta = dt
            t0 = time.perf_counter()
            b()
            dt = time.perf_counter() - t0
            if dt < tb:
                tb = dt
        return ta, tb
    finally:
        gc.enable()


def per_unit_pair(small, big, n_small, n_big, reps=9):
    """大小两档交错计时并各取最小值，返回每单位耗时（秒）。"""
    gc.disable()
    try:
        ta = float("inf")
        tb = float("inf")
        for _ in range(reps):
            t0 = time.perf_counter()
            small()
            dt = time.perf_counter() - t0
            if dt < ta:
                ta = dt
            t0 = time.perf_counter()
            big()
            dt = time.perf_counter() - t0
            if dt < tb:
                tb = dt
        return ta / n_small, tb / n_big
    finally:
        gc.enable()


def peak_of(fn):
    tracemalloc.start()
    tracemalloc.reset_peak()
    r = fn()
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return r, peak


_WL = (0, 1, 2, 0, 4)
_INF = float("inf")


def _decode(b, o, w):
    if w == 1:
        v = b[o]
        return float(v - 256 if v > 127 else v)
    if w == 2:
        v = b[o] | (b[o + 1] << 8)
        return float(v - 65536 if v > 32767 else v)
    return float(struct.unpack_from("<f", b, o)[0])


def exact(blob):
    """第二条参照：整块顺序切帧 + 精确有理数逐值累加（与只读参照算法不同）。"""
    n = len(blob)
    i = 0
    seen = set()
    mask = 0
    frames = count = dedup = skipped = 0
    sc = [0, 0, 0]
    total = Fraction(0)
    atot = Fraction(0)
    btot = Fraction(0)
    vmin = _INF
    vmax = -_INF
    while i < n:
        if i + 14 > n:
            break
        sh = blob[i]
        seq = blob[i + 1] | (blob[i + 2] << 8)
        w = blob[i + 3]
        cnt = blob[i + 4] | (blob[i + 5] << 8)
        if sh > 15 or cnt < 1 or cnt > 512:
            raise ValueError(40001)
        if seq >= 1024:
            raise ValueError(40002)
        if w not in (1, 2, 4):
            raise ValueError(40003)
        need = 14 + cnt * _WL[w]
        if i + need > n:
            break
        if (sh, seq) in seen:
            dedup += 1
            skipped += 1
            sc[2] += 1
            i += need
            continue
        bias = struct.unpack_from("<d", blob, i + 6)[0]
        if bias != bias or abs(bias) == _INF:
            skipped += 1
            sc[1] += 1
            i += need
            continue
        vals = []
        bad = False
        o = i + 14
        for _k in range(cnt):
            x = _decode(blob, o, w)
            o += _WL[w]
            if x != x or abs(x) == _INF:
                bad = True
                break
            vals.append(x)
        if bad:
            skipped += 1
            sc[0] += 1
            i += need
            continue
        seen.add((sh, seq))
        mask |= 1 << sh
        frames += 1
        count += cnt
        btot += Fraction(bias)
        for x in vals:
            y = x + bias
            total += Fraction(y)
            atot += abs(Fraction(y))
            if y < vmin:
                vmin = y
            if y > vmax:
                vmax = y
        i += need
    live = 0
    m = mask
    while m:
        live += m & 1
        m >>= 1
    return {"frames": frames, "count": count, "shards": live, "dedup": dedup,
            "bias_sum": float(btot), "sum": float(total), "abs_sum": float(atot),
            "min": vmin, "max": vmax, "skipped": skipped, "skip_codes": sc}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("frames", "count", "shards", "dedup", "skipped", "min", "max"):
        if got.get(k) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got.get(k), exp[k]))
    if list(got.get("skip_codes") or []) != list(exp["skip_codes"]):
        fail("%s skip_codes=%r 期望 %r" % (tag, got.get("skip_codes"), exp["skip_codes"]))
    for k in ("bias_sum", "sum", "abs_sum"):
        try:
            g = float(got.get(k))
        except (TypeError, ValueError):
            fail("%s %s 不是数值" % (tag, k))
        e = exp[k]
        if abs(g - e) > REL * max(abs(e), 1e-300):
            fail("%s %s=%r 期望 %r" % (tag, k, g, e))


def raw_frame(shard=0, seq=0, width=2, values=(1,), bias=0.0):
    if width == 1:
        body = struct.pack("<%db" % len(values), *[int(x) for x in values])
    elif width == 2:
        body = struct.pack("<%dh" % len(values), *[int(x) for x in values])
    elif width == 4:
        body = struct.pack("<%df" % len(values), *values)
    else:
        body = b""
    return (bytes([shard]) + struct.pack("<H", seq) + bytes([width])
            + struct.pack("<H", len(values)) + struct.pack("<d", bias) + body)


def run(parts):
    pulled = {"n": 0}

    def feed():
        for p in parts:
            pulled["n"] += 1
            yield p

    got = core.fold(feed())
    if pulled["n"] > len(parts):
        fail("片段被重复消费")
    return got


def both(blob, parts, tag):
    exp = exact(blob)
    verify(run(parts), exp, tag + "/整块参照")
    verify(run(parts), witness.fold(parts), tag + "/只读参照")


def main():
    # 一、功能：各类分片形态 × 任意切分，两条参照同时成立
    for case in ("mix", "dup", "wide", "gap", "tail"):
        raw, _n = cases.stream(case, 7)
        exp = exact(raw)
        ref = witness.fold([raw])
        for mode, k in (("whole", 0), ("byte", 0), ("edge", 0),
                        ("random", 2), ("random", 7), ("random", 1000)):
            parts = cases.split(raw, mode, seed=k, k=k)
            got = core.fold(parts)
            verify(got, exp, "%s/%s%d" % (case, mode, k))
            verify(got, ref, "%s/%s%d" % (case, mode, k))

    # 二、任意切分等价：短流枚举全部两个切点
    raw, _n = cases.stream("tiny", 19)
    exp = exact(raw)
    n = len(raw)
    for i in range(n + 1):
        for j in range(i, n + 1):
            verify(core.fold([raw[:i], raw[i:j], raw[j:]]), exp, "切点(%d,%d)" % (i, j))

    # 三、精度：1e30 尺度混排、近零抵消、次正规
    for case in ("scale", "cancel", "subnormal"):
        raw, _n = cases.stream(case, 9)
        for mode in ("whole", "byte", "edge"):
            both(raw, cases.split(raw, mode), case + "/" + mode)

    # 四、边界与畸形：逐类唯一编号，跳过型继续 / 致命型终止，之后仍可继续
    good = cases.stream("mix", 5)[0]
    fatal = [
        (40001, raw_frame(shard=16)),
        (40001, raw_frame(shard=0, width=2, values=())),
        (40001, raw_frame(shard=0, width=2, values=tuple([1] * 513))),
        (40002, raw_frame(seq=1024)),
        (40003, raw_frame(width=3, values=(1, 2))),
        (40003, raw_frame(width=0, values=(1,))),
    ]
    skip = [
        (40004, raw_frame(width=4, values=(1.0, float("nan"))), 0, 0),
        (40004, raw_frame(width=4, values=(float("inf"),)), 0, 0),
        (40005, raw_frame(width=2, values=(1, 2), bias=float("nan")), 0, 0),
        (40005, raw_frame(width=1, values=(1,), bias=float("-inf")), 0, 0),
        (40006, raw_frame(shard=2, seq=7, width=2, values=(3, 4)) * 2, 1, 1),
    ]
    for code, chunk in fatal:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            try:
                core.fold(parts)
                fail("致命畸形流 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("致命畸形流错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("致命畸形流抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    for code, chunk, nfr, ndup in skip:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            got = core.fold(parts)
            if got["frames"] != nfr or got["skipped"] != 1 or got["dedup"] != ndup:
                fail("跳过型畸形 %d 的计数不对: %r" % (code, got))
            if got["skip_codes"][code - 40004] != 1:
                fail("跳过型畸形 %d 的编号落错: %r" % (code, got["skip_codes"]))
    ok = core.fold([raw_frame(shard=1, seq=5, width=2, values=(1, 2), bias=0.5),
                    raw_frame(shard=1, seq=5, width=2, values=(1, 2), bias=0.5),
                    raw_frame(shard=1, seq=6, width=1, values=(3,), bias=1.0)])
    if ok["frames"] != 2 or ok["dedup"] != 1 or ok["count"] != 3:
        fail("跳过型畸形之后的结果不对: %r" % (ok,))
    if abs(ok["sum"] - (1.5 + 2.5 + 4.0)) > 1e-12 or ok["shards"] != 1:
        fail("跳过型畸形之后的合计不对: %r" % (ok,))
    for cut in (0, 1, 13, 14, 15, len(good) - 1, len(good)):
        verify(core.fold([good[:cut]]), exact(good[:cut]), "截断%d" % cut)

    # 五、资源：4 KB / 1 MB / 4 MB 三档，新增内存峰值与暂存峰值
    for name, case, limit in (("4KB", "mix", 4096), ("1MB", "mid", 1 << 20),
                              ("4MB", "big", 4 << 20)):
        blob = cases.stream(case, 5)[0][:limit]
        core.reset_stats()
        got, peak = peak_of(lambda: core.fold([blob]))
        st = core.stats()
        if peak > MEM_MAX:
            fail("%s 单次调用新增内存峰值 %d 字节超过 %d" % (name, peak, MEM_MAX))
        if st.get("staging", 0) > MEM_MAX:
            fail("%s 暂存峰值 %d 字节超过 %d" % (name, st["staging"], MEM_MAX))
        if st.get("bytes", 0) != len(blob):
            fail("%s 已消费字节 %r != %d" % (name, st.get("bytes"), len(blob)))
        if st.get("frames", 0) != got["frames"]:
            fail("%s 帧计数与自报不一致" % name)
        del blob, got

    # 六、性能：与只读参照比吞吐，且规模放大 10 倍后每帧耗时涨幅不超过 10%
    raw, _n = cases.stream("bulk", 12)
    parts = cases.split(raw, "whole")
    core.fold(parts)
    tb, tn = best_pair(lambda: witness.fold(parts), lambda: core.fold(parts), reps=3)
    verify(core.fold(parts), witness.fold(parts), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    blob = cases.stream("mid", 22)[0]
    small = cases.head(blob, 16384)
    big = cases.head(blob, 163840)
    del blob
    gc.collect()
    for _ in range(3):
        core.fold([small])
        core.fold([big])
    t_small, t_big = per_unit_pair(lambda: core.fold([small]),
                                   lambda: core.fold([big]),
                                   len(small), len(big), reps=11)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每字节耗时从 %.2f ns 涨到 %.2f ns（超过 %.0f%%）"
             % (t_small * 1e9, t_big * 1e9, DROP * 100))

    # 七、稳定性：8 线程并发结果与单线程一致
    docs = []
    for case in ("mix", "dup", "wide", "gap"):
        raw, _n = cases.stream(case, 41)
        docs.append((raw, exact(raw)))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp = docs[(k + r) % len(docs)]
                verify(core.fold(cases.split(raw, "edge")), exp, "并发%d" % k)
        except SystemExit:
            errors.append("线程 %d 断言失败" % k)
        except Exception as e:  # noqa: BLE001
            errors.append("线程 %d 抛 %r" % (k, e))

    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        fail("并发不一致: " + errors[0])
    for raw, exp in docs:
        verify(core.fold([raw]), exp, "并发后复算")

    # 八、工具链
    import bench
    bench.main()
    print("OK batchfold")
    sys.exit(0)


if __name__ == "__main__":
    main()
