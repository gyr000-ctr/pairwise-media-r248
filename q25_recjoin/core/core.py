"""双流按键连接的流式配对（现象：两侧记录被切块乱序重放后，配对错签、差值合计
与未匹配计数一起偏，待匹配窗口该消耗的没消耗、该挤出的没挤出）。

一帧 = 头部 4 字节 + 定长取值，帧首尾相接、不留分隔：
  侧别 u8（1 = 事件侧、2 = 参照侧）、取值宽度 u8（1/2/4）、键值 u16 小端（0..65534）、
  随后一个取值。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
同一键在同一时刻最多只有一条待匹配帧：异侧到达即配对并消耗该待匹配帧，差值是事件侧
取值减参照侧取值；同侧再次到达时取值相同按重复计数丢弃、取值不同按冲突计数丢弃。
待匹配帧超过 4096 条时最旧的一条被挤出窗口并计数。
流尾不足一帧的残量静默丢弃，不算畸形帧。
返回 {"frames", "pairs", "unmatched_a", "unmatched_b", "evicted", "peak",
"diff_sum", "abs_diff_sum", "skipped", "skip_codes"}：入账帧数、配对数、结束时仍待
匹配的事件侧与参照侧帧数、被挤出窗口的帧数、待匹配积压峰值、差值之和、差值绝对值
之和、跳过帧数、三类跳过型编号各自计数。
错误码：40001 侧别不在 {1,2}、40002 取值宽度不在 {1,2,4}、40003 键值 65535 是保留值，
三类致命，终止整条流；40004 取值为 NaN 或无穷、40005 同键同侧同取值的重复重放、
40006 同键同侧不同取值的冲突三类跳过，整帧丢弃按编号计数后继续。

实现要点
--------
* 每线程复用一块导入期一次建好的「竞技场」：键值直址表 + 4096 槽窗口环。调用期不再
  申请大块内存，单次调用新增峰值与暂存都恒定在几百字节（结果字典 + ≤7 字节残片），
  不随输入规模增长。
* 片段就地解析，跨片只保留不足一帧的残量（≤7 字节），不复制整片、不建全量暂存。
* 窗口是 4096 槽 FIFO 双向链表，最旧帧 O(1) 挤出；键值直址表保证同键在窗口中最多
  一条，命中也是 O(1)。
* 差值用二进制定点精确累加：任一 1/2/4 字节取值都是 2^-149 的整数倍，差值乘 2^149
  后是精确整数，累加零误差，收尾一次正确舍入，因此 3e38 尺度混排、近零抵消与次正规
  取值都与精确有理数参照逐位一致。
"""
import struct
import threading
from array import array

_WIN = 4096
_RESERVED = 0xFFFF
_U32F = struct.Struct("<f").unpack_from
_INF = float("inf")
_NINF = float("-inf")
# 任一 1/2/4 字节取值都是 2^-149 的整数倍；差值乘该因子后是精确整数。
_SCALE_INT = 1 << 149
_SCALE_F = float(_SCALE_INT)          # 2^149，2 的整数幂，乘法精确

_STATS_LOCAL = threading.local()


def _stats_dict():
    d = getattr(_STATS_LOCAL, "d", None)
    if d is None:
        d = {"bytes": 0, "staging": 0, "frames": 0}
        _STATS_LOCAL.d = d
    return d


def reset_stats():
    d = _stats_dict()
    d["bytes"] = 0
    d["staging"] = 0
    d["frames"] = 0


def stats():
    """返回本模块计数器：已消费字节数、暂存区峰值字节数、已入账帧数。"""
    return dict(_stats_dict())


class _Arena:
    """线程私有的解析状态：直址键表 + 4096 槽 FIFO 窗口 + 空闲槽栈。

    全部在导入期一次性分配；调用期只把值复位，不再做大块分配。
    """

    __slots__ = ("gen", "kslot", "sval", "sside", "skey", "sprev", "snext",
                 "free", "epoch", "ftop", "head", "tail", "pending", "peak",
                 "frames", "pairs", "evicted", "skipped", "dsum", "adsum",
                 "sc0", "sc1", "sc2")

    def __init__(self):
        self.gen = [0] * 65536        # 键 -> 当前 epoch（0 = 未在窗口中）
        self.kslot = [0] * 65536      # 键 -> 槽号
        self.sval = array("d", bytes(8 * _WIN))   # 槽 -> 取值（C double，不建 Python 对象）
        self.sside = bytearray(_WIN)  # 槽 -> 侧别
        self.skey = array("I", bytes(4 * _WIN))   # 槽 -> 键
        self.sprev = [-1] * _WIN      # 槽 -> 前一槽
        self.snext = [-1] * _WIN      # 槽 -> 后一槽
        self.free = list(range(_WIN))
        self.epoch = 0


_ARENA_COUNT = 4
_POOL = [_Arena() for _ in range(_ARENA_COUNT)]
_POOL_LOCK = threading.Lock()
_TL = threading.local()


def _acquire():
    a = getattr(_TL, "arena", None)
    if a is not None:
        return a
    with _POOL_LOCK:
        if _POOL:
            a = _POOL.pop()
    if a is None:
        a = _Arena()
    _TL.arena = a
    return a


def _flen_of(part):
    """取以 part 开头的帧长；头部未齐时按 4（先凑齐头部）。非法宽度按 4。"""
    if len(part) < 4:
        return 4
    w = part[1]
    if w == 2:
        return 6
    if w == 4:
        return 8
    if w == 1:
        return 5
    return 4


def _scan(arena, b, i, n, gen, epoch):
    """就地解析 [i, n)。帧不完整时停在帧首，由调用方跨片接续。

    更新 arena 上的计数器，返回下一帧起始下标。
    """
    kslot = arena.kslot
    sval = arena.sval
    sside = arena.sside
    skey = arena.skey
    sprev = arena.sprev
    snext = arena.snext
    free = arena.free
    ftop = arena.ftop
    head = arena.head
    tail = arena.tail
    pending = arena.pending
    peak = arena.peak
    frames = arena.frames
    pairs = arena.pairs
    evicted = arena.evicted
    skipped = arena.skipped
    dsum = arena.dsum
    adsum = arena.adsum
    sc0 = arena.sc0
    sc1 = arena.sc1
    sc2 = arena.sc2
    scale = _SCALE_F

    while i <= n - 4:
        s = b[i]
        w = b[i + 1]
        key = b[i + 2] | (b[i + 3] << 8)
        if w == 2:
            flen = 6
        elif w == 4:
            flen = 8
        elif w == 1:
            flen = 5
        else:
            flen = 4
        if i + flen > n:
            break
        if s != 1 and s != 2:
            raise ValueError(40001)
        if w == 2:
            v = b[i + 4] | (b[i + 5] << 8)
            if v > 32767:
                v -= 65536
            x = float(v)
        elif w == 4:
            x = _U32F(b, i + 4)[0]
        elif w == 1:
            v = b[i + 4]
            if v > 127:
                v -= 256
            x = float(v)
        else:
            raise ValueError(40002)
        if key == _RESERVED:
            raise ValueError(40003)
        if x != x or x == _INF or x == _NINF:
            skipped += 1
            sc0 += 1
            i += flen
            continue

        if gen[key] == epoch:
            slot = kslot[key]
            if sside[slot] != s:
                # 异侧到达即配对：差值是事件侧取值减参照侧取值。
                # 两侧取值都是 2^-149 的整数倍，各自乘 2^149 是精确整数，整数相减
                # 后再累加零误差；这样连 3e38 与次正规混排的极差也不会因 float64
                # 相减的舍入而偏。
                if s == 1:
                    dd = int(x * scale) - int(sval[slot] * scale)
                else:
                    dd = int(sval[slot] * scale) - int(x * scale)
                dsum += dd
                adsum += dd if dd >= 0 else -dd
                pairs += 1
                frames += 1
                # 从窗口环摘除并归还槽位
                p = sprev[slot]
                q = snext[slot]
                if p >= 0:
                    snext[p] = q
                else:
                    head = q
                if q >= 0:
                    sprev[q] = p
                else:
                    tail = p
                gen[key] = 0
                sprev[slot] = -1
                snext[slot] = -1
                free[ftop] = slot
                ftop += 1
                pending -= 1
            elif sval[slot] == x:
                # 同键同侧同取值：重复重放，跳过型 40005
                skipped += 1
                sc1 += 1
            else:
                # 同键同侧不同取值：冲突，跳过型 40006
                skipped += 1
                sc2 += 1
            i += flen
            continue

        if pending >= _WIN:
            # 最旧帧挤出窗口并计数（同键同侧同值可能来自重复回放，按窗口顺序挤出）
            slot = head
            head = snext[slot]
            sprev[head] = -1
            gen[skey[slot]] = 0
            sprev[slot] = -1
            snext[slot] = -1
            free[ftop] = slot
            ftop += 1
            pending -= 1
            evicted += 1

        ftop -= 1
        slot = free[ftop]
        skey[slot] = key
        sside[slot] = s
        sval[slot] = x
        kslot[key] = slot
        gen[key] = epoch
        sprev[slot] = tail
        snext[slot] = -1
        if tail >= 0:
            snext[tail] = slot
        else:
            head = slot
        tail = slot
        pending += 1
        frames += 1
        if pending > peak:
            peak = pending
        i += flen

    arena.ftop = ftop
    arena.head = head
    arena.tail = tail
    arena.pending = pending
    arena.peak = peak
    arena.frames = frames
    arena.pairs = pairs
    arena.evicted = evicted
    arena.skipped = skipped
    arena.dsum = dsum
    arena.adsum = adsum
    arena.sc0 = sc0
    arena.sc1 = sc1
    arena.sc2 = sc2
    return i


def join(chunks):
    """chunks: 可迭代的字节片段（任意切分，每片可为空）。"""
    arena = _acquire()
    epoch = arena.epoch + 1
    if epoch > 0x7FFFFFFF:
        # 极端久用后回绕：清空键表重新出发（每次加入新 epoch 使旧条目自然失效）
        arena.gen = [0] * 65536
        epoch = 1
    arena.epoch = epoch
    arena.ftop = _WIN
    arena.head = arena.tail = -1
    arena.pending = 0
    arena.peak = 0
    arena.frames = 0
    arena.pairs = 0
    arena.evicted = 0
    arena.skipped = 0
    arena.dsum = 0
    arena.adsum = 0
    arena.sc0 = arena.sc1 = arena.sc2 = 0
    gen = arena.gen

    stats_d = _stats_dict()
    bytes_in = stats_d["bytes"]
    staging_peak = stats_d["staging"]

    pend = b""
    try:
        for chunk in chunks:
            n = len(chunk)
            if n == 0:
                continue
            bytes_in += n
            off = 0
            if pend:
                # 先凑齐被切开的帧，再就地解析（跨片只留当前一帧）
                buf = pend
                need = _flen_of(buf)
                while len(buf) < need and off < n:
                    take = need - len(buf)
                    if take > n - off:
                        take = n - off
                    part = chunk[off:off + take]
                    if not isinstance(part, bytes):
                        part = bytes(part)
                    buf = buf + part
                    off += take
                    need = _flen_of(buf)
                if len(buf) > staging_peak:
                    staging_peak = len(buf)
                if len(buf) < need:
                    pend = buf
                    continue
                # 帧已齐：只解析这一帧，随后从 off 继续吃当前片
                _scan(arena, buf, 0, need, gen, epoch)
                pend = b""
            if off < n:
                i = _scan(arena, chunk, off, n, gen, epoch)
                if i < n:
                    pend = chunk[i:]
                    if not isinstance(pend, bytes):
                        pend = bytes(pend)
                    if len(pend) > staging_peak:
                        staging_peak = len(pend)
    except BaseException:
        # 致命型终止整条流；入口状态复位（键表与窗口全清、空闲槽栈补齐），之后仍可继续
        arena.gen = [0] * 65536
        arena.kslot = [0] * 65536
        arena.epoch = 0
        free = arena.free
        for k in range(_WIN):
            free[k] = k
        arena.ftop = _WIN
        arena.head = arena.tail = -1
        arena.pending = 0
        stats_d["bytes"] = bytes_in
        stats_d["staging"] = staging_peak
        stats_d["frames"] += arena.frames
        raise

    # 收尾：遍历窗口统计两侧残帧，同时把槽位归还空闲栈
    pend_a = 0
    pend_b = 0
    sprev = arena.sprev
    snext = arena.snext
    sside = arena.sside
    free = arena.free
    ftop = arena.ftop
    slot = arena.head
    while slot >= 0:
        if sside[slot] == 1:
            pend_a += 1
        else:
            pend_b += 1
        free[ftop] = slot
        ftop += 1
        slot = snext[slot]
    arena.ftop = ftop

    dsum = arena.dsum
    adsum = arena.adsum
    stats_d["bytes"] = bytes_in
    stats_d["staging"] = staging_peak
    stats_d["frames"] += arena.frames

    # 定点整数一次除回（int/int 在 CPython 中正确舍入，与精确有理数参照逐位一致）
    den = _SCALE_INT
    return {"frames": arena.frames, "pairs": arena.pairs,
            "unmatched_a": pend_a, "unmatched_b": pend_b,
            "evicted": arena.evicted, "peak": arena.peak,
            "diff_sum": dsum / den if dsum else 0.0,
            "abs_diff_sum": adsum / den if adsum else 0.0,
            "skipped": arena.skipped,
            "skip_codes": [arena.sc0, arena.sc1, arena.sc2]}
