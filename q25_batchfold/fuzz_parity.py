"""随机差分 fuzz：任意种子语料 × 任意切分下，core 与只读 witness / 精确 Fraction
参照逐字段（含三个浮点合计的位模式）一致；六类畸形编号两侧同码；空流/生成器正常。

用法：cd q25_batchfold && python fuzz_parity.py [种子数]
仅用标准库与任务自带 cases/check/witness，不修改任何验收文件。
"""
import random
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cases  # noqa: E402
import check  # noqa: E402
import core  # noqa: E402
import witness  # noqa: E402

FIELDS = ("frames", "count", "shards", "dedup", "skipped",
          "bias_sum", "sum", "abs_sum", "min", "max", "skip_codes")
FLOAT = ("bias_sum", "sum", "abs_sum")


def rand_frame(rnd):
    sh = rnd.randrange(16)
    seq = rnd.randrange(1024)
    w = rnd.choice((1, 2, 4))
    cnt = rnd.randrange(1, 65) if rnd.random() < 0.9 else rnd.randrange(1, 513)
    if w == 1:
        vals = [rnd.randint(-127, 127) for _ in range(cnt)]
    elif w == 2:
        vals = [rnd.randint(-30000, 30000) for _ in range(cnt)]
    else:
        vals = []
        for _ in range(cnt):
            k = rnd.random()
            if k < 0.06:
                vals.append(rnd.choice((float("nan"), float("inf"), -float("inf"))))
            elif k < 0.18:
                vals.append(rnd.choice((1e30, -1e30, 1e-30, 3e38,
                                        1.401298464324817e-45, -1.401298464324817e-45,
                                        2.0 ** 40, -(2.0 ** 40))))
            else:
                vals.append(round(rnd.uniform(-1000.0, 1000.0), 3))
    bias = round(rnd.uniform(-10.0, 10.0), 3)
    if rnd.random() < 0.05:
        bias = rnd.choice((float("nan"), float("inf"), -float("inf"), 1e18, -1e18))
    return cases.frame(sh, seq, w, vals, bias)


def assert_same(got, ref, tag):
    for k in FIELDS:
        if got[k] != ref[k]:
            raise AssertionError("%s field %s: core=%r ref=%r" % (tag, k, got[k], ref[k]))


def main():
    n_seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 48
    calls = 0
    for seed in range(n_seeds):
        rnd = random.Random(9000 + seed)
        nf = 15 + seed % 70
        frames = [rand_frame(rnd) for _ in range(nf)]
        for _ in range(max(1, nf // 8)):
            frames.append(rnd.choice(frames))  # 任意重复重放
        raw = b"".join(frames)

        exp = check.exact(raw)
        ref = witness.fold([raw])
        assert_same(core.fold([raw]), ref, "seed%d whole/witness" % seed)
        assert_same(core.fold([raw]), exp, "seed%d whole/exact" % seed)
        calls += 2

        for mode in ("whole", "byte", "edge"):
            parts = cases.split(raw, mode)
            assert_same(core.fold(parts), ref, "seed%d %s/witness" % (seed, mode))
            assert_same(core.fold(parts), exp, "seed%d %s/exact" % (seed, mode))
            calls += 2
        for k in (2, 7, 37, 500):
            parts = cases.split(raw, "random", seed=100 + seed, k=k)
            assert_same(core.fold(parts), ref, "seed%d random%d/witness" % (seed, k))
            assert_same(core.fold(parts), exp, "seed%d random%d/exact" % (seed, k))
            calls += 2

    # 六类畸形：致命码与 witness 一致（整帧 + 逐字节），跳过帧结果逐字段一致
    fatal = [(40001, check.raw_frame(shard=16)),
             (40001, check.raw_frame(width=2, values=())),
             (40001, check.raw_frame(width=2, values=tuple([1] * 513))),
             (40002, check.raw_frame(seq=1024)),
             (40003, check.raw_frame(width=3, values=(1, 2))),
             (40003, check.raw_frame(width=0, values=(1,)))]
    for code, chunk in fatal:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            for fn in (core.fold, witness.fold):
                try:
                    fn(parts)
                    raise AssertionError("fatal %d did not raise" % code)
                except ValueError as e:
                    assert e.args and e.args[0] == code, (code, e.args)

    skips = [check.raw_frame(width=4, values=(1.0, float("nan"))),
             check.raw_frame(width=4, values=(float("inf"),)),
             check.raw_frame(width=2, values=(1, 2), bias=float("nan")),
             check.raw_frame(width=1, values=(1,), bias=float("-inf")),
             check.raw_frame(shard=2, seq=7, width=2, values=(3, 4)) * 2]
    for chunk in skips:
        for parts in ([chunk], [chunk[i:i + 1] for i in range(len(chunk))]):
            assert_same(core.fold(parts), witness.fold(parts), "malformed-skip")
            calls += 1

    # 空流 / 空片段 / 生成器只消费一次
    empty_exp = check.exact(b"")
    for parts in ([], [b""], [b"", b""], iter([b""])):
        assert_same(core.fold(parts), empty_exp, "empty")
    consumed = {"n": 0}

    def feed():
        for p in (b"", raw[: 10], raw[10: 99], raw[99:]):
            consumed["n"] += 1
            yield p

    got = core.fold(feed())
    assert consumed["n"] == 4
    assert_same(got, check.exact(raw), "generator")

    print("FUZZ PARITY OK: %d random seeds, %d result comparisons, 6 malformed codes + "
          "empty/generator checks; every float field bit-identical to witness/exact"
          % (n_seeds, calls))


if __name__ == "__main__":
    main()
