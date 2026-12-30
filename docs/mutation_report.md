# 18705 变异测试报告（mutation_report）

- 执行：`python3 checks/verify.py --mode mutants`（内部调 `checks/mutation.py`），本机 python3.9.6，耗时 46.4 s（两次实测 50.3 / 46.4 s）
- 机器可读结果：`docs/mutation_result.json`（= `checks/out/mutants.json`）
- 口径：每个单点变异只改参考解 `harbor_task/solution/files/pipeline/` 里**一处**逻辑（脚本先断言 `old` 在文件里恰好出现 1 次），覆盖安装到 `environment/app` 副本上，走**正规入口** `tests/test_outputs.py` 的 94 条 CHECK。任一条失败 → reward 0 → 「被抓」。等价变异必须仍 94/94。

## 汇总

| 项 | 数字 |
|---|---|
| 单点变异 | 15 个 |
| 被抓（至少 1 条 CHECK FAIL） | **15/15** |
| 等价变异 | 1 个（EQ-01），仍 **94/94** 通过 |
| 每个变异平均耗时 | 约 3.1 s（46.4 / 15） |

## 明细

| id | 变异（文件） | 说明 | 失败 CHECK | 被抓 |
|---|---|---|---|---|
| MUT-01 | engine.py | 合并窗口 `<=` 改 `<`（恰好 24h 不再合并） | 4（F01 F09 W08 …） | ✓ |
| MUT-02 | engine.py | `finished_before` 置 False（不再挂子单） | 17 | ✓ |
| MUT-03 | engine.py | 合并组办结取最早而不是最晚 | 12 | ✓ |
| MUT-04 | engine.py | 回访取最早一条 | 12 | ✓ |
| MUT-05 | engine.py | 办结取最晚一条 | 6 | ✓ |
| MUT-06 | engine.py | 忽略 calendar.csv 的节假日/调休 | 13 | ✓ |
| MUT-07 | engine.py | 工作时段不扣午休 | 15 | ✓ |
| MUT-08 | runner.py | SLA 边界 `>` 改 `>=` | 9 | ✓ |
| MUT-09 | engine.py | org 沿革区间改闭区间（旧代码改革后仍有效） | 12 | ✓ |
| MUT-10 | engine.py | 重复 event_id 保留 ingest 最晚那条 | 5 | ✓ |
| MUT-11 | engine.py | 均值舍入改银行家舍入（0.25→0.2） | 4（F04 F05 F22 …） | ✓ |
| MUT-12 | engine.py | `merged_from` 分隔符改逗号 | 15 | ✓ |
| MUT-13 | runner.py | `--resume` 仍重写内容未变分区 | 1（I04） | ✓ |
| MUT-14 | runner.py | 同水位线重跑不沿用 prev_watermark | 1（I03） | ✓ |
| MUT-15 | runner.py | `events_total` 重复计入孤儿拒绝 | 9（A01 A02 A03 …） | ✓ |
| EQ-01 | engine.py | 工作日判断等价写法 `weekday() not in (5, 6)` | 0（94/94 仍过） | 等价合法 |
