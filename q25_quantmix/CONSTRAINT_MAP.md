# 约束核对表：q25_quantmix

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 观测混排、重复送达、宽帧、窗口溢出、尾部残帧五类形态在整块/逐字节/结构边界/随机 1000 组切分下逐项一致 | `core/core.py:196 aggregate`（两阶段状态机 `228-302`、窗口与跳过 `305-413`）；跨片暂存 `core/core.py:230-268` | `check.py:234-244`（mix/dup/wide/tail × whole/byte/edge/random×3）；另跑独立模糊 `python /tmp/qm_analysis/fuzz.py`（1200 组随机流×随机切分×双参照） | `python3 check.py` → `OK quantmix`；模糊测试原始行 `functional fuzz fails: 0` / `fatal fuzz fails: 0` / `empty fuzz fails: 0` / `TOTAL: 0` |
| C2 | 短流枚举全部两个切点（头部各字段与取值中间）结果一致 | 同上状态机，`clen` 残量在任意时刻至多持有一帧（`core/core.py:230-268`） | `check.py:258-264` tiny 流全部 `(i,j)` 双切点枚举 | `python3 check.py` → `OK quantmix`（该段无 FAIL 即全枚举通过） |
| C3 | 1e30 尺度混排、近零抵消与次正规取值的四阶累积量同高精度参照相对误差 ≤1e-12 | 两级精确求和：按帧 `math.fsum` 块和 `core/core.py:400-411` + `_FSum` 增量合并 `core/core.py:58-107` | `check.py:267-270` scale/cancel/subnormal × whole/byte/edge，对 Fraction 参照与只读参照双比 | `python3 check.py` → `OK quantmix`；专项测量原始行：`scale/cancel/subnormal worst rel = 0.000e+00`，全形态最坏 `bulk worst rel = 3.404e-16`、`mid worst rel = 1.895e-16`（限 1e-12，余量 ≥4 个数量级） |
| C4 | 窗口内同键只算一次、挤出窗口后重新入账；尾部残帧静默丢弃，已消费字节数与帧数自报一致 | 位图去重 `core/core.py:308-313`（40007）、FIFO 环挤出 `core/core.py:383-390`、残尾落 carry `276-302`、字节/帧自报 `417-421` | `check.py:246-255` window 档（参照自身 `evicted>=24 且 dup==8`）+ 4 个关键切点；`check.py:314-315` 截断；`check.py:328-331` 字节自报 | `python3 check.py` → `OK quantmix`；window 实测 `frames=8224 dup=8 evicted=32`；资源档原始行 `bytes=1048576/1048576`、`bytes=4194304/4194304`（消费字节与输入等长，帧数自报一致） |
| C5 | 4 KB / 1 MB / 4 MB 三档新增内存峰值与暂存峰值 ≤4 KB，位图与窗口环复用 | 导入期预分配 + 线程复用 `core/core.py:110-170`（`array('I')` 环、128KB 位图、`array('d')` 项/部分和槽、carry）；调用期零规模相关分配 | `check.py:318-332` tracemalloc 三档峰值与暂存峰值 | `python3 check.py` → `OK quantmix`；专项原始行：`4KB peak=1188 B`、`1MB peak=1408 B`、`4MB peak=1408 B (limit 4096)`，逐字节切分 `staging peak: 521 (max frame 1033)`；峰值与输入规模无关 |
| C6 | 吞吐 ≥ 只读参照的 20 倍，规模放大 10 倍每帧耗时上升 ≤10%；8 线程并发一致 | 两级 fsum 把每值一次 Python 合并降为每帧 4 次 C 级 fsum + 浅层合并（`core/core.py:400-411`）；单值帧直通 `402-406`；线程局部池 `core/core.py:152-170` | `check.py:335-358` best_pair 吞吐比 + per_unit_pair 10 倍缩放；`check.py:361-387` 8 线程 Barrier 并发 | `python3 check.py` → `OK quantmix`；专项原始行：`speedup=85.5x (need>=20)`；10 倍规模 `small=84.92ns big=79.60ns growth=-6.26% (need<=10)`；16 线程×20 轮压测 `errors: [] count 0` |
| C7 | 畸形逐类唯一编号，跳过型继续 / 致命型终止，之后入口仍可继续 | 致命校验 `core/core.py:184-191 _validate`（40001-40004 抛 ValueError 终止）；跳过 40005 `315-320`、40006 `371-375`、40007 `308-313`，按编号计数后继续 | `check.py:274-313` 六类致命（含整块与逐字节）+ 四类跳过 + 跳过后复算；模糊 `fatal fuzz` | `python3 check.py` → `OK quantmix`；模糊原始行 `fatal fuzz fails: 0`；跳过后复算用例 `frames=2 dup=1 values=2 weight=4` 与 s1/s2/min/max 全部通过 |

## 约定

- 只允许使用 Python 标准库（`array` / `math` / `struct` / `threading`）；不允许引入第三方依赖。
- 验收命令：`cd q25_quantmix && python check.py`（桩必须失败、参考实现必须通过）。
- 指标只认 `check.py` 与 `bench.py` 打印的原始输出，不接受口头结论。

## 复核命令留存

```bash
cd q25_quantmix
python check.py     # 末行 OK quantmix
python bench.py     # 五形态 + bulk 吞吐，末行 done
# 独立模糊（脚本在工作区外，未改动检查脚本）：
python /tmp/qm_analysis/fuzz.py
```
