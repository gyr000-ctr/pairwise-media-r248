
"""分片折叠流构造（按种子生成；验收侧另有未公开的形态）。

一帧 = 头部 14 字节 + 定长取值，帧首尾相接、不留分隔：
  分片号 u8（0..15）、重放序号 u16 小端（0..1023）、取值宽度 u8（1/2/4）、
  取值个数 u16 小端（1..512）、对齐基准 f64 小端，随后逐值排列。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
同一 (分片号, 重放序号) 只入账一次，之后重放送达的按重复计数丢弃。
流尾不足一帧的残量静默丢弃。
"""
import random
import struct

MAXCNT = 512
SEQS = 1024
SHARDS = 16
PUBLIC = ("mix", "dup", "wide", "gap", "tiny", "scale", "cancel", "subnormal",
          "tail", "bulk", "mid", "big", "empty")


def _vals(w, cnt, rnd, lo=-1000.0, hi=1000.0):
    if w == 1:
        return [rnd.randint(-127, 127) for _ in range(cnt)]
    if w == 2:
        return [rnd.randint(-30000, 30000) for _ in range(cnt)]
    return [round(rnd.uniform(lo, hi), 3) for _ in range(cnt)]


def frame(shard, seq, width, values, bias=0.0):
    if width == 1:
        body = struct.pack("<%db" % len(values), *[int(v) for v in values])
    elif width == 2:
        body = struct.pack("<%dh" % len(values), *[int(v) for v in values])
    else:
        body = struct.pack("<%df" % len(values), *values)
    return (bytes([shard]) + struct.pack("<H", seq) + bytes([width])
            + struct.pack("<H", len(values)) + struct.pack("<d", bias) + body)


def _frames(case, seed):
    rnd = random.Random(seed)
    if case == "empty":
        return []
    if case == "mix":
        out = []
        for i in range(64):
            w = (1, 2, 4)[i % 3]
            cnt = 1 + (i * 5) % 16
            out.append(frame(i % 4, i // 4, w, _vals(w, cnt, rnd),
                             round(rnd.uniform(-5.0, 5.0), 3)))
        return out
    if case == "dup":
        out = []
        for i in range(40):
            w = (2, 4)[i % 2]
            cnt = 1 + i % 6
            out.append(frame(i % 3, i, w, _vals(w, cnt, rnd),
                             round(rnd.uniform(-2.0, 2.0), 3)))
        out.extend(out[3:19])
        return out
    if case == "wide":
        out = []
        for i in range(3):
            w = (4, 2)[i % 2]
            out.append(frame(i, 500 + i, w, _vals(w, 512, rnd), i * 0.5))
        return out
    if case == "gap":
        out = []
        for i in range(48):
            w = (1, 2, 4)[i % 3]
            out.append(frame(i % 8, (i * 37) % SEQS, w, _vals(w, 1 + i % 9, rnd), i * 0.25))
        return out
    if case == "tiny":
        return [frame(0, 1, 1, (3, -4), 0.5), frame(1, 2, 2, (7,), -1.5),
                frame(0, 3, 4, (1.5, -2.25), 2.0)]
    if case == "scale":
        out = [frame(0, 0, 4, (1e30, -1e30, 1e-30, 3e38), 0.0),
               frame(1, 0, 4, (-3e38, 7.0, 1e30), 1e30),
               frame(2, 0, 2, (30000, -30000, 1), -1e18),
               frame(3, 0, 1, (127, -128, 5), 2 ** 40)]
        out.append(frame(0, 1, 4, (1e-30, 1e30, -1e30), 0.0))
        out.append(frame(1, 1, 1, (-127, 127), 2 ** 41))
        return out
    if case == "cancel":
        big = float(2 ** 40)
        out = [frame(0, 0, 4, (big, -big, 1.0, -1.0), big),
               frame(1, 0, 4, (-big, big, -1.0, 1.0), -big),
               frame(2, 0, 1, (1, -1, 1, -1), 0.0),
               frame(3, 0, 2, (0, 0, 0, 0), 0.0)]
        return out
    if case == "subnormal":
        tiny = 1.401298464324817e-45
        out = [frame(0, 0, 4, (tiny, -tiny, 2 * tiny, -3 * tiny), 0.0),
               frame(1, 0, 4, (tiny, tiny, tiny), tiny),
               frame(2, 0, 1, (-1, 1), 0.0),
               frame(3, 0, 2, (2, -2), 0.0)]
        return out
    if case == "tail":
        out = _frames("mix", seed)
        last = frame(0, 900, 4, (1.5, 2.5), 1.0)
        out.append(last[:9])
        out.append(last[:3])
        return out
    if case in ("bulk", "mid", "big"):
        n, cnt, w = {"bulk": (60, 256, 2), "mid": (7200, 64, 2),
                     "big": (7600, 256, 2)}[case]
        out = []
        for i in range(n):
            out.append(frame(i % 16, i % SEQS, w, _vals(w, cnt, rnd), (i % 7) * 0.125))
        return out
    raise ValueError(case)


def stream(case="mix", seed=7):
    """返回 (字节串, 帧数)。"""
    fr = _frames(case, seed)
    return b"".join(fr), len(fr)


def _bounds(data):
    """按帧长切出的边界位置（流尾残量不计）。"""
    out = []
    i = 0
    n = len(data)
    wl = (0, 1, 2, 0, 4)
    while i < n:
        if i + 14 > n:
            break
        w = data[i + 3]
        cnt = data[i + 4] | (data[i + 5] << 8)
        if w > 4:
            break
        need = 14 + cnt * wl[w]
        if i + need > n:
            break
        i += need
        out.append(i)
    return out


def head(data, last):
    """取不超过 last 字节、且以完整帧收尾的前缀。"""
    cut = 0
    for b in _bounds(data):
        if b > last:
            break
        cut = b
    return data[:cut]


def split(data, mode="whole", seed=7, k=2):
    """把字节串切成片段列表（whole / byte / edge / random）。"""
    n = len(data)
    if mode == "whole":
        return [data]
    if mode == "byte":
        return [data[i:i + 1] for i in range(n)] or [b""]
    if mode == "edge":
        cuts = set()
        for b in _bounds(data):
            cuts.add(b)
            if b >= 1:
                cuts.add(b - 1)
            if b >= 2:
                cuts.add(b - 2)
        out = []
        prev = 0
        for c in sorted(c for c in cuts if 0 < c < n):
            out.append(data[prev:c])
            prev = c
        out.append(data[prev:])
        return out or [b""]
    if mode == "random":
        rnd = random.Random(seed)
        m = min(k, max(n - 1, 0))
        cuts = sorted(rnd.sample(range(1, n), m)) if n > 1 else []
        out = []
        prev = 0
        for c in cuts:
            out.append(data[prev:c])
            prev = c
        out.append(data[prev:])
        return out or [b""]
    raise ValueError(mode)
