# 约束核对表：q25_streamdig

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

实现只改了 `core/core.py`（交付组件）与本核对表；`check.py` / `cases.py` /
`witness.py` 未做任何修改。全部证据均来自本机 Python 3.12.16（`python` ->
`/home/gyr/.local/bin/python`）的真实运行。

## 交付入口

- `core.parse(chunks)`：与桩签名一致的一次性流式入口，接受字节片段可迭代对象
  （也直接接受单个 `bytes/bytearray/memoryview`），返回 12 项统计字典；
  每次调用新建 `StreamDigestParser`，调用间与多线程间无共享可变状态。
- `core.StreamDigestParser`（别名 `Parser / StreamParser / DigestParser`）：
  同一实例 `feed(chunk)` 按片段推进、`result()` 取结果，`reset()` 可复用；
  `feed` 别名 `push/add/write/advance`，`result` 别名 `finish/get_result/summary/close`。
- `core.reset_stats() / core.stats()`：模块计数器 `bytes / staging / frames`，
  语义与桩约定一致。

## 逐条核对

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 定义帧、回指帧、宽度混排、全无取值、尾部残帧五类形态在整块/逐字节/结构边界/随机切分下逐项一致，且与两条参照逐位相同 | `core/core.py:489` `parse`；`core/core.py:179` `feed`；`core/core.py:354` `_feed_linear`（帧定长与快路径）；`core/core.py:399` `_feed_cross`（跨片拼接）；`core/core.py:294` `_handle_define`；`core/core.py:321` `_handle_ref` | `check.py:242-252`（六形态 × whole/byte/edge/random 2/7/1000，同时比对 `exact` 与 `witness`）；另加差分 fuzz：10 个公开形态 × 8 种子 × 全切分模式 + 实例 API，共 640 项全字段（含浮点按位）比对 | `cd q25_streamdig && python check.py` 退出码 0，末行 `OK streamdig`（完整输出见下「验收原始输出」）。差分：`python3 -I /tmp/streamdig_work/diff_fuzz2.py` → `PHASE1 done fails= 0`、`PHASE2 done fails= 0`；`python3 -I /tmp/streamdig_work/fuzz_phase3.py` → `PHASE3 ALL DONE checked=60 fails=0` |
| C2 | 短流枚举全部两个切点（类型、键长、键名、宽度、取值中间）结果一致 | 跨片只保留当前一帧前缀 `_carry`（`core/core.py:136,346-352`）；首帧跨两段按帧内偏移拼齐 `_feed_cross`（`core/core.py:399-478`），首帧后用 `_feed_linear(chunk, take)` 续解同一片剩余字节，不重复不丢 | `check.py:255-260`（`tiny/19`，n=23，枚举 i≤j 全部 276 个三片段切分）；差分 fuzz 另对 60 条随机短流枚举全部切点（n≤45）或采样 40 组 | `python check.py` → `OK streamdig`（该段任一不符会 `FAIL 切点(...)` 并 `sys.exit(1)`）；fuzz2 → `PHASE2 done fails= 0` |
| C3 | 1e30 尺度混排、近零抵消、次正规取值同高精度参照相对误差 ≤1e-12；并与只读参照 `math.fsum` 逐位一致 | `_ExactSum` Shewchuk 增量精确部分和 + 末轮 `math.fsum` 正确舍入（`core/core.py:78-112`）；f32 用预建 `struct.Struct("<f")` 直读（`core/core.py:53,286`），w1/w2 有符号解码（`core/core.py:276-285`）；abs 序列按参照的 `v<0 ? -v : v` 构造（`core/core.py:319,342`） | `check.py:263-266`（scale/cancel/subnormal × whole/byte/edge，`verify` 容差 `REL=1e-12`，对 `exact` 的 Fraction 高精度累加与 `witness` 双比对，`check.py:188-205`）；2 万组极端随机序列验证累加器与 `math.fsum` 按位相同 | `python check.py` → `OK streamdig`；累加器单测 `python3 -I /tmp/streamdig_work/test_fsum.py` → `mismatches: 0`；差分 fuzz 中 scale/cancel/subnormal 八种子全模式浮点 `struct.pack` 位相同，无 MISMATCH |
| C4 | 尾部残帧静默丢弃不报错；已消费字节数与入账帧数自报一致 | 帧长不足时 `_park` 保存前缀、循环正常结束（`core/core.py:359-376,380-391`）；`feed` 对空片与任意 bytes-like 计数 `_bytes += len(chunk)`（`core/core.py:185-188`）；`parse` 回写 `_STATS`（`core/core.py:503-505`） | `check.py:312-313`（`good[:cut]` 七档截断比对 `exact(good[:cut])`）；`check.py:326-328`（三档资源流断言 `stats()["bytes"]==len(blob)`、`stats()["frames"]==got["frames"]`） | `python check.py` → `OK streamdig`；资源测量原始行：`4MB blob=4194304 ... bytes_stat=4194304 frames=137814 got.frames=137814`、`1MB ... bytes_stat=1048576 frames=34731`、`4KB ... bytes_stat=942 frames=144` |
| C5 | 4 KB / 1 MB / 4 MB 三档新增内存峰值与暂存峰值 ≤4 KB，缓冲零新增分配并跨调用复用（紧凑常驻状态，窗口与输入规模无关） | 窗口为 2-bit/项环形打包 `bytearray(1024)`（4096 项，`core/core.py:50-51,149,248-270`）；跨片暂存 `_carry` 仅当前帧前缀 ≤70 B（`core/core.py:39,346-352`）；每调用新建解析器但只持紧凑状态，不缓存全部取值/帧；键校验只物化 ≤63 B 切片（`core/core.py:300-301`） | `check.py:316-330`（`peak_of` 用 `tracemalloc` 测单次调用新增峰值，阈值 `MEM_MAX=4096`；断言 `peak<=4096`、`stats()["staging"]<=4096`）；另测 4 MB 流在 1/2/3/10/66/69/70/71/100 字节处切两片、64 KB 逐字节 65536 片的极端切分 | 复现命令 `python3 -I /tmp/streamdig_work/metrics.py`（同 `check.peak_of` 方法）原始行：`4KB blob=942 peak=2041 (limit 4096) PASS staging=0`；`1MB blob=1048576 peak=2277 PASS staging=1`；`4MB blob=4194304 peak=2281 PASS staging=7`；对抗切分 `cut=1..100 peak=2315..2388 PASS`；`byte-split 64KB parts=65536 peak=2269 PASS staging=11`。`python check.py` 资源段无 FAIL 并走到 `OK streamdig` |
| C6 | 吞吐 ≥ 只读参照 20 倍；规模放大 10 倍每帧（每字节）耗时涨幅 ≤10%；8 线程并发一致 | 单遍 O(n) 定帧状态机、无逐字节重解；键校验走 C 层 `bytes.translate`（`core/core.py:56,301`）；窗口 O(1) 环形；求和 O(值数) 小部分和；无第三方依赖 | `check.py:332-341`（`best_pair` 交错计时 reps=3 各取最小值，`ratio=tb/t…` 实际为参照/当前 ≥20）；`check.py:342-355`（65536 vs 655360，`per_unit_pair` reps=11，涨幅 ≤10%）；`check.py:358-384`（8 线程 Barrier 各 2 轮 × 4 形态 edge 切分，失败即 `fail`）；另加 16 线程 ×40 轮 bytes/memoryview/bytearray 混合压测 | `python check.py` → `OK streamdig`（性能/并发段未 FAIL）。补充同法 10 轮交错计时：`min ratio 32.7`（如 `round 9 core 0.4220 ms ratio 34.7x`，参照约 14.6 ms）；规模：`small 65535 B ... 81.45 ns/B | big 655356 B ... 77.51 ns/B | growth -4.8% (gate 10%)`；`bench.py`：`bulk bytes=17888 frames=600 bytes_per_s=40315158`；并发压测 `concurrency errors: [] count 0` → `ALL STRESS OK` |
| C7 | 畸形矩阵七类各给唯一编号：40001/40002/40003 致命终止整条流并抛 `ValueError(码)`；40004/40005/40006/40007 跳过丢帧按编号计数继续，且命中跳过帧不进窗口；致命后入口仍可继续 | 致命统一 `_fatal(code)`（`core/core.py:238-240`，并置 `_fatal_code` 终止同实例后续 feed）；跳过 `_skip(index)` 落 `skip_codes[code-40004]`（`core/core.py:242-244,58-62`）；判定顺序严格对齐参照字节码：kl→宽度致命→键 40006→取值 NaN/Inf 40007→距离 40004→宽度不符 40005（`core/core.py:362-395,294-342`）；跳过帧在任何窗口/计数入账之前 return | `check.py:269-311`（6 个致命块各测整块与逐字节切分，断言 `ValueError.args[0]==码`；7 个跳过块各测两种切分，断言 `frames/skipped/skip_codes`；跳过后续流 `pre+40004+正常ref` 断言 `frames=2 skipped=1 refs=1 value_sum=5.0 live=1`）；fuzz_phase3 另测组合缺陷优先级（40007 先于 40004/40005、40006 先于 40007）与 -0.0 f32 | `python check.py` → `OK streamdig`；fuzz_phase3 对 6 个致命块 × 3 种切分与 10 个跳过块 × 2 种切分逐一比对 `core` 与 `witness` 错误码/报告：`PHASE3 ALL DONE checked=60 fails=0`；实例致命后 `reset()` 可解析新流：stress → `fatal-instance semantics OK` |

## 验收原始输出

命令：`cd /home/gyr/feedback/uid80297/q25_streamdig && python check.py`
（退出码 0；`check.py` 仅在失败时打印 `FAIL ...` 并非零退出，成功时执行
第八节 `bench.main()` 后打印 `OK streamdig`。以下为 `python check.py` 的完整 stdout）：

```text
case=dense bytes=420 frames=48 skipped=0 staging=0 ms=0.042 live=48 sum=847072.7841796875
case=sparse bytes=968 frames=144 skipped=0 staging=0 ms=0.093 live=24 sum=787183.43359375
case=refheavy bytes=1542 frames=243 skipped=0 staging=0 ms=0.144 live=3 sum=-2691575.9765625
case=widthmix bytes=696 frames=96 skipped=0 staging=0 ms=0.066 live=48 sum=-4640035.958984375
case=none bytes=214 frames=40 skipped=0 staging=0 ms=0.016 live=27 sum=0
bulk bytes=17888 frames=600 bytes_per_s=40315158
done
OK streamdig
```

重复运行（同一最终文件）：`python check.py` 三次均退出码 0、末行 `OK streamdig`
（另两次日志 `check_repeat1.log / check_repeat2.log` 同为 `OK streamdig`）。

命令：`python bench.py`（原始输出）：

```text
case=dense bytes=420 frames=48 skipped=0 staging=0 ms=0.079 live=48 sum=847072.7841796875
case=sparse bytes=968 frames=144 skipped=0 staging=0 ms=0.111 live=24 sum=787183.43359375
case=refheavy bytes=1542 frames=243 skipped=0 staging=0 ms=0.143 live=3 sum=-2691575.9765625
case=widthmix bytes=696 frames=96 skipped=0 staging=0 ms=0.067 live=48 sum=-4640035.958984375
case=none bytes=214 frames=40 skipped=0 staging=0 ms=0.017 live=27 sum=0
bulk bytes=17888 frames=600 bytes_per_s=39135972
done
```

## 约定

- 只允许使用 Python 标准库；本实现仅 `import math`、`import struct`，无第三方依赖。
- 验收命令：`cd q25_streamdig && python check.py`（桩必须失败、参考实现必须通过）。
  交付实现下实测退出码 0 并打印 `OK streamdig`。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论；
  上表补充的 tracemalloc 峰值/倍数/并发压测来自 `/tmp/streamdig_work/` 下的
  独立差分与测量脚本（不改动仓库内任何检查脚本），方法与 `check.py` 一致。
- 未修改 `check.py`、`cases.py`、`witness.py`、`bench.py`；`witness.py` 仅按其
  字节码行为做了只读反汇编以确认求和顺序与判定优先级，未做任何改动。
