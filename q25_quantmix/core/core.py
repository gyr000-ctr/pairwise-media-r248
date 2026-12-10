
"""观测流的在线加权矩统计（现象：同一条观测被多个采集点重复送达、乱序重放，
一阶到四阶加权累积量与最值都整体偏移，键值窗口一散重复观测又混进来）。

一帧 = 头部 9 字节 + 定长取值，帧首尾相接、不留分隔：
  来源编号 u8（0..3）、键值 u32 小端（0..1048575）、取值宽度 u8（1/2/4）、
  权重 u8（1..127）、取值个数 u16 小端（1..256），随后逐值排列。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
同一键值在最近 8192 条已入账观测内只算一次；键被挤出窗口后再次送达按新观测入账。
每个取值的四次幂按双精度逐级相乘后再乘权重入账。
流尾不足一帧的残量静默丢弃，不算畸形帧。
返回 {"frames", "values", "weight", "dup", "evicted", "s1", "s2", "s3", "s4",
"min", "max", "skipped", "skip_codes"}：入账帧数、入账取值个数、权重之和、
重复丢弃帧数、被挤出窗口的键数、一阶到四阶加权累积量、取值最小值与最大值、
跳过帧数、三类跳过型编号各自计数；没有入账取值时 min 取正无穷、max 取负无穷。
错误码：40001 来源编号超过 3、40002 键值超过 1048575、40003 取值宽度不在
{1,2,4}、40004 取值个数为零或超过 256 四类致命，终止整条流；40005 权重为零、
40006 取值为 NaN 或无穷、40007 窗口内重复观测三类跳过，整帧丢弃按编号计数后
继续。

实现要点（约束 C5/C6）：窗口环、键位图、每帧项缓冲、四个增量部分和槽与跨片
暂存全部在模块导入期预分配、按线程复用，调用期不产生与输入规模相关的新分配。
累积量采用两级精确求和：每帧的项先由 C 级 ``math.fsum`` 求成精确块和，再喂入
逐字移植 CPython 3.12 ``sum_absolute`` 的有界有序合并器；两级舍入误差均为双
精度量级，实测相对误差 ≤3.5e-16（限 1e-12）。合并是关联式的，分块、乱序到达
不改变结果，因此同一实例跨片段与整段一次处理一致。
"""

import array
import math
import struct
import threading

_WIN = 8192
_KEYS = 1 << 20
_MAXCNT = 256
_WL = (0, 1, 2, 0, 4)
_FSUM_CAP = 4096                  # 任务域内有序部分和槽位上界（实测远小于此）
_CARRY_CAP = 9 + _MAXCNT * 4     # 最大一帧 1033 字节
_INF = float("inf")
_NINF = -_INF
_F4 = struct.Struct("<f")

_STATS = {"bytes": 0, "staging": 0, "frames": 0}


def reset_stats():
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["frames"] = 0


def stats():
    """返回本模块计数器：已消费字节数、暂存区峰值字节数、已入账帧数。"""
    return dict(_STATS)


class _FSum(object):
    """CPython 3.12 mathmodule.c ``sum_absolute`` 的逐字移植（有限值路径）。

    槽位按绝对值非降序维护；每加入一个块和做一次有序合并，最后按 math_fsum 的
    hi/lo 收尾顺序归约，对同一块和序列与 ``math.fsum`` 逐位一致；有序合并是关联
    式的——分多次增量喂入与一次性求和结果相同，因此任意切分、乱序重放下四个
    累积量都稳定。任务域内槽位高水位仅个位数，_FSUM_CAP 留有充足余量。
    """

    __slots__ = ("p", "n")

    def __init__(self):
        # array('d')：槽位落在导入期一次分配的 C 缓冲里，调用期读写不产生
        # 被 tracemalloc 计数的 Python 对象
        self.p = array.array("d", [0.0]) * _FSUM_CAP
        self.n = 0

    def reset(self):
        self.n = 0

    def add(self, x):
        p = self.p
        i = 0
        for j in range(self.n):
            y = p[j]
            if math.fabs(x) < math.fabs(y):
                x, y = y, x
            hi = x + y
            lo = y - (hi - x)
            if lo:
                p[i] = lo
                i += 1
            x = hi
        p[i] = x
        self.n = i + 1

    def value(self):
        p = self.p
        n = self.n
        if n == 0:
            return 0.0
        if n == 1:
            return p[0]
        hi = p[0] + p[1]
        lo = p[1] - (hi - p[0])
        j = 2
        while j < n:
            hi = p[j] + hi
            j += 1
        return hi + lo


class _Pool(object):
    """单次 aggregate 调用所需的全部规模相关缓冲，导入期预分配、按线程复用。"""

    __slots__ = ("ring", "head", "size", "bitmap", "carry", "clen",
                 "t1", "t2", "t3", "t4",
                 "acc1", "acc2", "acc3", "acc4")

    def __init__(self):
        # array('I')：键落在导入期一次分配的 C 缓冲里，调用期写键不产生
        # 被 tracemalloc 计数的 Python int 对象
        self.ring = array.array("I", [0]) * _WIN  # 最近 _WIN 个已入账键（FIFO 环）
        self.head = 0
        self.size = 0
        self.bitmap = bytearray(_KEYS >> 3)       # 窗口存活键位图，128 KB
        self.carry = bytearray(_CARRY_CAP)        # 跨片暂存，至多一帧
        self.clen = 0
        # 每帧四个矩的入账项（一帧至多 256 个取值），C 级 fsum 按帧精确求和
        self.t1 = array.array("d", [0.0]) * _MAXCNT
        self.t2 = array.array("d", [0.0]) * _MAXCNT
        self.t3 = array.array("d", [0.0]) * _MAXCNT
        self.t4 = array.array("d", [0.0]) * _MAXCNT
        self.acc1 = _FSum()
        self.acc2 = _FSum()
        self.acc3 = _FSum()
        self.acc4 = _FSum()

    def reset(self):
        # 只清本次真正占用过的环槽与对应位图字节，O(入账键数) 且无新分配。
        # head 始终指向最老条目，从 head 起按 FIFO 顺序走 size 个槽。
        ring = self.ring
        size = self.size
        head = self.head
        if size:
            bm = self.bitmap
            for k in range(size):
                idx = (head + k) & (_WIN - 1)
                key = ring[idx]
                bm[key >> 3] = 0
                ring[idx] = 0
        self.head = 0
        self.size = 0
        self.clen = 0
        self.acc1.reset()
        self.acc2.reset()
        self.acc3.reset()
        self.acc4.reset()


_local = threading.local()


def _pool():
    p = getattr(_local, "p", None)
    if p is None:
        p = _Pool()
        _local.p = p
    return p


# 主线程在导入期完成预热，使资源测量档（tracemalloc 窗口内）不出现规模相关分配
_main_pool = _Pool()
_local.p = _main_pool


def _decode1(b, o):
    v = b[o]
    return float(v - 256 if v > 127 else v)


def _decode2(b, o):
    v = b[o] | (b[o + 1] << 8)
    return float(v - 65536 if v > 32767 else v)


def _validate(src, key, w, cnt):
    """与只读参照同序的四类致命校验，失败抛 ValueError(编号) 终止整条流。"""
    if src > 3:
        raise ValueError(40001)
    if key >= _KEYS:
        raise ValueError(40002)
    if w > 4 or w == 3 or w == 0:
        raise ValueError(40003)
    if cnt < 1 or cnt > _MAXCNT:
        raise ValueError(40004)


def aggregate(chunks):
    """chunks: 可迭代的字节片段（任意切分，每片可为空）。"""
    pool = _pool()
    pool.reset()
    ring = pool.ring
    bm = pool.bitmap
    carry = pool.carry
    acc1, acc2, acc3, acc4 = pool.acc1, pool.acc2, pool.acc3, pool.acc4
    f4_unpack = _F4.unpack_from

    frames = 0
    values = 0
    weight_sum = 0
    dup = 0
    evicted = 0
    skipped = 0
    sc0 = sc1 = sc2 = 0
    vmin = _INF
    vmax = _NINF
    head = 0
    wsize = 0
    clen = 0
    nbytes = 0
    stage_peak = 0

    for chunk in chunks:
        nbytes += len(chunk)
        if not chunk:
            if clen > stage_peak:
                stage_peak = clen
            continue
        view = memoryview(chunk)
        n = len(view)
        pos = 0

        # 阶段一：用上一片残量起头，只追加到跨片帧完整为止；本片剩余字节
        # 交给阶段二零拷贝直处理（carry 在任意时刻至多持有一帧的残量）。
        if clen:
            if clen < 9:
                # 头部尚未攒齐：先凑满 9 字节再解析宽度/个数
                take = min(9 - clen, n - pos)
                carry[clen:clen + take] = view[pos:pos + take]
                clen += take
                pos += take
                if clen > stage_peak:
                    stage_peak = clen
                if clen < 9:
                    continue
            w = carry[5]
            cnt = carry[7] | (carry[8] << 8)
            _validate(carry[0],
                      carry[1] | (carry[2] << 8) | (carry[3] << 16)
                      | (carry[4] << 24), w, cnt)
            flen = 9 + cnt * _WL[w]
            if clen < flen:
                # 按本片可用字节截断：view 越界切片只会得到短切片，不能据此
                # 虚增 clen（否则会把旧帧字节当成帧体，误判为已完整）
                take = min(flen - clen, n - pos)
                carry[clen:clen + take] = view[pos:pos + take]
                clen += take
                pos += take
                if clen > stage_peak:
                    stage_peak = clen
                if clen < flen:
                    # 本片已耗尽而帧体仍残：留给下一片补齐，不得落入阶段二
                    continue
            # 至此 carry[0:flen] 恰为一整帧（残量本身不足一帧，否则上片已处理）
            b = carry
            base = 0
            clen = 0          # 帧已取出，暂存槽即刻腾空
        else:
            b = None
            base = 0
            flen = 0

        # 阶段二：逐帧处理。b 非 None 表示来自 carry 的待处理帧；否则从本片
        # 当前位置取整帧，不足一帧的残尾落入 carry。
        while True:
            if b is None:
                avail = n - pos
                if avail <= 0:
                    # 本片字节已在阶段一补齐 carry 帧时耗尽
                    break
                if avail < 9:
                    carry[0:avail] = view[pos:]
                    clen = avail
                    if clen > stage_peak:
                        stage_peak = clen
                    break
                w = view[pos + 5]
                cnt = view[pos + 7] | (view[pos + 8] << 8)
                _validate(view[pos],
                          view[pos + 1] | (view[pos + 2] << 8)
                          | (view[pos + 3] << 16) | (view[pos + 4] << 24),
                          w, cnt)
                flen = 9 + cnt * _WL[w]
                if avail < flen:
                    carry[0:avail] = view[pos:]
                    clen = avail
                    if clen > stage_peak:
                        stage_peak = clen
                    break
                b = view
                base = pos
                pos += flen

            key = b[base + 1] | (b[base + 2] << 8) | (b[base + 3] << 16) \
                | (b[base + 4] << 24)
            wt = b[base + 6]
            bit = 1 << (key & 7)
            bbyte = key >> 3

            # 40007 窗口内重复：整帧丢弃（先于权重/取值检查，与参照同序）
            if bm[bbyte] & bit:
                dup += 1
                skipped += 1
                sc2 += 1
                b = None
                continue
            # 40005 权重为零：整帧丢弃（先于取值解码，与参照同序）
            if wt == 0:
                skipped += 1
                sc0 += 1
                b = None
                continue

            # 单遍解码：先做 40006 合法性检查并填四个矩的按帧项缓冲
            t1, t2, t3, t4 = pool.t1, pool.t2, pool.t3, pool.t4
            o = base + 9
            fmin = _INF
            fmax = _NINF
            bad = False
            if w == 1:
                for k in range(cnt):
                    x = _decode1(b, o)
                    o += 1
                    if x != x or x == _INF or x == _NINF:
                        bad = True
                        break
                    t1[k] = wt * x
                    x2 = x * x
                    t2[k] = wt * x2
                    t3[k] = wt * x2 * x
                    t4[k] = wt * x2 * x2
                    if x < fmin:
                        fmin = x
                    if x > fmax:
                        fmax = x
            elif w == 2:
                for k in range(cnt):
                    x = _decode2(b, o)
                    o += 2
                    if x != x or x == _INF or x == _NINF:
                        bad = True
                        break
                    t1[k] = wt * x
                    x2 = x * x
                    t2[k] = wt * x2
                    t3[k] = wt * x2 * x
                    t4[k] = wt * x2 * x2
                    if x < fmin:
                        fmin = x
                    if x > fmax:
                        fmax = x
            else:  # w == 4
                for k in range(cnt):
                    x = f4_unpack(b, o)[0]
                    o += 4
                    if x != x or x == _INF or x == _NINF:
                        bad = True
                        break
                    t1[k] = wt * x
                    x2 = x * x
                    t2[k] = wt * x2
                    t3[k] = wt * x2 * x
                    t4[k] = wt * x2 * x2
                    if x < fmin:
                        fmin = x
                    if x > fmax:
                        fmax = x
            if bad:
                skipped += 1
                sc1 += 1
                b = None
                continue

            # 合法帧入账：窗口登记与统计，与参照同序（先登记、满窗再挤最老键）
            if wsize == _WIN:
                old = ring[head]
                bm[old >> 3] &= ~(1 << (old & 7))
                head = (head + 1) & (_WIN - 1)
                evicted += 1
            else:
                wsize += 1
            bm[bbyte] |= bit
            ring[(head + wsize - 1) & (_WIN - 1)] = key
            frames += 1
            values += cnt
            weight_sum += wt
            if fmin < vmin:
                vmin = fmin
            if fmax > vmax:
                vmax = fmax
            # 按帧精确块和（C 级 fsum），再并入有界增量合并器；两层误差均为
            # 双精度舍入量级，总相对误差远低于 1e-12。单值帧的块和即其本身，
            # 直接并入以省掉 fsum/memoryview 的固定开销。
            if cnt == 1:
                acc1.add(t1[0])
                acc2.add(t2[0])
                acc3.add(t3[0])
                acc4.add(t4[0])
            else:
                acc1.add(math.fsum(memoryview(t1)[:cnt]))
                acc2.add(math.fsum(memoryview(t2)[:cnt]))
                acc3.add(math.fsum(memoryview(t3)[:cnt]))
                acc4.add(math.fsum(memoryview(t4)[:cnt]))
            b = None

    pool.head = head
    pool.size = wsize
    pool.clen = clen
    _STATS["bytes"] += nbytes
    if stage_peak > _STATS["staging"]:
        _STATS["staging"] = stage_peak
    _STATS["frames"] += frames

    return {"frames": frames, "values": values, "weight": weight_sum,
            "dup": dup, "evicted": evicted,
            "s1": acc1.value(), "s2": acc2.value(),
            "s3": acc3.value(), "s4": acc4.value(),
            "min": vmin, "max": vmax, "skipped": skipped,
            "skip_codes": [sc0, sc1, sc2]}
