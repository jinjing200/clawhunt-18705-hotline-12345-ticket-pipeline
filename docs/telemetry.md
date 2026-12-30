# 18705 遥测记录（telemetry）

- 时区：CST（UTC+8）。所有数字来自本机实跑输出（`checks/out/*.json`）与文件 mtime，没有估算值。
- 撰写时间：2026-12-30 17:50 CST。

## 1. 阶段时间戳

| 阶段 | 时间（CST） | 产出 |
|---|---|---|
| 承接骨架（11:45 前次会话残留） | 11:31–11:45 | 目录骨架、`tools/mkmeta.py`、`verify.yml`、`BUILD_BRIEF.md`、参考解 `pipeline/` 草稿 |
| S1 预言机 | 17:07–17:10 | `tests/fixtures/reference.py`（509 行） |
| S2 夹具生成器 | 17:09–17:13 | `gen_fixtures.py`（485 行）+ dev/edge/hidden 三套 + expected |
| S3 参考解修通 | 17:10–17:32 | `engine.py` 287 行 / `runner.py` 197 行 / `cli.py` 33 行，与预言机逐单元格对齐 |
| S4 题面与环境 | 17:24–17:33 | `instruction.md`（23,215 字节，试做后修订；试做副本 22,911 字节）、`legacy.py` 108 行、`Dockerfile`、`task.toml`、`solve.sh`、可见数据拷贝 |
| S5 判分脚本 | 17:28–17:34 | `test_outputs.py`（646 行、94 CHECK）、`test.sh` |
| S6 自验框架 | 17:36–17:40 | `checks/{verify,mutation,audit}.py`，`verify --mode all` ok=true |
| S7 加固 | 17:38–17:42 | 输入 stage 到临时目录（不带 expected）；stub 空壳不再让判分脚本崩溃（94 行全跑完） |
| S8 文档 | 17:43–17:52 | `README/SOURCES/docs/*`、`mkmeta`、提交 GitHub |

## 2. 机器可读结果（本包根目录 `checks/out/`）

| 文件 | 关键字段 | 实测值 |
|---|---|---|
| `all.json` | `ok` / `oracle_checks` / `empty_reward` / `mutants_caught` / `equivalent_pass` | true / 94/94 / 0.0 / 15/15 / 1/1 |
| `oracle.json` | `observed.reward` / `checks_passed` / `checks_total` / `seconds` | 1.0 / 94 / 94 / 2.88 |
| `empty.json` | legacy 起始工程：`observed.reward` / `checks_passed` | 0.0 / 11（共 94）；空白 /app → 0.0 |
| `determinism.json` | 三套数据两两两次运行逐文件 sha256 对比 | edge 10 文件 / dev 11 / hidden 11；首个运行 0.03 / 0.08 / 2.13 s；`differing=[]` |
| `mutants.json` | 单点 15 个全被抓，等价 1 个仍过 | 15/15、1/1；墙钟 46.4 s |
| `audit_result.json` | 15 探针（12 静态 + 3 作弊） | 15/15，1.2 s |

## 3. 规模与耗时

| 集 | 事件行 | 工单 | 参考解单次运行（首次） |
|---|---|---|---|
| edge | 83（+7 迟到） | 28（回填后 32） | 0.03 s |
| dev | 2,325 | 616 | 0.08 s |
| hidden | 77,274 | 20,382 | 2.13 s |

判分整轮（`test_outputs.py` 94 CHECK，含 hidden 一次全量 + dev 三次 + edge 多次 + 两轮增量 + 幂等重跑）约 3 s。
