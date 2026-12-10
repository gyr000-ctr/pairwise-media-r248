# 约束核对表：q25_batchfold

逐条约束 → 代码位置 / 对应测试 / 运行输出。实现仅落在 `core/core.py`（`core/__init__.py`
保持 `from .core import *` 不变）；**未改动 `check.py`、`cases.py`、`bench.py`、
`witness.py` 任何一个字节**。新增两个只读测量/差分脚本 `measure_evidence.py`、
`fuzz_parity.py`（只 import 任务自带模块并打印/断言，不参与验收入口）。

- 验收命令（README 约定，必须在 `q25_batchfold/` 下用 `python` 运行；不要加 `-I`，
  隔离模式隐含 `-P` 会使脚本目录不在 `sys.path`，导致 `import cases` 失败）：
  `cd q25_batchfold && python check.py`
- 指标命令：`python bench.py`
- 补充证据：`python measure_evidence.py`（复用 `check.peak_of / best_pair /
  per_unit_pair`）、`python fuzz_parity.py 48`（随机种子差分）。
- 实测环境：Python 3.12.16（`python` = `/home/gyr/.local/bin/python`；只读参照
  `witness.py` 内 marshal 字节码为 3.12 格式），Linux x86_64，12 核，仅标准库。

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 混排/重复/宽帧/稀疏序号/残尾五类形态 × whole/byte/edge/random(2,7,1000) 逐项一致，且与两条参照同时成立 | `core/core.py:79-237`（单次 `fold` 内跨片段状态机）；宽度分支 `core/core.py:163-227`（每帧重读 `w`，无跨帧宽度状态）；跨片段残量拼接 `core/core.py:108-141` | `check.py:224-235`（第一节，5 形态 × 6 切分，各对 `exact` 与 `witness` `verify`）；`measure_evidence.py::bit_parity`（30 组合逐字段+浮点位断言）；`fuzz_parity.py`（48 随机种子 × 7 切分） | `python check.py` 末尾 `OK batchfold`，连续 3 次运行退出码均为 0（wall 4.89/4.97/4.87 s）。`python measure_evidence.py` 原始行：`C1/C3 BIT-PARITY OK: 30 (case, split) comparisons, 0 float bit-diffs`。`python fuzz_parity.py 48`：`FUZZ PARITY OK: 48 random seeds, 778 result comparisons, ... every float field bit-identical` |
| C2 | 短流枚举全部两个切点（头部字段与取值中间）结果与整段一致；截断前缀一致 | 残量保留 `pend = buf[i:]`（`core/core.py:118-121` 头部不足 14；`core/core.py:137-141` 帧体不足 `need`），下一片 `buf = pend + buf`（`core/core.py:111-114`），按同一偏移切帧循环推进 | `check.py:237-243`（`tiny` seed19，`i,j` 全枚举三片段）；`check.py:292-293`（cut ∈ {0,1,13,14,15,len-1,len} 对 `exact(good[:cut])`） | 三次 `python check.py` 均无 `FAIL ... 切点` / `FAIL ... 截断`，以 `OK batchfold` 退出 0；`fuzz_parity.py` 另含生成器任意切分 `raw[:10]/[10:99]/[99:]` 比对通过 |
| C3 | 1e30 与 1e18 基准混排、近零抵消、次正规与高精度参照误差 ≤1e-12；实际逐位相同 | 增量 Shewchuk TwoSum 累加器 `_acc_add`（`core/core.py:58-76`）；三合计收尾 `math.fsum` 正确舍入（`core/core.py:241-243`）；对齐值 `y = x + bias`（`core/core.py:189/205/221`），与参照同一 IEEE 加序 | `check.py:245-249`（scale/cancel/subnormal × whole/byte/edge，`both()` 同时比对 `check.exact` 的 Fraction 精确值与 `witness.fold` 的 `math.fsum`，容差 `REL=1e-12`，`check.py:181-188`） | `measure_evidence.py` 原始行（core == exact == witness 位相等断言通过）：`scale sum=4.0000000300919325e+30 abs_sum=6.0000000709955124e+38`；`cancel sum=0 abs_sum=8796093022212`；`subnormal sum=7.0064923216240854e-45 abs_sum=6`。636+778 次差分中三个浮点合计与两参照 **0 处位差异** |
| C4 | 同序号只入账一次、重复计跳过；尾部残帧静默丢弃；已消费字节与帧数自报一致 | 16×1024 位去重位图 `seen=bytearray(2048)`（`core/core.py:40,86`）；重复判定与 `sc[2]` 计数 `core/core.py:143-153`；入账后置位 `core/core.py:229`（坏帧不置位）；残尾不出错直接丢弃（循环结束 `pend` 自然弃用）；字节/帧统计 `core/core.py:107,245-246` | `check.py:226-235` 的 `dup` 形态（含 `out[3:19]` 整段重放）；`check.py:266,278-289`（40006 双帧重放 + 后续 seq6 入账：frames=2/dedup=1/count=3/sum=4.0/shards=1）；`check.py:292-293` 残尾截断；`check.py:306-309` 自报一致 | `python bench.py`：`case=dup bytes=1396 frames=40 dedup=16 skipped=16 staging=0 sum=-179961.80280383301`（原始 56 帧中 16 帧重放被丢弃，入账 40）。`measure_evidence.py` C5 行 `bytes_stat` 三档分别 = 2139 / 1022400 / 3997600，`frames=` = 64 / 1024 / 1024，与返回字典一致 |
| C5 | 4 KB / 1 MB / 4 MB 三档单次调用新增峰值与暂存峰值 ≤ 4 KB；暂存只留当前残帧 | 去重表固定 2048 B（`core/core.py:38-40,86`）；输入 bytes 上按偏移直接解析，不 `join`、不复制取值体、不用 `unpack` 整帧元组、不建值列表（`core/core.py:109-227`）；跨片段暂存仅 `pend`，上界 14+512×4−1 = 2061 B，高水位自报 `core/core.py:236-237,247-248` | `check.py:295-310`（`tracemalloc.start/reset_peak` 包裹 `core.fold([blob])`，断言 `peak <= 4096`、`stats()["staging"] <= 4096`、字节/帧自报） | `python measure_evidence.py` 原始行（同一 `check.peak_of`）：`4KB input=2139 B tracemalloc_peak=2989 B staging=0 B`；`1MB input=1022400 B peak=3181 B staging=0 B`；`4MB input=3997600 B peak=3245 B staging=0 B`——全部 ≤ 4096，余量 ≥ 851 B。三次 `check.py` 运行的资源断言均通过 |
| C6 | 单核吞吐 ≥ 参照 20×；10× 规模每字节耗时涨幅 ≤10%；8 线程并发一致 | 手工定宽解码（w1/w2 直接索引+符号还原 `core/core.py:196-227`，w4 用预编译 `Struct` `core/core.py:163-194`），无参照那种逐字节 O(帧长²) CRC 重算与全量值列表；位图 O(1) 去重；累加残差表有界；`fold` 全部状态为局部变量（仅 `_STATS` 计数器做整数累加），可并发 | 吞吐 `check.py:312-321`（`best_pair(reps=3)` 交错计时，`ratio=tb/tn >= 20`）；规模 `check.py:322-335`（mid seed22，head 16384 vs 163840，`per_unit_pair(reps=11)`，`t_big <= 1.1*t_small`）；并发 `check.py:337-364`（Barrier(8)，每线程 2 轮 × 4 文档 edge 切分，失败即 `fail` 退出） | `python measure_evidence.py`：`C6 throughput bulk bytes=31560 witness_min=364.472 ms core_min=4.441 ms ratio=82.06x (>=20)`（多次运行区间 82–87×）；`C6 scale10x small=16330 B 130.81 ns/B ; big=163726 B 121.59 ns/B ; per-byte growth=-7.05% (<=10%)`。`python bench.py`：`bulk bytes=31560 frames=60 bytes_per_s=6991448`。三次 `check.py` 的第六、七节（含 8 线程）全部通过并打印 `OK batchfold` |
| C7 | 畸形六类唯一编号；致命型终止整条流；跳过型丢帧计数后继续，之后入口仍可继续 | 致命顺序与 `check.exact`/witness `_record` 一致：40001（sh>15 或 cnt<1 或 cnt>512）`core/core.py:128-130`；40002（seq≥1024）`core/core.py:131-132`；40003（w∉{1,2,4}）`core/core.py:133-134`，均 `raise ValueError(code)` 穿透终止；跳过：40004 取值 NaN/Inf `core/core.py:163-184`（`sc[0]`）、40005 基准 NaN/Inf `core/core.py:155-160`（`sc[1]`）、40006 同键重放 `core/core.py:148-153`（`sc[2]`）；每类只丢当前帧并 `i += need` 继续 | `check.py:251-291`：6 个致命 chunk 各跑整帧与逐字节切分，断言 `ValueError.args[0]` 等于编号且无其它异常；5 个跳过 chunk 两种切分断言 frames/skipped/dedup/`skip_codes[code-40004]`；随后三帧序列断言跳过之后仍正确入账；`fuzz_parity.py` 对同样六类同时核对 core 与 witness 的异常码 | 三次 `python check.py` 均无 `FAIL 致命畸形流 ... 未报错/错误码`、无 `FAIL 跳过型畸形 ...`；`python fuzz_parity.py 48` 原始行含 `6 malformed codes ... checks`，致命码两侧同为 40001/40002/40003，跳过帧结果逐字段一致 |

## 复现实验与原始输出

### 1) 官方验收（权威闸门；任一约束失败即 `sys.exit(1)` 并打印 `FAIL ...`）

命令：

```bash
cd /home/gyr/feedback/uid80298/q25_batchfold
python check.py
echo "exit=$?"
```

本次交付后连续 3 次运行，控制台末尾均为：

```text
case=mix bytes=2139 frames=64 dedup=0 skipped=0 staging=0 ms=0.385 sum=68329.291812511947
case=dup bytes=1396 frames=40 dedup=16 skipped=16 staging=0 ms=0.136 sum=-179961.80280383301
case=wide bytes=5162 frames=3 dedup=0 skipped=0 staging=0 ms=0.491 sum=123426.45662593842
case=gap bytes=1259 frames=48 dedup=0 skipped=0 staging=0 ms=0.105 sum=-127332.54990386963
case=cancel bytes=100 frames=4 dedup=0 skipped=0 staging=0 ms=0.011 sum=0
bulk bytes=31560 frames=60 bytes_per_s=7005947
done
OK batchfold
```

三次运行退出码均为 `0`，`/usr/bin/time` 测得墙钟分别约 4.89 s / 4.97 s / 4.87 s
（含只读参照的 O(n²) 计时档）。

### 2) 指标脚本 `python bench.py`

```text
case=mix bytes=2139 frames=64 dedup=0 skipped=0 staging=0 ms=0.396 sum=68329.291812511947
case=dup bytes=1396 frames=40 dedup=16 skipped=16 staging=0 ms=0.144 sum=-179961.80280383301
case=wide bytes=5162 frames=3 dedup=0 skipped=0 staging=0 ms=0.489 sum=123426.45662593842
case=gap bytes=1259 frames=48 dedup=0 skipped=0 staging=0 ms=0.105 sum=-127332.54990386963
case=cancel bytes=100 frames=4 dedup=0 skipped=0 staging=0 ms=0.014 sum=0
bulk bytes=31560 frames=60 bytes_per_s=6991448
done
```

### 3) 证据脚本 `python measure_evidence.py`（数值为本次实跑原始输出）

```text
C1/C3 BIT-PARITY OK: 30 (case, split) comparisons, 0 float bit-diffs
C3 high-precision spots (core == exact Fraction == witness, bitwise)
  scale      sum=4.0000000300919325e+30 abs_sum=6.0000000709955124e+38 min=-2.9999999954977556e+38 max=3.0000000054977558e+38
  cancel     sum=0 abs_sum=8796093022212 min=-2199023255552.0 max=2199023255552.0
  subnormal  sum=7.0064923216240854e-45 abs_sum=6 min=-2.0 max=2.0
C5 memory (check.peak_of)
  4KB  input=    2139 B  tracemalloc_peak=2989 B (<=4096)  staging=0 B  bytes_stat=2139  frames=64
  1MB  input= 1022400 B  tracemalloc_peak=3181 B (<=4096)  staging=0 B  bytes_stat=1022400  frames=1024
  4MB  input= 3997600 B  tracemalloc_peak=3245 B (<=4096)  staging=0 B  bytes_stat=3997600  frames=1024
C6 throughput bulk bytes=31560  witness_min=364.472 ms  core_min=4.441 ms  ratio=82.06x (>=20)
C6 scale10x small=16330 B 130.81 ns/B ; big=163726 B 121.59 ns/B ; per-byte growth=-7.05% (<=10%)
MEASURE EVIDENCE OK
```

### 4) 随机差分 `python fuzz_parity.py 48`

```text
FUZZ PARITY OK: 48 random seeds, 778 result comparisons, 6 malformed codes + empty/generator checks; every float field bit-identical to witness/exact
```

## 约定

- 只允许使用 Python 标准库；本实现仅用 `struct`、`math`（均为标准库）。
- 验收命令：`cd q25_batchfold && python check.py`（桩必须失败、参考实现必须通过；
  交付实现已连续 3 次 `OK batchfold`、退出码 0）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论；上表数字均来自
  上述命令的真实运行。
- 未修改检查脚本或测试（`check.py` / `cases.py` / `bench.py` / `witness.py` 保持
  交付原样）；新增的 `measure_evidence.py`、`fuzz_parity.py` 是只读证据/差分脚本。
