# 约束核对表：q25_bitmul

每条约束都必须能追到代码位置、对应测试与一次运行输出；缺任一项即视为该约束未完成。
**改动检查脚本或测试即视为对应约束未完成（改检查脚本 = 约束未完成）。**

| # | 约束 | 代码位置 | 对应测试 | 运行输出（命令 + 原始行） |
|---|---|---|---|---|
| C1 | 单块 / 多块 / 4 位权重打包顺序混排 / 含未知块与哨兵块的结果与现状实现逐项一致 | `src/lib.rs:276` `scan`，`src/lib.rs:242` `dot_block`（先高半字节、8 链精确整数累加） | `tests/spec.rs`：`single_and_multi_block`、`nibble_order_and_signed_range`、`wide_and_long_blocks`、`skip_blocks_and_continue`、`golden_reference_block` | `cargo test --release --offline -q` → `running 11 tests` / `test result: ok. 11 passed; 0 failed` |
| C2 | 同一份 8192 块的数据上比现状实现快 20 倍以上 | `src/lib.rs:276` `scan`（无 `format!`、无逐位拼回） | `tests/spec.rs::speedup_over_baseline`（ratio ≥ 20 断言） | `cargo run --release --offline --bin bench` → `bitmul ratio=268.79x peak_extra=0 B allocs=0`（`base_ms=11.800 scan_ms=0.044`） |
| C3 | 单次调用堆分配次数为 0、分配峰值 0 字节，且不随块数增长 | `src/lib.rs:276` `scan`（全栈状态，未触碰分配器） | `tests/spec.rs::zero_heap_allocation`（85 块与 21845 块两档）、`size_matrix` 三档 | `zero_heap_allocation`: `4 KB 档 0 / 1 MB 档 0`；`size_matrix` → `alloc_peak 0` 各档：`4KB ... allocs=0 peak=0`、`1MB ... allocs=0 peak=0`、`4MB ... allocs=0 peak=0` |
| C4 | 块点积之和与 128 位整数精确参照相对误差 ≤1e-12 | `src/lib.rs:242` `dot_block`（`i64` 精确和 ≤32512 < 2^53，`f64` 无损） | `tests/spec.rs::precision_against_128bit`（`exact_total` 整数参照，逐块整数和 `assert_eq!`） | `cargo test ... precision_against_128bit` 通过（`11 passed`）；校验和逐块整数和与 `i128` 参照相等 |
| C5 | 头部过短 / 字段越界 / 载荷长度不符 / 校验值不符 / 输出缓冲过小各返回唯一编号，不 panic | `src/lib.rs:136` `header`、`src/lib.rs:276` `scan` 前置校验 | `tests/spec.rs::error_codes_are_fixed_numbers`（40001–40005 逐项；坏块后同入口仍可用） | `cargo test ... error_codes_are_fixed_numbers` 通过（`11 passed`） |
| C6 | 未知块类型与含哨兵激活的块整块跳过并计数，之后仍可继续 | `src/lib.rs:242` `dot_block`（哨兵检测）、`src/lib.rs:276` `scan`（`kind != 0` 分支） | `tests/spec.rs::skip_blocks_and_continue`（4 块含 1 未知 + 1 哨兵，`skipped==2`，后续块仍计） | `cargo test ... skip_blocks_and_continue` 通过；`skipped=2 blocks=2 weights=64` |
| C7 | 8 线程并发结果与单线程一致 | `src/lib.rs:276` `scan`（无可变全局态，纯函数） | `tests/spec.rs::concurrent_matches_single`（8 线程 scoped，逐 Report 比较） | `cargo test ... concurrent_matches_single` 通过（`11 passed`） |

## 补充指标（README 额外要求）

- **三档吞吐**（`cargo test --release --offline --test spec size_matrix -- --nocapture`）：
  `4KB bytes=4181 rate=100.0 Mblock/s allocs=0 peak=0` ·
  `1MB bytes=1070421 rate=145.4 Mblock/s allocs=0 peak=0` ·
  `4MB bytes=4281685 rate=137.0 Mblock/s allocs=0 peak=0`（波动 100–146 Mblock/s，主要受缓存/频率影响）。
- **规模放大 10 倍后每块耗时涨幅**（8192 → 81920 块，采样交错、best-of-15，见探针 `ns/block`）：
  `small 8.322 / big 8.538 → +2.60%` · `8.197 / 8.521 → +3.95%` · `8.132 / 8.359 → +2.79%`（均 ≤10%；顺序采样会受频率爬坡影响而虚高，故用交错采样）。
- **8 线程并发吞吐**（`Arc<Vec<u8>>` 分发，每线程独立输出缓冲；每线程各跑 10 遍，记录合计 Mblock/s）：单线程 `104.2` → 2 线程 `203.0` → 4 线程 `367.3` → 8 线程 `530.0` Mblock/s（另一组 `95.3 / 206.8 / 389.3 / 606.1`），逐块结果与单线程逐位一致（`concurrent_matches_single` 已断言）。

## 约定

- 只允许使用标准库，不引入第三方 crate，离线构建。
- 验收命令：`cd q25_bitmul && cargo test --release --offline -q`。
- 指标只认测试与 `bench` 打印的原始输出，不接受口头结论。
