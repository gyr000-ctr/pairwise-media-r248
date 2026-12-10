
"""摘要记录流构造（按种子生成；验收侧另有未公开的形态）。

一帧 = 类型字节 + 载荷，帧首尾相接、不留分隔：
  定义帧（1）：键长 1..63、键名（可打印 ASCII）、取值宽度 0/1/2/4、取值；
  回指帧（2）：回指距离 u16 小端、取值宽度 0/1/2/4、取值。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
回指距离 1 指最近一次定义；窗口只保留最近 4096 次定义，更早的被挤出。
流尾不足一帧的残量不是错误帧，静默丢弃。
"""
import random
import struct

MAXWIN = 4096
MAXKEY = 63
PUBLIC = ("dense", "sparse", "refheavy", "widthmix", "steady", "tail", "tiny",
          "scale", "cancel", "subnormal", "bulk", "mid", "big", "empty")


def _val(w, v):
    if w == 0:
        return b""
    if w == 1:
        return struct.pack("<b", int(v))
    if w == 2:
        return struct.pack("<h", int(v))
    return struct.pack("<f", float(v))


def define(key, width=0, value=0.0):
    if isinstance(key, str):
        key = key.encode("ascii")
    return bytes([1, len(key)]) + key + bytes([width]) + _val(width, value)


def ref(dist, width=0, value=0.0):
    return bytes([2]) + struct.pack("<H", dist) + bytes([width]) + _val(width, value)


def _pick(rnd, w):
    if w == 1:
        return rnd.randint(-127, 127)
    if w == 2:
        return rnd.randint(-30000, 30000)
    return round(rnd.uniform(-1e6, 1e6), 3)


def _mix(rnd, count, refs_per_define=1, keylen=5):
    """先铺若干定义帧，再夹着回指帧；距离只在窗口存活范围内取。"""
    out = []
    widths = []
    head = 0
    for i in range(count):
        live = len(widths) - head
        if not live or i % (refs_per_define + 1) == 0:
            w = (1, 2, 4, 0, 2, 4)[i % 6]
            key = ("s%04d" % i) + "]" * (keylen - 5)
            out.append(define(key, w, _pick(rnd, w)))
            widths.append(w)
            if len(widths) - head > MAXWIN:
                head += 1
        else:
            d = rnd.randint(1, live)
            w = widths[len(widths) - d]
            out.append(ref(d, w, _pick(rnd, w)))
    return out


def _frames(case, seed):
    rnd = random.Random(seed)
    if case == "empty":
        return []
    if case == "dense":
        out = []
        for i in range(48):
            w = (1, 2, 4, 0)[i % 4]
            out.append(define("k%03d" % i, w, _pick(rnd, w)))
        return out
    if case == "sparse":
        out = []
        widths = []
        for i in range(24):
            w = (1, 2, 4)[i % 3]
            out.append(define("q%02d" % i, w, _pick(rnd, w)))
            widths.append(w)
        for _ in range(120):
            d = rnd.randint(1, len(widths))
            w = widths[-d]
            out.append(ref(d, w, _pick(rnd, w)))
        return out
    if case == "refheavy":
        out = [define("r0", 2, 11), define("r1", 4, -2.5), define("r2", 1, -7)]
        for i in range(240):
            d = 1 + (i * 7) % 3
            w = (1, 4, 2)[d - 1]
            out.append(ref(d, w, _pick(rnd, w)))
        return out
    if case == "widthmix":
        out = []
        widths = []
        for i in range(96):
            if i % 2 == 0:
                w = (1, 2, 4, 0)[i // 2 % 4]
                out.append(define("m%03d" % i, w, _pick(rnd, w)))
                widths.append(w)
            else:
                d = rnd.randint(1, len(widths))
                w = widths[-d]
                out.append(ref(d, w, _pick(rnd, w)))
        return out
    if case == "none":
        out = []
        widths = []
        for i in range(40):
            if i % 3 or not widths:
                out.append(define("n%02d" % i, 0))
                widths.append(0)
            else:
                d = rnd.randint(1, len(widths))
                out.append(ref(d, widths[-d]))
        return out
    if case == "tail":
        out = _frames("dense", seed)
        out.append(define("kx", 4, 1.5)[:5])
        out.append(define("ky", 2, 3)[:2])
        return out
    if case == "tiny":
        return [define("a", 1, 3), ref(1, 1, -2), define("bb", 2, 7), ref(2, 2, 5)]
    if case == "scale":
        out = []
        pat = (1e30, -1e30, 1e-30, 3e38, -3e38, 7.0)
        widths = []
        for i, v in enumerate(pat):
            w = (4, 4, 4, 4, 4, 4)[i % 6]
            out.append(define("s%02d" % i, w, v))
            widths.append(w)
        out.append(define("s91", 1, 9))
        widths.append(1)
        out.append(define("s92", 2, -3000))
        widths.append(2)
        for i in range(48):
            d = rnd.randint(1, len(widths))
            w = widths[-d]
            out.append(ref(d, w, pat[i % 6] if w == 4 else (3 if w == 1 else -77)))
        return out
    if case == "cancel":
        out = [define("c0", 4, 1e30), define("c1", 4, -1e30),
               define("c2", 4, 3.5), define("c3", 1, 9), define("c4", 2, -4)]
        out.append(ref(4, 4, 4.5))
        out.append(ref(3, 1, -9))
        out.append(ref(2, 2, 4))
        return out
    if case == "subnormal":
        tiny = 1.401298464324817e-45
        out = [define("u0", 4, tiny), define("u1", 4, -tiny),
               define("u2", 4, 2 * tiny), define("u3", 4, -3 * tiny),
               define("u4", 1, -1), define("u5", 2, 2)]
        out.append(ref(5, 4, tiny))
        out.append(ref(4, 1, 1))
        out.append(ref(3, 2, -2))
        return out
    if case == "steady":
        out = []
        widths = []
        head = 0
        for i in range(120000):
            w = (1, 2, 4)[i % 3]
            live = len(widths) - head
            if i % 5 == 4 and live:
                d = 1 + (i * 7) % live
                tw = widths[len(widths) - d]
                out.append(ref(d, tw, _pick(rnd, tw)))
            else:
                out.append(define("k%04d" % i, w, _pick(rnd, w)))
                widths.append(w)
                if len(widths) - head > MAXWIN:
                    head += 1
        return out
    if case in ("bulk", "mid", "big"):
        n = {"bulk": 600, "mid": 36000, "big": 140000}[case]
        return _mix(rnd, n, refs_per_define=1, keylen=48)
    raise ValueError(case)


def stream(case="dense", seed=7):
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
        t = data[i]
        if t == 1:
            if i + 2 > n:
                break
            kl = data[i + 1]
            if kl == 0 or kl > MAXKEY:
                break
            if i + 3 + kl > n:
                break
            w = data[i + 2 + kl]
            need = 3 + kl + (wl[w] if w < 5 else 0)
        elif t == 2:
            if i + 4 > n:
                break
            w = data[i + 3]
            need = 4 + (wl[w] if w < 5 else 0)
        else:
            break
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
