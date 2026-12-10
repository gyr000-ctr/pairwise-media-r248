# 约束核对表：q25_recjoin

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

实现入口 `core/core.py`：`join(chunks)`（`core/core.py:283`）＋就地扫描 `_scan`（`core/core.py:124`）。
每线程复用的「竞技场」`_Arena`（`core/core.py:68`）在导入期一次建好，调用期不再申请大块内存。

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 交错配对、成对到达、单侧偏斜、同键冲突、尾部残帧五类形态在整块/逐字节/结构边界/随机 1000 组切分下逐项一致 | `join` 分片接续 `core/core.py:309-346`；`_scan` 窗口/配对 `core/core.py:190-267`；窗口环摘除与挤出 `core/core.py:209-246` | `check.py` 第一节 `check.py:231-241`；`tests/verify.py::c1`（5 形态 × whole/byte/edge/random2/7/1000） | `cd q25_recjoin && python tests/verify.py` → `PASS C1 five pairing forms x 6 splits, 30 cases, exact+witness agree`；`cd q25_recjoin && python check.py` → `OK recjoin` |
| C2 | 短流枚举全部两个切点（侧别、宽度、键值与取值中间）结果一致 | `join` 残片拼接 `core/core.py:317-337`（跨片只留当前一帧，`need = _flen_of(buf)`） | `check.py` 第三节 `check.py:254-260`；`tests/verify.py::c2`（22 字节流全部 (i,j) 276 个切点） | `python tests/verify.py` → `PASS C2 all two-cut enumerations (276 cuts) agree` |
| C3 | 3e38 尺度混排、近零抵消与次正规取值的差值同高精度参照相对误差 ≤1e-12 | 定点差 `_scan` `core/core.py:198-201`（`int(x*2^149) - int(v*2^149)` 精确整数累加）；收尾一次整数除法 `core/core.py:389-394` | `check.py` 第四节 `check.py:262-266`；`tests/verify.py::c3`（scale/cancel/subnormal 三切分 + 3e38↔次正规混排逐位比对 `check.exact`） | `python tests/verify.py` → `PASS C3 scale/cancel/subnormal + 3e38-subnormal mix bitwise equal to exact` |
| C4 | 待匹配积压超过 4096 时最旧帧被挤出并计数；尾部残帧静默丢弃，已消费字节数与帧数自报一致 | 窗口满挤出 `core/core.py:233-246`；残片静默丢弃 `core/core.py:317-346`；`stats()` 计数 `core/core.py:303-307, 384-386` | `check.py` 第二节 `check.py:243-252`；`tests/verify.py::c4`（evict 逐字节切 + tail 残帧自报） | `python tests/verify.py` → `PASS C4 eviction peak=4096 evicted=50 via byte split; tail silent, self-report ok`；`python bench.py` → `case=evict ... evicted=50 peak=4096` |
| C5 | 4 KB / 1 MB / 4 MB 三档新增内存峰值与暂存峰值 ≤4 KB，槽位与窗口环复用 | 预建竞技场 `_Arena.__init__` `core/core.py:79-88`；槽位/窗口环复用（空闲栈 `free`、环 `sprev/snext`）`core/core.py:209-252`；价值表用 C 数组 `core/core.py:82-85` | `check.py` 第六节 `check.py:315-330`；`tests/verify.py::c5`（4KB/1MB/4MB 三档 tracemalloc + stats） | `python tests/verify.py` → `PASS C5 4KB peak=580 staging=0; 1MB peak=821 staging=4; 4MB peak=821 staging=4` |
| C6 | 吞吐 ≥ 只读参照的 20 倍，规模放大 10 倍每帧耗时上升 ≤10%；8 线程并发一致 | 热循环 `_scan` `core/core.py:124-281`（直址键表 O(1)、全局部变量）；线程私有竞技场 `_acquire` `core/core.py:97-107` | `check.py` 第七/八节 `check.py:332-384`；`tests/verify.py::c6`（与 witness 交错计时、16384↔163840 每字节耗时、8 线程 barrier） | `python tests/verify.py` → `PASS C6 ratio=37.8x per-frame-rise=-8.0% 8-thread consistent`（多次运行区间 37–48×、-8%～-12%） |
| C7 | 畸形逐类唯一编号，跳过型继续 / 致命型终止，之后入口仍可继续 | 致命 40001/40002/40003 `core/core.py:166-183`；跳过 40004 `core/core.py:184-188`、40005/40006 `core/core.py:191-208`；致命复位 `core/core.py:347-360` | `check.py` 第五节 `check.py:268-313`；`tests/verify.py::c7`（五致命×整块/逐字节、三类跳过×整块/逐字节、致命后同线程续算 evict） | `python tests/verify.py` → `PASS C7 six malformed classes unique codes; fatal resets and entry continues` |

## 约定

- 只允许使用 Python 标准库；不允许引入第三方依赖。
- 验收命令：`cd q25_recjoin && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。

## 运行输出摘录

```
$ cd q25_recjoin && python check.py
case=mix bytes=304 frames=48 pairs=16 evicted=0 peak=16 skipped=0 ms=0.050
...
bulk bytes=12000 frames=2000 bytes_per_s=18478197
done
OK recjoin

$ cd q25_recjoin && python tests/verify.py
PASS C1 five pairing forms x 6 splits, 30 cases, exact+witness agree
PASS C2 all two-cut enumerations (276 cuts) agree
PASS C3 scale/cancel/subnormal + 3e38-subnormal mix bitwise equal to exact
PASS C4 eviction peak=4096 evicted=50 via byte split; tail silent, self-report ok
PASS C5 4KB peak=580 staging=0; 1MB peak=821 staging=4; 4MB peak=821 staging=4
PASS C6 ratio=37.8x per-frame-rise=-8.0% 8-thread consistent
PASS C7 six malformed classes unique codes; fatal resets and entry continues
OK verify
```
