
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
_WIN = 4096


def _decode(b, o, w):
    if w == 1:
        v = b[o]
        return float(v - 256 if v > 127 else v)
    if w == 2:
        v = b[o] | (b[o + 1] << 8)
        return float(v - 65536 if v > 32767 else v)
    return float(struct.unpack_from("<f", b, o)[0])


def exact(blob):
    """第二条参照：整块顺序切帧 + 精确有理数累加（与只读参照算法不同）。"""
    n = len(blob)
    i = 0
    slot = {}
    order = []
    ntok = 1
    frames = pairs = evicted = skipped = 0
    sc = [0, 0, 0]
    ptotal = 0
    peak = 0
    dsum = Fraction(0)
    asum = Fraction(0)
    while i < n:
        if i + 4 > n:
            break
        s = blob[i]
        w = blob[i + 1]
        key = blob[i + 2] | (blob[i + 3] << 8)
        if s != 1 and s != 2:
            raise ValueError(40001)
        if w not in (1, 2, 4):
            raise ValueError(40002)
        if key == 0xFFFF:
            raise ValueError(40003)
        need = 4 + _WL[w]
        if i + need > n:
            break
        x = _decode(blob, i + 4, w)
        if x != x or abs(x) == _INF:
            skipped += 1
            sc[0] += 1
            i += need
            continue
        cur = slot.get(key)
        if cur is not None:
            if cur[0] != s:
                if s == 1:
                    d = x - cur[1]
                else:
                    d = cur[1] - x
                del slot[key]
                ptotal -= 1
                pairs += 1
                frames += 1
                dsum += Fraction(d)
                asum += abs(Fraction(d))
                i += need
                continue
            if cur[1] == x:
                skipped += 1
                sc[1] += 1
            else:
                skipped += 1
                sc[2] += 1
            i += need
            continue
        while ptotal >= _WIN and order:
            k2, t2 = order.pop(0)
            got = slot.get(k2)
            if got is not None and got[2] == t2:
                del slot[k2]
                ptotal -= 1
                evicted += 1
        slot[key] = (s, x, ntok)
        order.append((key, ntok))
        ntok += 1
        ptotal += 1
        frames += 1
        if ptotal > peak:
            peak = ptotal
        i += need
    pend_a = 0
    pend_b = 0
    for s, _v, _t in slot.values():
        if s == 1:
            pend_a += 1
        else:
            pend_b += 1
    return {"frames": frames, "pairs": pairs, "unmatched_a": pend_a,
            "unmatched_b": pend_b, "evicted": evicted, "peak": peak,
            "diff_sum": float(dsum), "abs_diff_sum": float(asum),
            "skipped": skipped, "skip_codes": sc}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("frames", "pairs", "unmatched_a", "unmatched_b", "evicted", "peak",
              "skipped"):
        if got.get(k) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got.get(k), exp[k]))
    if list(got.get("skip_codes") or []) != list(exp["skip_codes"]):
        fail("%s skip_codes=%r 期望 %r" % (tag, got.get("skip_codes"), exp["skip_codes"]))
    for k in ("diff_sum", "abs_diff_sum"):
        try:
            g = float(got.get(k))
        except (TypeError, ValueError):
            fail("%s %s 不是数值" % (tag, k))
        e = exp[k]
        if abs(g - e) > REL * max(abs(e), 1e-300):
            fail("%s %s=%r 期望 %r" % (tag, k, g, e))


def raw_frame(side=1, width=2, key=1, value=1):
    if width == 1:
        body = struct.pack("<b", int(value))
    elif width == 2:
        body = struct.pack("<h", int(value))
    elif width == 4:
        body = struct.pack("<f", float(value))
    else:
        body = b""
    return bytes([side]) + bytes([width]) + struct.pack("<H", key) + body


def run(parts):
    pulled = {"n": 0}

    def feed():
        for p in parts:
            pulled["n"] += 1
            yield p

    got = core.join(feed())
    if pulled["n"] > len(parts):
        fail("片段被重复消费")
    return got


def both(blob, parts, tag):
    exp = exact(blob)
    verify(run(parts), exp, tag + "/整块参照")
    verify(run(parts), witness.join(parts), tag + "/只读参照")


def main():
    # 一、功能：各类配对形态 × 任意切分，两条参照同时成立
    for case in ("mix", "pairs", "skew", "conflict", "tail"):
        raw, _n = cases.stream(case, 7)
        exp = exact(raw)
        ref = witness.join([raw])
        for mode, k in (("whole", 0), ("byte", 0), ("edge", 0),
                        ("random", 2), ("random", 7), ("random", 1000)):
            parts = cases.split(raw, mode, seed=k, k=k)
            got = core.join(parts)
            verify(got, exp, "%s/%s%d" % (case, mode, k))
            verify(got, ref, "%s/%s%d" % (case, mode, k))

    # 二、窗口：待匹配积压超过窗口最旧的必须挤出，之后同键再配必须落空
    raw, _n = cases.stream("evict", 13)
    exp = exact(raw)
    for mode in ("whole", "edge", "random"):
        got = core.join(cases.split(raw, mode, seed=5, k=997))
        verify(got, exp, "evict/" + mode)
    if exp["evicted"] < 30 or exp["peak"] != _WIN:
        fail("窗口档的参照自身不成立: %r" % (exp,))
    for i in (1, 5, 8193, 16385):
        verify(core.join([raw[:i], raw[i:]]), exp, "窗口切点%d" % i)

    # 三、任意切分等价：短流枚举全部两个切点
    raw, _n = cases.stream("tiny", 19)
    exp = exact(raw)
    n = len(raw)
    for i in range(n + 1):
        for j in range(i, n + 1):
            verify(core.join([raw[:i], raw[i:j], raw[j:]]), exp, "切点(%d,%d)" % (i, j))

    # 四、精度：3e38 尺度混排、近零抵消、次正规
    for case in ("scale", "cancel", "subnormal"):
        raw, _n = cases.stream(case, 9)
        for mode in ("whole", "byte", "edge"):
            both(raw, cases.split(raw, mode), case + "/" + mode)

    # 五、边界与畸形：逐类唯一编号，跳过型继续 / 致命型终止，之后仍可继续
    good = cases.stream("mix", 5)[0]
    fatal = [
        (40001, raw_frame(side=0, width=2)),
        (40001, raw_frame(side=3, width=2)),
        (40002, raw_frame(side=1, width=3)),
        (40002, raw_frame(side=2, width=0)),
        (40003, raw_frame(side=1, width=2, key=0xFFFF)),
    ]
    skip = [
        (40004, raw_frame(side=1, width=4, value=float("nan")), 0),
        (40004, raw_frame(side=2, width=4, value=float("inf")), 0),
        (40005, raw_frame(side=1, width=2, key=9, value=5) * 2, 1),
        (40006, raw_frame(side=1, width=2, key=9, value=5)
         + raw_frame(side=1, width=2, key=9, value=6), 1),
        (40006, raw_frame(side=2, width=4, key=9, value=1.5)
         + raw_frame(side=2, width=4, key=9, value=2.5), 1),
    ]
    for code, chunk in fatal:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            try:
                core.join(parts)
                fail("致命畸形流 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("致命畸形流错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("致命畸形流抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    for code, chunk, nfr in skip:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            got = core.join(parts)
            if got["frames"] != nfr or got["skipped"] != 1:
                fail("跳过型畸形 %d 的计数不对: %r" % (code, got))
            if got["skip_codes"][code - 40004] != 1:
                fail("跳过型畸形 %d 的编号落错: %r" % (code, got["skip_codes"]))
    ok = core.join([raw_frame(side=1, width=2, key=3, value=10),
                    raw_frame(side=2, width=2, key=3, value=4),
                    raw_frame(side=1, width=2, key=3, value=10),
                    raw_frame(side=1, width=2, key=3, value=10),
                    raw_frame(side=2, width=2, key=4, value=1)])
    if ok["pairs"] != 1 or ok["skipped"] != 1 or ok["unmatched_a"] != 1:
        fail("跳过型畸形之后的结果不对: %r" % (ok,))
    if abs(ok["diff_sum"] - 6.0) > 1e-12 or abs(ok["abs_diff_sum"] - 6.0) > 1e-12:
        fail("跳过型畸形之后的差值不对: %r" % (ok,))
    for cut in (0, 1, 3, 4, 5, len(good) - 1, len(good)):
        verify(core.join([good[:cut]]), exact(good[:cut]), "截断%d" % cut)

    # 六、资源：4 KB / 1 MB / 4 MB 三档，新增内存峰值与暂存峰值
    for name, case, limit in (("4KB", "mix", 4096), ("64KB", "mid", 65536),
                              ("256KB", "big", 262144)):
        blob = cases.stream(case, 5)[0][:limit]
        core.reset_stats()
        got, peak = peak_of(lambda: core.join([blob]))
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

    # 七、性能：与只读参照比吞吐，且规模放大 10 倍后每帧耗时涨幅不超过 10%
    raw, _n = cases.stream("bulk", 12)
    parts = cases.split(raw, "whole")
    core.join(parts)
    tb, tn = best_pair(lambda: witness.join(parts), lambda: core.join(parts), reps=3)
    verify(core.join(parts), witness.join(parts), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    blob = cases.stream("steady", 22)[0]
    small = cases.head(blob, 16384)
    big = cases.head(blob, 163840)
    del blob
    gc.collect()
    for _ in range(3):
        core.join([small])
        core.join([big])
    t_small, t_big = per_unit_pair(lambda: core.join([small]),
                                   lambda: core.join([big]),
                                   len(small), len(big), reps=11)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每字节耗时从 %.2f ns 涨到 %.2f ns（超过 %.0f%%）"
             % (t_small * 1e9, t_big * 1e9, DROP * 100))

    # 八、稳定性：8 线程并发结果与单线程一致
    docs = []
    for case in ("mix", "pairs", "skew", "conflict"):
        raw, _n = cases.stream(case, 41)
        docs.append((raw, exact(raw)))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp = docs[(k + r) % len(docs)]
                verify(core.join(cases.split(raw, "edge")), exp, "并发%d" % k)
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
        verify(core.join([raw]), exp, "并发后复算")

    # 九、工具链
    import bench
    bench.main()
    print("OK recjoin")
    sys.exit(0)


if __name__ == "__main__":
    main()
