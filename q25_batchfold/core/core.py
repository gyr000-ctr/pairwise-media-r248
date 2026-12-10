"""分片梯度折叠组件（流式、跨片段有状态、同序号只入账一次）。

帧布局（帧首尾相接、无分隔）：
  分片号 u8（0..15）、重放序号 u16 小端（0..1023）、取值宽度 u8（1/2/4）、
  取值个数 u16 小端（1..512）、对齐基准 f64 小端（偏移 6..14），随后 cnt 个定宽值。
宽度 1 = 有符号字节，2 = 有符号 int16（小端），4 = 小端 float32。
对齐值 y = 取值 + 基准（IEEE 双精度逐值相加）；三个合计用增量 Shewchuk 高精度
求和，收尾再经 math.fsum 正确舍入，与只读参照的 math.fsum 及 Fraction 参照一致。

内存策略（4 MB 输入下单次调用新增峰值 / 暂存 <= 4 KB）：
  * 去重表是 16*1024 位的位图（2048 字节），不使用 (shard,seq) 元组集合；
  * 整片输入直接在原 bytes 上按偏移解析，不 join、不切片复制取值体、不建值列表；
  * 跨片段仅保留不足一帧的尾部残量（至多 14+512*4-1 = 2061 字节）。

错误码（ValueError.args[0]）：
  40001 分片号 > 15 或取值个数 < 1 / > 512（致命，终止整条流）
  40002 重放序号 >= 1024（致命）
  40003 取值宽度不在 {1,2,4}（致命）
  40004 取值含 NaN / 无穷（跳过该帧，sc[0]）
  40005 对齐基准为 NaN / 无穷（跳过该帧，sc[1]）
  40006 同一 (分片号, 重放序号) 重复重放（跳过该帧，sc[2]，计入 dedup）
流尾不足一帧的残量静默丢弃。
"""

import math
import struct

__all__ = ("fold", "reset_stats", "stats")

_STATS = {"bytes": 0, "staging": 0, "frames": 0}

_INF = float("inf")
_NINF = -_INF

_HDR = 14
_MAX_CNT = 512
_SEQS = 1024
_SHARDS = 16
# (分片号, 重放序号) 键空间 16*1024 = 16384 位 -> 2048 字节位图
_SEEN_BYTES = (_SHARDS * _SEQS + 7) >> 3

_D64 = struct.Struct("<d")
_F32 = struct.Struct("<f")


def reset_stats():
    """清空模块级计数器（已消费字节 / 暂存峰值 / 入账帧数）。"""
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["frames"] = 0


def stats():
    """返回本模块计数器的快照。"""
    return dict(_STATS)


def _acc_add(partials, x):
    """增量 Shewchuk（TwoSum）精确求和：把 x 并入非重叠浮点残差表。

    保持「表内元素之和（实数意义）== 迄今所有输入之和」的不变量；
    收尾对 partials 调 math.fsum 即得到正确舍入的总和。
    """
    i = 0
    for y in partials:
        if abs(x) < abs(y):
            x, y = y, x
        hi = x + y
        lo = y - (hi - x)
        if lo != 0.0:
            partials[i] = lo
            i += 1
        x = hi
    if i < len(partials):
        del partials[i:]
    partials.append(x)


def fold(chunks):
    """折叠任意可迭代的字节片段，返回十一项统计字典。

    同一 fold 调用内跨片段维持去重位图与解析残量，因此把同一段流切成任意
    粒度（甚至逐字节）重放，结果与整段一次处理完全一致；每个片段只消费一次。
    """
    seen = bytearray(_SEEN_BYTES)

    # 三个高精度求和的残差表（通常各只有 1~3 个浮点）
    ps_sum = []   # 对齐后取值 y
    ps_abs = []   # |y|（与参照一致：y<0 取负，-0.0 保留）
    ps_bias = []  # 入账帧基准

    frames = 0
    count = 0
    dedup = 0
    skipped = 0
    sc = [0, 0, 0]  # 40004 取值坏 / 40005 基准坏 / 40006 重复

    mask = 0
    vmin = _INF
    vmax = _NINF

    pend = b""
    staging_peak = 0
    byte_total = 0

    for chunk in chunks:
        byte_total += len(chunk)
        # bytes 入参零拷贝；bytearray/memoryview 等才复制为 bytes
        buf = chunk if isinstance(chunk, bytes) else bytes(chunk)
        if pend:
            buf = pend + buf
            pend = b""

        n = len(buf)
        i = 0
        while True:
            remain = n - i
            if remain < _HDR:
                # 头部都不完整：留作下一片的残量（< 14 字节）
                pend = buf[i:]
                break

            sh = buf[i]
            seq = buf[i + 1] | (buf[i + 2] << 8)
            w = buf[i + 3]
            cnt = buf[i + 4] | (buf[i + 5] << 8)

            # —— 致命型：顺序与只读参照 / 精确参照一致 ——
            if sh > _SHARDS - 1 or cnt < 1 or cnt > _MAX_CNT:
                raise ValueError(40001)
            if seq >= _SEQS:
                raise ValueError(40002)
            if w != 1 and w != 2 and w != 4:
                raise ValueError(40003)

            need = _HDR + cnt * w  # 宽度即每值字节数（1/2/4）
            if remain < need:
                # 帧体不完整：保留当前帧全部已有字节，等下一片拼接
                pend = buf[i:]
                break

            bias = _D64.unpack_from(buf, i + 6)[0]

            # —— 同 (分片号, 序号) 去重：重复帧整帧丢弃并计 40006 ——
            key = (sh << 10) | seq
            kb = key >> 3
            km = 1 << (key & 7)
            if seen[kb] & km:
                dedup += 1
                skipped += 1
                sc[2] += 1
                i += need
                continue

            # —— 跳过型 40005：基准 NaN / 无穷（先于取值解码，先于入账）——
            if bias != bias or bias == _INF or bias == _NINF:
                skipped += 1
                sc[1] += 1
                i += need
                continue

            o = i + _HDR

            if w == 4:
                # 先整帧校验 float32 取值是否含 NaN/无穷（40004）；
                # 坏帧不置去重位、不入账，后续同序号有效帧仍可入账。
                bad = False
                p = o
                end = o + cnt * 4
                while p < end:
                    x = _F32.unpack_from(buf, p)[0]
                    if x != x or x == _INF or x == _NINF:
                        bad = True
                        break
                    p += 4
                if bad:
                    skipped += 1
                    sc[0] += 1
                    i += need
                    continue

                # 校验通过：单遍解码 + 对齐 + 高精度累加 + 最值
                p = o
                for _k in range(cnt):
                    x = _F32.unpack_from(buf, p)[0]
                    p += 4
                    y = x + bias
                    _acc_add(ps_sum, y)
                    ay = -y if y < 0.0 else y
                    _acc_add(ps_abs, ay)
                    if y < vmin:
                        vmin = y
                    if y > vmax:
                        vmax = y
            elif w == 2:
                p = o
                for _k in range(cnt):
                    v = buf[p] | (buf[p + 1] << 8)
                    p += 2
                    if v >= 32768:
                        v -= 65536
                    y = v + bias
                    _acc_add(ps_sum, y)
                    ay = -y if y < 0.0 else y
                    _acc_add(ps_abs, ay)
                    if y < vmin:
                        vmin = y
                    if y > vmax:
                        vmax = y
            else:  # w == 1
                p = o
                for _k in range(cnt):
                    v = buf[p]
                    p += 1
                    if v > 127:
                        v -= 256
                    y = v + bias
                    _acc_add(ps_sum, y)
                    ay = -y if y < 0.0 else y
                    _acc_add(ps_abs, ay)
                    if y < vmin:
                        vmin = y
                    if y > vmax:
                        vmax = y

            # —— 正式入账：置去重位、分片掩码、计数与基准合计 ——
            seen[kb] |= km
            mask |= 1 << sh
            frames += 1
            count += cnt
            _acc_add(ps_bias, bias)
            i += need

        if len(pend) > staging_peak:
            staging_peak = len(pend)

    shards = bin(mask).count("1")

    bias_sum = math.fsum(ps_bias) if ps_bias else 0.0
    sumv = math.fsum(ps_sum) if ps_sum else 0.0
    abs_sum = math.fsum(ps_abs) if ps_abs else 0.0

    _STATS["bytes"] += byte_total
    _STATS["frames"] += frames
    if staging_peak > _STATS["staging"]:
        _STATS["staging"] = staging_peak

    return {
        "frames": frames,
        "count": count,
        "shards": shards,
        "dedup": dedup,
        "bias_sum": bias_sum,
        "sum": sumv,
        "abs_sum": abs_sum,
        "min": vmin,
        "max": vmax,
        "skipped": skipped,
        "skip_codes": sc,
    }
