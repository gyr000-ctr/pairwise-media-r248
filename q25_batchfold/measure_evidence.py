"""约束核对证据脚本（只读测量，不修改 check.py / cases.py / witness.py / bench.py）。

用法：
    cd q25_batchfold && python measure_evidence.py

输出：C3 精度逐位比对、C5 三档 tracemalloc 新增峰值与暂存、
C6 与只读参照的吞吐倍数（复用 check.best_pair）、10 倍规模每字节耗时涨幅
（复用 check.per_unit_pair）。
"""
import gc
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cases  # noqa: E402
import check  # noqa: E402
import core  # noqa: E402
import witness  # noqa: E402


def bit_parity():
    """公开五类形态 × 全部切分：core 与 witness / check.exact 逐字段（含浮点位）一致。"""
    n_cmp = 0
    float_diffs = 0
    for case in ("mix", "dup", "wide", "gap", "tail"):
        raw, _ = cases.stream(case, 7)
        exp = check.exact(raw)
        ref = witness.fold([raw])
        for mode, k in (("whole", 0), ("byte", 0), ("edge", 0),
                        ("random", 2), ("random", 7), ("random", 1000)):
            parts = cases.split(raw, mode, seed=k, k=k)
            got = core.fold(parts)
            n_cmp += 1
            for key in ("frames", "count", "shards", "dedup", "skipped",
                        "min", "max", "skip_codes"):
                assert got[key] == ref[key] == exp[key], (case, mode, key, got[key], ref[key])
            for key in ("bias_sum", "sum", "abs_sum"):
                if got[key] != ref[key] or got[key] != exp[key]:
                    float_diffs += 1
                    raise AssertionError((case, mode, key, got[key], ref[key], exp[key]))
    print("C1/C3 BIT-PARITY OK: %d (case, split) comparisons, 0 float bit-diffs" % n_cmp)


def memory():
    print("C5 memory (check.peak_of)")
    for name, case, limit in (("4KB", "mix", 4096),
                              ("1MB", "mid", 1 << 20),
                              ("4MB", "big", 4 << 20)):
        blob = cases.stream(case, 5)[0][:limit]
        core.reset_stats()
        got, peak = check.peak_of(lambda: core.fold([blob]))
        st = core.stats()
        assert peak <= check.MEM_MAX, (name, peak)
        assert st["staging"] <= check.MEM_MAX
        assert st["bytes"] == len(blob)
        assert st["frames"] == got["frames"]
        print("  %-4s input=%8d B  tracemalloc_peak=%4d B (<=4096)  staging=%d B  "
              "bytes_stat=%d  frames=%d"
              % (name, len(blob), peak, st["staging"], st["bytes"], got["frames"]))


def throughput():
    raw, _ = cases.stream("bulk", 12)
    parts = cases.split(raw, "whole")
    core.fold(parts)
    tb, tn = check.best_pair(lambda: witness.fold(parts),
                              lambda: core.fold(parts), reps=3)
    ratio = tb / max(tn, 1e-9)
    assert ratio >= check.ACCEL, ratio
    print("C6 throughput bulk bytes=%d  witness_min=%.3f ms  core_min=%.3f ms  ratio=%.2fx (>=20)"
          % (len(raw), tb * 1e3, tn * 1e3, ratio))


def scaling():
    blob = cases.stream("mid", 22)[0]
    small = cases.head(blob, 16384)
    big = cases.head(blob, 163840)
    del blob
    gc.collect()
    for _ in range(3):
        core.fold([small])
        core.fold([big])
    t_small, t_big = check.per_unit_pair(lambda: core.fold([small]),
                                        lambda: core.fold([big]),
                                        len(small), len(big), reps=11)
    growth = t_big / t_small - 1.0
    assert growth <= check.DROP, growth
    print("C6 scale10x small=%d B %.2f ns/B ; big=%d B %.2f ns/B ; per-byte growth=%.2f%% (<=10%%)"
          % (len(small), t_small * 1e9, len(big), t_big * 1e9, 100.0 * growth))


def precision():
    print("C3 high-precision spots (core == exact Fraction == witness, bitwise)")
    for case in ("scale", "cancel", "subnormal"):
        raw, _ = cases.stream(case, 9)
        g = core.fold([raw])
        e = check.exact(raw)
        w = witness.fold([raw])
        for key in ("bias_sum", "sum", "abs_sum", "min", "max"):
            assert g[key] == e[key] == w[key], (case, key, g[key], e[key], w[key])
        print("  %-10s sum=%.17g abs_sum=%.17g min=%r max=%r"
              % (case, g["sum"], g["abs_sum"], g["min"], g["max"]))


if __name__ == "__main__":
    bit_parity()
    precision()
    memory()
    throughput()
    scaling()
    print("MEASURE EVIDENCE OK")
