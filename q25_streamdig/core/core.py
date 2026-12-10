"""摘要记录流的流式解析（现象：按网络分片切开后帧数、窗口峰值与取值合计都对不上，
切点落进键名或取值中间时整帧被算错，回指帧还会指向错的键）。

一帧 = 类型字节 + 载荷，帧首尾相接、不留分隔：
  定义帧（1）：键长 1..63、键名（可打印 ASCII，0x21..0x7e）、取值宽度 0/1/2/4、取值；
  回指帧（2）：回指距离 u16 小端、取值宽度 0/1/2/4、取值。
取值宽度 1 是 1 字节有符号整数，2 是 2 字节有符号整数，4 是 4 字节单精度。
回指距离 1 指最近一次定义；窗口只保留最近 4096 次定义，更早的被挤出并计数。
流尾不足一帧的残量静默丢弃，不算畸形帧。
返回 {"frames", "defines", "refs", "key_bytes", "values", "live", "peak",
"evicted", "skipped", "skip_codes", "value_sum", "abs_sum"}：入账帧数、定义帧数、
回指帧数、键名总字节数、带取值帧数、结束时窗口存活数、窗口存活峰值、被挤出键数、
跳过帧数、四类跳过型编号各自计数、取值之和、取值绝对值之和。

错误码：40001 类型字节未知、40002 键长为零或超过 63、40003 取值宽度不在 {0,1,2,4}
三类致命，终止整条流（抛出 ValueError(错误码)）；40004 回指距离为零或超出窗口、
40005 回指目标宽度与当前帧不符、40006 键名含不可打印字节、40007 取值为 NaN 或无穷
四类跳过，丢弃该帧按编号计数后继续下一条。命中跳过型错误时该帧不进入窗口。

实现要点
--------
* ``parse(chunks)`` 是无共享状态的一次性入口：每次调用新建 :class:`StreamDigestParser`，
  依次推进任意可迭代字节片段，返回结果字典；因此同一进程内反复调用、多线程并发调用
  都互不干扰。
* 同一实例（:class:`StreamDigestParser`）可用 :meth:`feed` 按片段推进、:meth:`result`
  取结果；跨片只在 ``_carry`` 中保留当前一帧的前缀（最长 70 字节），切点落在键名或
  取值中间时跨段拼接后再定帧，帧不会重复也不会丢。
* 窗口用 2 bit/项的环形打包字节串保存宽度码（4096 项仅 1024 字节），O(1) 回指、
  O(1) 挤出，峰值内存与输入规模无关。
* 求和用与 ``math.fsum`` 等价的 Shewchuk 精确部分和增量累加，结束时一次正确舍入，
  与只读参照的 ``math.fsum(列表)`` 逐位一致，且不需要保留全部取值。
"""

import math
import struct

MAX_WINDOW = 4096
MAX_KEY_LEN = 63
MAX_FRAME_LEN = 70  # 定义帧最大：1(type)+1(klen)+63(key)+1(width)+4(value)

# 下标即原始宽度字节；w=3 时参照布局表取 0（但 _record 仍按 40003 致命处理）。
_WIDTH_PAYLOAD = (0, 1, 2, 0, 4)
_VALID_WIDTHS = (0, 1, 2, 4)
_VALID_WIDTH_SET = frozenset(_VALID_WIDTHS)

# 宽度 -> 窗口内 2-bit 编码（仅用 0..3）。
_WIDTH_CODE = {0: 0, 1: 1, 2: 2, 4: 3}
_CODE_WIDTH = (0, 1, 2, 4)

_WINDOW_MASK = MAX_WINDOW - 1  # 4096 = 2^12
_PACKED_BYTES = (MAX_WINDOW * 2 + 7) // 8  # 1024

_F32 = struct.Struct("<f")

# 键名合法性删除表：删掉所有不在可打印 ASCII 0x21..0x7e 内的字节（C 层一次扫描）。
_KEY_DELETE = bytes(c for c in range(256) if c < 0x21 or c > 0x7E)

# 跳过型编号在 skip_codes 中的下标：40004->0, 40005->1, 40006->2, 40007->3。
_SKIP_DIST = 0
_SKIP_WIDTH_MISMATCH = 1
_SKIP_KEY = 2
_SKIP_VALUE = 3

_STATS = {"bytes": 0, "staging": 0, "frames": 0}


def reset_stats():
    _STATS["bytes"] = 0
    _STATS["staging"] = 0
    _STATS["frames"] = 0


def stats():
    """返回本模块计数器：已消费字节数、暂存区峰值字节数、已入账帧数。"""
    return dict(_STATS)


class _ExactSum:
    """增量精确求和：维护互不重叠的二进制浮点部分和，结果与 ``math.fsum`` 同值同舍入。

    输入只允许有限浮点（NaN/Inf 在入累加器前已按 40007 丢弃）。
    """

    __slots__ = ("_partials",)

    def __init__(self):
        self._partials = []

    def add(self, x):
        partials = self._partials
        i = 0
        for y in partials:
            if abs(x) < abs(y):
                x, y = y, x
            hi = x + y
            lo = y - (hi - x)  # FastTwoSum 的精确误差
            if lo:
                partials[i] = lo
                i += 1
            x = hi
        del partials[i:]
        if x != 0.0:
            partials.append(x)

    def result(self):
        partials = self._partials
        if not partials:
            return 0.0
        return math.fsum(partials)

    def clear(self):
        self._partials.clear()


class StreamDigestParser:
    """流式摘要解析器：一个实例对应一条逻辑流，可按任意粒度反复 :meth:`feed`。

    用法::

        p = StreamDigestParser()
        for chunk in chunks:
            p.feed(chunk)
        report = p.result()

    致命畸形（40001/40002/40003）抛出 ``ValueError(错误码)`` 并终止该流；
    捕获后可调用 :meth:`reset` 让同一实例处理新的一条流。
    """

    __slots__ = (
        "_carry", "_bytes", "_staging_peak", "_frames", "_defines", "_refs",
        "_key_bytes", "_values", "_skipped", "_skip_codes", "_evicted", "_peak",
        "_wbuf", "_whead", "_wcount", "_sum", "_abs_sum", "_fatal_code",
    )

    def __init__(self):
        self._carry = bytearray()
        self._bytes = 0
        self._staging_peak = 0
        self._frames = 0
        self._defines = 0
        self._refs = 0
        self._key_bytes = 0
        self._values = 0
        self._skipped = 0
        self._skip_codes = [0, 0, 0, 0]
        self._evicted = 0
        self._peak = 0
        # 2-bit 环形窗口：每个存活定义一项宽度码，容量 4096。
        self._wbuf = bytearray(_PACKED_BYTES)
        self._whead = 0   # 最老存活项所在的物理槽位
        self._wcount = 0  # 存活项数
        self._sum = _ExactSum()
        self._abs_sum = _ExactSum()
        self._fatal_code = None

    # -- 公共 API ---------------------------------------------------------

    def reset(self):
        """清空全部状态，使同一实例可以开始解析一条新流。"""
        self._carry.clear()
        self._bytes = 0
        self._staging_peak = 0
        self._frames = 0
        self._defines = 0
        self._refs = 0
        self._key_bytes = 0
        self._values = 0
        self._skipped = 0
        self._skip_codes = [0, 0, 0, 0]
        self._evicted = 0
        self._peak = 0
        self._whead = 0
        self._wcount = 0
        self._sum.clear()
        self._abs_sum.clear()
        self._fatal_code = None
        return self

    def feed(self, chunk):
        """推进一个字节片段（bytes/bytearray/memoryview，可为空）；返回 self。"""
        if self._fatal_code is not None:
            raise ValueError(self._fatal_code)
        if chunk is None:
            raise TypeError("chunk must be bytes-like, not None")
        n = len(chunk)
        self._bytes += n
        if n == 0:
            return self
        if self._carry:
            self._feed_cross(chunk)
        else:
            self._feed_linear(chunk, 0)
        return self

    def parse(self, chunks):
        """依次推进片段可迭代对象，返回最终结果字典（便捷入口）。"""
        for chunk in chunks:
            self.feed(chunk)
        return self.result()

    def result(self):
        """返回当前累计结果（不终结实例，可继续 feed 后再次取结果）。"""
        return {
            "frames": self._frames,
            "defines": self._defines,
            "refs": self._refs,
            "key_bytes": self._key_bytes,
            "values": self._values,
            "live": self._wcount,
            "peak": self._peak,
            "evicted": self._evicted,
            "skipped": self._skipped,
            "skip_codes": list(self._skip_codes),
            "value_sum": self._sum.result(),
            "abs_sum": self._abs_sum.result(),
        }

    # 便于不同调用习惯的别名。
    push = feed
    add = feed
    write = feed
    advance = feed
    finish = result
    get_result = result
    summary = result
    close = result

    @property
    def bytes_consumed(self):
        return self._bytes

    @property
    def staging_peak(self):
        return self._staging_peak

    # -- 致命/跳过 ---------------------------------------------------------

    def _fatal(self, code):
        self._fatal_code = code
        raise ValueError(code)

    def _skip(self, index):
        self._skipped += 1
        self._skip_codes[index] += 1

    # -- 窗口（2-bit 环形） ----------------------------------------------

    def _window_append(self, code):
        if self._wcount == MAX_WINDOW:
            # 窗口已满：挤出最老定义（与参照 pop(0) 后 append 等价）。
            self._whead = (self._whead + 1) & _WINDOW_MASK
            self._evicted += 1
            slot = (self._whead + MAX_WINDOW - 1) & _WINDOW_MASK
        else:
            slot = (self._whead + self._wcount) & _WINDOW_MASK
            self._wcount += 1
        byte_index = slot >> 2
        shift = (slot & 3) << 1  # 每槽 2 bit，槽内序号 0..3 -> 位移 0/2/4/6
        self._wbuf[byte_index] = (
            (self._wbuf[byte_index] & ~(3 << shift)) | (code << shift)
        )
        if self._wcount > self._peak:
            self._peak = self._wcount

    def _window_code_at_distance(self, dist):
        """返回距最新定义 dist（1=最近一次）的宽度码；调用时 dist 已保证合法。"""
        slot = (self._whead + self._wcount - dist) & _WINDOW_MASK
        byte_index = slot >> 2
        shift = (slot & 3) << 1
        return (self._wbuf[byte_index] >> shift) & 3

    # -- 取值解码 ----------------------------------------------------------

    @staticmethod
    def _decode(b, offset, width):
        if width == 1:
            v = b[offset]
            if v > 127:
                v -= 256
            return float(v)
        if width == 2:
            v = b[offset] | (b[offset + 1] << 8)
            if v > 32767:
                v -= 65536
            return float(v)
        return _F32.unpack_from(b, offset)[0]

    @staticmethod
    def _is_bad_value(x):
        return x != x or math.isinf(x)

    # -- 帧处理 ------------------------------------------------------------

    def _handle_define(self, b, off, kl, w, value_off):
        # 键名必须全部为可打印 ASCII 0x21..0x7e（先于取值合法性判定，与参照同序）。
        key_start = off + 2
        key_end = key_start + kl
        # 先物化为 bytes（bytes 切片本身即 bytes 时构造器原样返回），以兼容
        # bytearray/memoryview 片段；键最长 63 字节，不影响内存预算。
        key = bytes(b[key_start:key_end])
        if len(key.translate(None, _KEY_DELETE)) != kl:
            self._skip(_SKIP_KEY)
            return
        x = None
        if w != 0:
            x = self._decode(b, value_off, w)
            if self._is_bad_value(x):
                self._skip(_SKIP_VALUE)
                return
        # 入账：键字节数、窗口、计数与求和。
        self._key_bytes += kl
        self._window_append(_WIDTH_CODE[w])
        self._defines += 1
        self._frames += 1
        if w != 0:
            self._values += 1
            self._sum.add(x)
            # 与参照一致：abs 序列取 “v<0 则 -v，否则原样 v”（保留 -0.0 语义）。
            self._abs_sum.add(-x if x < 0.0 else x)

    def _handle_ref(self, b, off, dist, w, value_off):
        # 先解码并判定取值（40007 优先于距离/宽度类跳过，与参照 _record 同序）。
        x = None
        if w != 0:
            x = self._decode(b, value_off, w)
            if self._is_bad_value(x):
                self._skip(_SKIP_VALUE)
                return
        # 回指距离必须非零且不超出当前窗口。
        if dist == 0 or dist > self._wcount:
            self._skip(_SKIP_DIST)
            return
        # 回指目标宽度必须与本帧宽度一致（每帧各自按自己的宽度解码/比较）。
        if self._window_code_at_distance(dist) != _WIDTH_CODE[w]:
            self._skip(_SKIP_WIDTH_MISMATCH)
            return
        self._refs += 1
        self._frames += 1
        if w != 0:
            self._values += 1
            self._sum.add(x)
            self._abs_sum.add(-x if x < 0.0 else x)

    # -- 线性片段推进（carry 为空时的快路径，直接在输入片段上定帧） ----------

    def _park(self, data, i):
        """把 data[i:] 这段当前帧前缀存入跨片暂存（长度必 <= MAX_FRAME_LEN）。"""
        carry = self._carry
        carry.clear()
        carry.extend(data[i:])
        if len(carry) > self._staging_peak:
            self._staging_peak = len(carry)

    def _feed_linear(self, data, i):
        n = len(data)
        while i < n:
            t = data[i]
            if t == 1:
                if i + 2 > n:  # 连键长字节都不到
                    self._park(data, i)
                    return
                kl = data[i + 1]
                if kl == 0 or kl > MAX_KEY_LEN:
                    self._fatal(40002)
                width_pos = i + 2 + kl
                if width_pos >= n:  # 宽度字节（及其前的键名）尚未到齐
                    self._park(data, i)
                    return
                w = data[width_pos]
                if w not in _VALID_WIDTH_SET:
                    self._fatal(40003)
                need = 3 + kl + _WIDTH_PAYLOAD[w]
                end = i + need
                if end > n:  # 取值部分未到齐
                    self._park(data, i)
                    return
                self._handle_define(data, i, kl, w, i + 3 + kl)
                i = end
            elif t == 2:
                if i + 4 > n:  # 类型+距离 u16+宽度 头部不足
                    self._park(data, i)
                    return
                dist = data[i + 1] | (data[i + 2] << 8)
                w = data[i + 3]
                if w not in _VALID_WIDTH_SET:
                    self._fatal(40003)
                need = 4 + _WIDTH_PAYLOAD[w]
                end = i + need
                if end > n:
                    self._park(data, i)
                    return
                self._handle_ref(data, i, dist, w, i + 4)
                i = end
            else:
                self._fatal(40001)

    # -- 跨片推进：carry 中是上一片留下的当前帧前缀，与新片段拼接定首帧 -------

    def _feed_cross(self, chunk):
        carry = self._carry
        c0 = len(carry)
        cn = len(chunk)
        t = carry[0]  # carry 必从帧边界开始且至少有类型字节

        if t == 1:
            # 键长在帧偏移 1。
            if c0 >= 2:
                kl = carry[1]
            elif cn >= 1:
                kl = chunk[0]
            else:
                return  # 没有任何新字节，继续等待
            if kl == 0 or kl > MAX_KEY_LEN:
                self._fatal(40002)
            width_off = 2 + kl  # 宽度字节的帧内偏移
            if width_off < c0:
                w = carry[width_off]
            else:
                ci = width_off - c0
                if ci >= cn:  # 宽度字节未到：整段新片并入暂存（此时总量必 < 70）
                    carry.extend(chunk)
                    if len(carry) > self._staging_peak:
                        self._staging_peak = len(carry)
                    return
                w = chunk[ci]
            if w not in _VALID_WIDTH_SET:
                self._fatal(40003)
            need = 3 + kl + _WIDTH_PAYLOAD[w]
            if c0 + cn < need:  # 整帧仍不完整：并入新片等待后续
                carry.extend(chunk)
                if len(carry) > self._staging_peak:
                    self._staging_peak = len(carry)
                return
            take = need - c0  # 首帧还需从 chunk 取的字节数
            frame = bytes(carry) + bytes(chunk[:take])
            carry.clear()
            self._handle_define(frame, 0, kl, w, 3 + kl)
            self._feed_linear(chunk, take)
            return

        if t == 2:
            # 头部 4 字节：type(0) dist_lo(1) dist_hi(2) width(3)。
            if c0 >= 4:
                dist = carry[1] | (carry[2] << 8)
                w = carry[3]
            else:
                # 跨两段读取偏移 1..3。
                hdr = bytearray(4)
                hdr[0] = carry[0]
                have_carry = c0
                # carry 提供偏移 [0, c0)；chunk 提供其余。
                for off in range(1, 4):
                    if off < c0:
                        hdr[off] = carry[off]
                    else:
                        ci = off - c0
                        if ci >= cn:
                            carry.extend(chunk)
                            if len(carry) > self._staging_peak:
                                self._staging_peak = len(carry)
                            return
                        hdr[off] = chunk[ci]
                dist = hdr[1] | (hdr[2] << 8)
                w = hdr[3]
            if w not in _VALID_WIDTH_SET:
                self._fatal(40003)
            need = 4 + _WIDTH_PAYLOAD[w]
            if c0 + cn < need:
                carry.extend(chunk)
                if len(carry) > self._staging_peak:
                    self._staging_peak = len(carry)
                return
            take = need - c0
            frame = bytes(carry) + bytes(chunk[:take])
            carry.clear()
            self._handle_ref(frame, 0, dist, w, 4)
            self._feed_linear(chunk, take)
            return

        self._fatal(40001)


# 语义化别名，方便按不同命名习惯导入。
Parser = StreamDigestParser
StreamParser = StreamDigestParser
DigestParser = StreamDigestParser


def parse(chunks):
    """解析任意切分的摘要记录流，返回逐项统计字典。

    ``chunks`` 为字节片段的可迭代对象（每片可为空）；也直接接受单个
    bytes/bytearray/memoryview。每次调用使用全新解析器，调用之间、多线程之间
    互不共享状态。模块计数器 ``stats()`` 记录本次调用的已消费字节数、暂存峰值
    与入账帧数。
    """
    if isinstance(chunks, (bytes, bytearray, memoryview)):
        chunks = (bytes(chunks),)
    parser = StreamDigestParser()
    for chunk in chunks:
        parser.feed(chunk)
    report = parser.result()
    _STATS["bytes"] = parser.bytes_consumed
    _STATS["staging"] = parser.staging_peak
    _STATS["frames"] = report["frames"]
    return report
