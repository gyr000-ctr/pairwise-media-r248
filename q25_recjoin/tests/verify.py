"""逐约束自检：C1..C7 每项单独断言并打印 PASS 行，供 CONSTRAINT_MAP 引用。

只读取、不修改 check.py / witness.py；所有断言独立于验收脚本，使用的参照是
check.exact（精确有理数）与 witness.join（只读参照）两条。

运行：cd q25_recjoin && python tests/verify.py
"""
import gc
import os
import struct
import sys
import threading
import time
import tracemalloc
from fractions import Fraction

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import cases      # noqa: E402
import check      # noqa: E402
import core       # noqa: E402
import witness    # noqa: E402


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


def same(got, exp):
    for k in ("frames", "pairs", "unmatched_a", "unmatched_b", "evicted",
              "peak", "skipped"):
        if got[k] != exp[k]:
            return False
    if list(got["skip_codes"]) != list(exp["skip_codes"]):
        return False
    for k in ("diff_sum", "abs_diff_sum"):
        e = exp[k]
        if abs(float(got[k]) - e) > 1e-12 * max(abs(e), 1e-300):
            return False
    return True


def strict(got, exp):
    """比 check.verify 更严：数值必须逐位相同（定点实现应做到）。"""
    if not same(got, exp):
        return False
    if got["diff_sum"] != float(exp["diff_sum"]):
        return False
    if got["abs_diff_sum"] != float(exp["abs_diff_sum"]):
        return False
    return True


def c1():
    forms = ("mix", "pairs", "skew", "conflict", "tail")
    modes = (("whole", 0), ("byte", 0), ("edge", 0), ("random", 2),
             ("random", 7), ("random", 1000))
    n = 0
    for case in forms:
        raw, _ = cases.stream(case, 7)
        exp = check.exact(raw)
        ref = witness.join([raw])
        for mode, k in modes:
            got = core.join(cases.split(raw, mode, seed=k, k=k))
            assert same(got, exp), (case, mode, k, got, exp)
            assert same(got, ref), (case, mode, k, got, ref)
            n += 1
    print("PASS C1 five pairing forms x 6 splits, %d cases, exact+witness agree" % n)


def c2():
    raw, _ = cases.stream("tiny", 19)
    exp = check.exact(raw)
    n = len(raw)
    count = 0
    for i in range(n + 1):
        for j in range(i, n + 1):
            got = core.join([raw[:i], raw[i:j], raw[j:]])
            assert same(got, exp), (i, j, got, exp)
            count += 1
    print("PASS C2 all two-cut enumerations (%d cuts) agree" % count)


def c3():
    for case in ("scale", "cancel", "subnormal"):
        raw, _ = cases.stream(case, 9)
        for mode in ("whole", "byte", "edge"):
            got = core.join(cases.split(raw, mode))
            exp = check.exact(raw)
            assert strict(got, exp), (case, mode, got, exp)
            assert same(got, witness.join([raw]), )
    # 合成极差混排：3e38 与次正规同框，必须与精确有理数逐位一致
    tiny = struct.unpack("<f", struct.pack("<I", 1))[0]
    frames = []
    for i in range(64):
        frames.append(raw_frame(1, 4, i, 3e38 if i % 2 else tiny * (i + 1)))
        frames.append(raw_frame(2, 4, i, -3e38 if i % 2 else -tiny * (i + 1)))
    blob = b"".join(frames)
    got = core.join([blob])
    exp = check.exact(blob)
    assert strict(got, exp), (got, exp)
    print("PASS C3 scale/cancel/subnormal + 3e38-subnormal mix bitwise equal to exact")


def c4():
    raw, _ = cases.stream("evict", 13)
    exp = check.exact(raw)
    assert exp["peak"] == 4096 and exp["evicted"] >= 30
    got = core.join(cases.split(raw, "byte"))
    assert same(got, exp), (got, exp)
    # 尾部残帧静默丢弃，字节/帧自报一致
    tail, _ = cases.stream("tail", 3)
    core.reset_stats()
    r = core.join([tail])
    st = core.stats()
    assert st["bytes"] == len(tail)
    assert st["frames"] == r["frames"]
    assert same(r, check.exact(tail)), (r, check.exact(tail))
    print("PASS C4 eviction peak=%d evicted=%d via byte split; tail silent, self-report ok"
          % (got["peak"], got["evicted"]))


def peak_of(fn):
    tracemalloc.start()
    tracemalloc.reset_peak()
    r = fn()
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return r, peak


def c5():
    outs = []
    for name, case, limit in (("4KB", "mix", 4096), ("1MB", "big", 1048576),
                              ("4MB", "big", 4194304)):
        base = cases.stream(case, 5)[0]
        blob = (base * (limit // len(base) + 1))[:limit]
        core.reset_stats()
        got, peak = peak_of(lambda: core.join([blob]))
        st = core.stats()
        assert peak <= 4096, (name, peak)
        assert st["staging"] <= 4096, (name, st["staging"])
        assert st["bytes"] == len(blob) and st["frames"] == got["frames"]
        outs.append("%s peak=%d staging=%d" % (name, peak, st["staging"]))
    print("PASS C5 " + "; ".join(outs))


def c6():
    raw, _ = cases.stream("bulk", 12)
    parts = cases.split(raw, "whole")
    core.join(parts)
    ta, tb = check.best_pair(lambda: witness.join(parts),
                             lambda: core.join(parts), reps=5)
    ratio = ta / max(tb, 1e-9)
    assert ratio >= 20.0, ratio
    blob = cases.stream("steady", 22)[0]
    small = cases.head(blob, 16384)
    big = cases.head(blob, 163840)
    for _ in range(3):
        core.join([small])
        core.join([big])
    ts, tbg = check.per_unit_pair(lambda: core.join([small]),
                                  lambda: core.join([big]),
                                  len(small), len(big), reps=11)
    rise = tbg / ts - 1.0
    assert rise <= 0.10, rise
    docs = []
    for case in ("mix", "pairs", "skew", "conflict"):
        r, _n = cases.stream(case, 41)
        docs.append((r, check.exact(r)))
    errs = []
    barrier = threading.Barrier(8)

    def work(k):
        try:
            barrier.wait()
            for rep in range(2):
                r, exp = docs[(k + rep) % len(docs)]
                assert same(core.join(cases.split(r, "edge")), exp)
        except Exception as ex:  # noqa: BLE001
            errs.append(repr(ex))

    ths = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    assert not errs, errs[:1]
    print("PASS C6 ratio=%.1fx per-frame-rise=%.1f%% 8-thread consistent"
          % (ratio, rise * 100))


def c7():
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
                raise AssertionError("fatal %d not raised" % code)
            except ValueError as e:
                assert e.args and e.args[0] == code, (code, e.args)
    for code, chunk, nfr in skip:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            got = core.join(parts)
            assert got["frames"] == nfr and got["skipped"] == 1, (code, got)
            assert got["skip_codes"][code - 40004] == 1, (code, got)
    # 致命型之后入口仍可继续（状态复位）
    good, _ = cases.stream("mix", 5)
    try:
        core.join([good, raw_frame(side=0, width=2)])
    except ValueError:
        pass
    raw,_ = cases.stream("evict", 13)
    again = core.join(cases.split(raw, "byte"))
    assert same(again, check.exact(raw)), again
    print("PASS C7 six malformed classes unique codes; fatal resets and entry continues")


def main():
    gc.disable()
    try:
        c1(); c2(); c3(); c4(); c5(); c6(); c7()
    finally:
        gc.enable()
    print("OK verify")


if __name__ == "__main__":
    main()
