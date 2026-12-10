
"""观测流构造（按种子生成；验收侧另有未公开的形态）。

一帧 = 头部 9 字节 + 定长取值，帧首尾相接、不留分隔：
  来源编号 u8（0..3）、键值 u32 小端（0..1048575）、取值宽度 u8（1/2/4）、
  权重 u8（1..127）、取值个数 u16 小端（1..256），随后逐值排列。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
同一键值在最近 8192 条已入账观测内只算一次，之后送达的按重复计数丢弃；
键被挤出窗口后再次送达按新观测入账。
流尾不足一帧的残量静默丢弃。
"""
import random
import struct

MAXCNT = 256
KEYS = 1 << 20
WIN = 8192
SOURCES = 4
PUBLIC = ("mix", "dup", "window", "wide", "tiny", "scale", "cancel", "subnormal",
          "tail", "bulk", "mid", "big", "empty")


def _vals(w, cnt, rnd, lo=-1000.0, hi=1000.0):
    if w == 1:
        return [rnd.randint(-127, 127) for _ in range(cnt)]
    if w == 2:
        return [rnd.randint(-30000, 30000) for _ in range(cnt)]
    return [round(rnd.uniform(lo, hi), 3) for _ in range(cnt)]


def frame(source, key, width, weight, values):
    if width == 1:
        body = struct.pack("<%db" % len(values), *[int(x) for x in values])
    elif width == 2:
        body = struct.pack("<%dh" % len(values), *[int(x) for x in values])
    else:
        body = struct.pack("<%df" % len(values), *values)
    return (bytes([source]) + struct.pack("<I", key) + bytes([width])
            + bytes([weight]) + struct.pack("<H", len(values)) + body)


def _frames(case, seed):
    rnd = random.Random(seed)
    if case == "empty":
        return []
    if case == "mix":
        out = []
        for i in range(48):
            w = (1, 2, 4)[i % 3]
            out.append(frame(i % 4, 1000 + i, w, 1 + (i * 7) % 127,
                             _vals(w, 1 + i % 8, rnd)))
        return out
    if case == "dup":
        out = []
        for i in range(36):
            w = (2, 4)[i % 2]
            out.append(frame(i % 3, 200 + i, w, 1 + i % 5, _vals(w, 1 + i % 4, rnd)))
        out.extend([out[i] for i in (2, 5, 9, 11, 17)])
        return out
    if case == "window":
        out = []
        for i in range(WIN + 24):
            out.append(frame(i % 4, i, 1, 1 + i % 13, (i % 200 - 100,)))
        for i in range(8):
            # 仍在窗口内的键重放：必须按重复丢弃
            out.append(frame(i % 4, WIN + 16 + i, 1, 1 + i % 13, (i,)))
        for i in range(8):
            # 已被挤出窗口的键重放：必须按新观测入账
            out.append(frame(i % 4, i, 1, 1 + i % 13, (i % 200 - 100,)))
        return out
    if case == "wide":
        out = []
        for i in range(2):
            w = (4, 2)[i % 2]
            out.append(frame(i, 5000 + i, w, 97, _vals(w, 128, rnd)))
        return out
    if case == "tiny":
        return [frame(0, 1, 1, 3, (2, -5)), frame(2, 2, 2, 1, (7,)),
                frame(1, 3, 4, 5, (1.5, -0.5))]
    if case == "scale":
        return [frame(0, 0, 4, 3, (1e30, -1e30, 1e-30)),
                frame(1, 1, 4, 127, (3e38, -3e38, 7.0)),
                frame(2, 2, 2, 5, (30000, -30000, 1)),
                frame(3, 3, 1, 9, (127, -128)),
                frame(0, 4, 4, 1, (1e-30, 1e30, -1e30))]
    if case == "cancel":
        big = float(2 ** 30)
        return [frame(0, 0, 4, 1, (big, -big, 5e-30, -5e-30)),
                frame(1, 1, 4, 127, (-big, big, -5e-30, 5e-30)),
                frame(2, 2, 1, 3, (7, -7)),
                frame(3, 3, 2, 2, (1024, -1024))]
    if case == "subnormal":
        tiny = 1.401298464324817e-45
        return [frame(0, 0, 4, 1, (tiny, -tiny, 2 * tiny, -3 * tiny)),
                frame(1, 1, 4, 7, (tiny, tiny, tiny)),
                frame(2, 2, 1, 1, (-1, 1)),
                frame(3, 3, 2, 1, (2, -2))]
    if case == "tail":
        out = _frames("mix", seed)
        last = frame(0, 9999, 4, 3, (1.5, 2.5, 3.5))
        out.append(last[:12])
        out.append(last[:6])
        return out
    if case in ("bulk", "mid", "big"):
        n, cnt = {"bulk": (40, 64), "mid": (20000, 16), "big": (62000, 16)}[case]
        out = []
        for i in range(n):
            out.append(frame(i % 4, i % KEYS, 4, 1 + i % 127,
                             [round(rnd.uniform(-1e4, 1e4), 3) for _ in range(cnt)]))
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
        if i + 9 > n:
            break
        w = data[i + 5]
        cnt = data[i + 7] | (data[i + 8] << 8)
        if w > 4:
            break
        need = 9 + cnt * wl[w]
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
