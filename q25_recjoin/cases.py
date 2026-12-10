
"""双流连接流构造（按种子生成；验收侧另有未公开的形态）。

一帧 = 头部 4 字节 + 定长取值，帧首尾相接、不留分隔：
  侧别 u8（1 = 事件侧、2 = 参照侧）、取值宽度 u8（1/2/4）、键值 u16 小端（0..65534）、
  随后一个取值。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
同一键在同一时刻最多只有一条待匹配帧：异侧到达即配对并消耗，同侧再次到达按重复或
冲突计数丢弃。待匹配帧超过 4096 条时最旧的一条被挤出窗口。
流尾不足一帧的残量静默丢弃。
"""
import random
import struct

WIN = 4096
RESERVED = 0xFFFF
PUBLIC = ("mix", "pairs", "skew", "conflict", "evict", "tiny", "scale", "cancel",
          "subnormal", "tail", "bulk", "mid", "big", "empty")


def frame(side, width, key, value):
    if width == 1:
        body = struct.pack("<b", int(value))
    elif width == 2:
        body = struct.pack("<h", int(value))
    else:
        body = struct.pack("<f", float(value))
    return bytes([side]) + bytes([width]) + struct.pack("<H", key) + body


def _frames(case, seed):
    rnd = random.Random(seed)
    if case == "empty":
        return []
    if case == "mix":
        out = []
        keys = list(range(16))
        for i in range(48):
            k = keys[i % len(keys)]
            side = 1 if (i // len(keys)) % 2 == 0 else 2
            w = (1, 2, 4)[i % 3]
            out.append(frame(side, w, k, (i * 7) % 200 - 100 if w == 1 else
                             (i * 91) % 20000 - 10000 if w == 2 else round(i * 0.375 - 8.0, 3)))
        return out
    if case == "pairs":
        out = []
        for i in range(30):
            w = (2, 4)[i % 2]
            v = round(rnd.uniform(-500, 500), 3)
            out.append(frame(1, w, i, v))
            out.append(frame(2, w, i, round(v - 0.25, 3)))
        return out
    if case == "skew":
        out = []
        for i in range(40):
            out.append(frame(1, 2, i, i * 11 - 200))
        for i in range(5):
            out.append(frame(2, 4, i * 5, round(i * 0.5, 3)))
        return out
    if case == "conflict":
        out = [frame(1, 2, 7, 100), frame(1, 2, 7, 200), frame(1, 2, 7, 100),
               frame(1, 2, 7, 100), frame(2, 2, 7, 150), frame(2, 2, 7, 400)]
        return out
    if case == "evict":
        out = []
        for i in range(WIN + 40):
            out.append(frame(1, 2, i % 65000, i % 300 - 150))
        for i in range(10):
            out.append(frame(2, 2, i % 65000, 1 - i))
        return out
    if case == "tiny":
        return [frame(1, 1, 3, 5), frame(2, 1, 3, 2), frame(1, 2, 4, -7),
                frame(1, 2, 4, -8)]
    if case == "scale":
        return [frame(1, 4, 0, 3e38), frame(2, 4, 0, -3e38),
                frame(1, 4, 1, 1e30), frame(2, 4, 1, -1e30),
                frame(1, 2, 2, 30000), frame(2, 2, 2, -30000),
                frame(1, 1, 3, 127), frame(2, 1, 3, -128)]
    if case == "cancel":
        big = float(2 ** 30)
        return [frame(1, 4, 0, big), frame(2, 4, 0, big),
                frame(1, 4, 1, -big), frame(2, 4, 1, -big),
                frame(1, 1, 2, 7), frame(2, 1, 2, 7),
                frame(1, 2, 3, 1024), frame(2, 2, 3, 1024)]
    if case == "subnormal":
        tiny = 1.401298464324817e-45
        return [frame(1, 4, 0, tiny), frame(2, 4, 0, -tiny),
                frame(1, 4, 1, 2 * tiny), frame(2, 4, 1, tiny),
                frame(1, 1, 2, -1), frame(2, 1, 2, 1)]
    if case == "tail":
        out = _frames("pairs", seed)
        last = frame(1, 4, 60000, 1.5)
        out.append(last[:6])
        out.append(last[:2])
        return out
    if case == "steady":
        out = []
        for i in range(40000):
            k = i % 1000
            if i % 2 == 0:
                out.append(frame(1, 2, k, i % 500 - 250))
            else:
                out.append(frame(2, 2, k, 3 - i % 11))
        return out
    if case in ("bulk", "mid", "big"):
        n = {"bulk": 2000, "mid": 40000, "big": 62000}[case]
        out = []
        for i in range(n):
            if i % 20 == 19:
                out.append(frame(2, 2, (i * 7) % 60000, i % 500 - 250))
            else:
                out.append(frame(1, 2, i % 60000, i % 400 - 200))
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
        if i + 4 > n:
            break
        w = data[i + 1]
        if w > 4:
            break
        need = 4 + wl[w]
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
