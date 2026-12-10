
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
    """第二条参照：整块顺序切帧 + 精确有理数逐帧累加（与只读参照算法不同）。"""
    n = len(blob)
    i = 0
    win = []
    peak = 0
    evicted = 0
    frames = defines = refs = key_bytes = values = skipped = 0
    sc = [0, 0, 0, 0]
    total = Fraction(0)
    atot = Fraction(0)
    while i < n:
        t = blob[i]
        if t == 1:
            if i + 2 > n:
                break
            kl = blob[i + 1]
            if kl == 0 or kl > 63:
                raise ValueError(40002)
            if i + 3 + kl > n:
                break
            w = blob[i + 2 + kl]
            if w not in (0, 1, 2, 4):
                raise ValueError(40003)
            need = 3 + kl + _WL[w]
            if i + need > n:
                break
            key = blob[i + 2:i + 2 + kl]
            if any(c < 0x21 or c > 0x7e for c in key):
                skipped += 1
                sc[2] += 1
                i += need
                continue
            x = _decode(blob, i + 3 + kl, w) if w else None
            if x is not None and (x != x or abs(x) == _INF):
                skipped += 1
                sc[3] += 1
                i += need
                continue
            if len(win) == 4096:
                win.pop(0)
                evicted += 1
            win.append(w)
            if len(win) > peak:
                peak = len(win)
            key_bytes += kl
            defines += 1
            frames += 1
            if w:
                values += 1
                total += Fraction(x)
                atot += abs(Fraction(x))
            i += need
            continue
        if t == 2:
            if i + 4 > n:
                break
            w = blob[i + 3]
            if w not in (0, 1, 2, 4):
                raise ValueError(40003)
            need = 4 + _WL[w]
            if i + need > n:
                break
            dist = blob[i + 1] | (blob[i + 2] << 8)
            if dist == 0 or dist > len(win):
                skipped += 1
                sc[0] += 1
                i += need
                continue
            if win[-dist] != w:
                skipped += 1
                sc[1] += 1
                i += need
                continue
            x = _decode(blob, i + 4, w) if w else None
            if x is not None and (x != x or abs(x) == _INF):
                skipped += 1
                sc[3] += 1
                i += need
                continue
            refs += 1
            frames += 1
            if w:
                values += 1
                total += Fraction(x)
                atot += abs(Fraction(x))
            i += need
            continue
        raise ValueError(40001)
    return {"frames": frames, "defines": defines, "refs": refs, "key_bytes": key_bytes,
            "values": values, "live": len(win), "peak": peak, "evicted": evicted,
            "skipped": skipped, "skip_codes": sc,
            "value_sum": float(total), "abs_sum": float(atot)}


def verify(got, exp, tag):
    if not isinstance(got, dict):
        fail("%s 返回值不是字典" % tag)
    for k in ("frames", "defines", "refs", "key_bytes", "values", "live", "peak",
              "evicted", "skipped"):
        if got.get(k) != exp[k]:
            fail("%s %s=%r 期望 %r" % (tag, k, got.get(k), exp[k]))
    if list(got.get("skip_codes") or []) != list(exp["skip_codes"]):
        fail("%s skip_codes=%r 期望 %r" % (tag, got.get("skip_codes"), exp["skip_codes"]))
    for k in ("value_sum", "abs_sum"):
        try:
            g = float(got.get(k))
        except (TypeError, ValueError):
            fail("%s %s 不是数值" % (tag, k))
        e = exp[k]
        if abs(g - e) > REL * max(abs(e), 1e-300):
            fail("%s %s=%r 期望 %r" % (tag, k, g, e))


def raw_frame(kind, key=b"k", dist=0, width=0, value=0.0):
    if width == 0:
        body = b""
    elif width == 1:
        body = struct.pack("<b", int(value))
    elif width == 2:
        body = struct.pack("<h", int(value))
    else:
        body = struct.pack("<f", value)
    if kind == 1:
        return bytes([1, len(key)]) + key + bytes([width]) + body
    return bytes([2]) + struct.pack("<H", dist) + bytes([width]) + body


def run(parts):
    pulled = {"n": 0}

    def feed():
        for p in parts:
            pulled["n"] += 1
            yield p

    got = core.parse(feed())
    if pulled["n"] > len(parts):
        fail("片段被重复消费")
    return got


def both(blob, parts, tag):
    exp = exact(blob)
    verify(run(parts), exp, tag + "/整块参照")
    verify(run(parts), witness.parse(parts), tag + "/只读参照")


def main():
    # 一、功能：各类载荷形态 × 任意切分，两条参照同时成立
    for case in ("dense", "sparse", "refheavy", "widthmix", "none", "tail"):
        raw, _n = cases.stream(case, 7)
        exp = exact(raw)
        ref = witness.parse([raw])
        for mode, k in (("whole", 0), ("byte", 0), ("edge", 0),
                        ("random", 2), ("random", 7), ("random", 1000)):
            parts = cases.split(raw, mode, seed=k, k=k)
            got = core.parse(parts)
            verify(got, exp, "%s/%s%d" % (case, mode, k))
            verify(got, ref, "%s/%s%d" % (case, mode, k))

    # 二、任意切分等价：短流枚举全部两个切点
    raw, _n = cases.stream("tiny", 19)
    exp = exact(raw)
    n = len(raw)
    for i in range(n + 1):
        for j in range(i, n + 1):
            verify(core.parse([raw[:i], raw[i:j], raw[j:]]), exp, "切点(%d,%d)" % (i, j))

    # 三、精度：1e30 尺度混排、近零抵消、次正规
    for case in ("scale", "cancel", "subnormal"):
        raw, _n = cases.stream(case, 9)
        for mode in ("whole", "byte", "edge"):
            both(raw, cases.split(raw, mode), case + "/" + mode)

    # 四、边界与畸形：逐类唯一编号，跳过型继续 / 致命型终止，之后仍可继续
    good = cases.stream("dense", 5)[0]
    fatal = [
        (40001, b"\x07" + b"\x00" * 8),
        (40001, b"\x00"),
        (40002, bytes([1, 0]) + b"\x00" * 4),
        (40002, bytes([1, 64]) + b"k" * 64 + b"\x00" * 8),
        (40003, bytes([1, 1]) + b"k" + bytes([3]) + b"\x00" * 4),
        (40003, bytes([2]) + struct.pack("<H", 1) + bytes([5]) + b"\x00" * 4),
    ]
    good4 = raw_frame(1, key=b"w", width=4, value=1.0)
    skip = [
        (40004, raw_frame(2, dist=0, width=1, value=1), 0),
        (40004, raw_frame(2, dist=9, width=1, value=1), 0),
        (40005, raw_frame(1, key=b"a", width=1, value=1)
         + raw_frame(2, dist=1, width=2, value=1), 1),
        (40006, raw_frame(1, key=b"a\x00b", width=1, value=1), 0),
        (40006, raw_frame(1, key=b"a\x7fb", width=1, value=1), 0),
        (40007, good4 + raw_frame(2, dist=1, width=4, value=float("nan")), 1),
        (40007, raw_frame(1, key=b"a", width=4, value=float("inf")), 0),
    ]
    for code, chunk in fatal:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            try:
                core.parse(parts)
                fail("致命畸形流 %d 未报错" % code)
            except ValueError as e:
                if not e.args or e.args[0] != code:
                    fail("致命畸形流错误码 %r 期望 %d" % (e.args[:1], code))
            except Exception as e:  # noqa: BLE001
                fail("致命畸形流抛了 %r 期望 ValueError(%d)" % (type(e).__name__, code))
    for code, chunk, nfr in skip:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            got = core.parse(parts)
            if got["frames"] != nfr or got["skipped"] != 1:
                fail("跳过型畸形 %d 的计数不对: %r" % (code, got))
            if got["skip_codes"][code - 40004] != 1:
                fail("跳过型畸形 %d 的编号落错: %r" % (code, got["skip_codes"]))
    pre = raw_frame(1, key=b"a", width=1, value=1)
    ok = core.parse([pre + raw_frame(2, dist=0, width=1) + raw_frame(2, dist=1, width=1, value=4)])
    if ok["frames"] != 2 or ok["skipped"] != 1 or ok["refs"] != 1:
        fail("跳过型畸形之后的结果不对: %r" % (ok,))
    if ok["value_sum"] != 5.0 or ok["live"] != 1:
        fail("跳过型畸形之后窗口或取值不对: %r" % (ok,))
    for cut in (0, 1, 2, 5, 11, len(good) - 1, len(good)):
        verify(core.parse([good[:cut]]), exact(good[:cut]), "截断%d" % cut)

    # 五、资源：4 KB / 1 MB / 4 MB 三档，新增内存峰值与暂存峰值
    for name, case, limit in (("4KB", "sparse", 4096), ("1MB", "mid", 1 << 20),
                              ("4MB", "big", 4 << 20)):
        blob = cases.stream(case, 5)[0][:limit]
        core.reset_stats()
        got, peak = peak_of(lambda: core.parse([blob]))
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
    core.parse(parts)
    tb, tn = best_pair(lambda: witness.parse(parts), lambda: core.parse(parts), reps=3)
    verify(core.parse(parts), witness.parse(parts), "性能档")
    ratio = tb / max(tn, 1e-9)
    if ratio < ACCEL:
        fail("吞吐只有只读参照的 %.2f 倍（参照 %.1f ms，当前 %.3f ms）"
             % (ratio, tb * 1e3, tn * 1e3))
    blob = cases.stream("steady", 22)[0]
    small = cases.head(blob, 65536)
    big = cases.head(blob, 655360)
    del blob
    gc.collect()
    for _ in range(3):
        core.parse([small])
        core.parse([big])
    t_small, t_big = per_unit_pair(lambda: core.parse([small]),
                                   lambda: core.parse([big]),
                                   len(small), len(big), reps=11)
    if t_big > (1.0 + DROP) * t_small:
        fail("规模放大 10 倍后每字节耗时从 %.2f ns 涨到 %.2f ns（超过 %.0f%%）"
             % (t_small * 1e9, t_big * 1e9, DROP * 100))

    # 七、稳定性：8 线程并发结果与单线程一致
    docs = []
    for case in ("dense", "sparse", "refheavy", "widthmix"):
        raw, _n = cases.stream(case, 41)
        docs.append((raw, exact(raw)))
    errors = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for r in range(2):
                raw, exp = docs[(k + r) % len(docs)]
                verify(core.parse(cases.split(raw, "edge")), exp, "并发%d" % k)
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
        verify(core.parse([raw]), exp, "并发后复算")

    # 八、工具链
    import bench
    bench.main()
    print("OK streamdig")
    sys.exit(0)


if __name__ == "__main__":
    main()
