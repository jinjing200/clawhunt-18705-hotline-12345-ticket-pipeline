# 18705 里程碑拆解（milestones）

题目：`18705`「12345」便民热线工单主题库增量管道重构（B4 · 政务系统 · expert · `#09692`）。
拆解原则：每个里程碑都有**可跑出来的检查点**（命令 → 预期数字），人能照着复核。

## 依赖图

```mermaid
graph TD
  M1["M1 契约冻结<br/>7 个产物列序 / 8 个 reason_code / 94 CHECK<br/>0.5 人天"] --> M2["M2 三套合成数据 + 独立预言机<br/>dev / edge / hidden<br/>1.0 人天"]
  M1 --> M3["M3 起始工程 legacy（10 条真实缺陷）<br/>0.25 人天"]
  M2 --> M4["M4 参考解 pipeline（engine / runner / cli）<br/>1.0 人天"]
  M3 --> M5["M5 判分脚本 test_outputs.py 94 CHECK<br/>0.75 人天"]
  M4 --> M5
  M5 --> M6["M6 反作弊审计 + 变异 + 文档<br/>0.75 人天"]
  M4 --> M6
  M6 --> M7["M7 交付：meta 清单 / README / SOURCES<br/>0.25 人天"]
  M6 -.->|"R1 残余风险给平台侧"| P["平台/首领复核：判分期隔离 tests/"]
```

人天合计：**约 4.5 人天**（做题者只做 M4 那一格，估 6 小时）。

## 里程碑与检查点

| # | 里程碑 | 产出 | 检查点（命令 → 预期） | 人天 |
|---|---|---|---|---|
| M1 | 契约冻结 | `instruction.md`（23,215 字节、11 节 §0–§10）、`task.toml`；5 张 CSV 列序、15 键 dq_report、5 键 state、7 个 reason_code、CLI 退出码 | `grep -c '^## ' instruction.md` → 11；`grep -c '^\\[' task.toml` → 5 | 0.5 |
| M2 | 数据与预言机 | `tests/fixtures/reference.py`（509 行，独立实现，不 import 参考解）、`gen_fixtures.py`（485 行，固定种子）、三套数据 + expected | 三套规模见下表；`python3 gen_fixtures.py --only edge_case` → `built edge_case` | 1.0 |
| M3 | 起始工程 | `environment/app/pipeline/{legacy.py,cli.py}`（能跑、口径全错，缺陷 10 条对应题面 §9）、`data/dev`+`data/edge`、`Dockerfile` | legacy 走判分入口 → reward 0.0，11/94 通过（实测 `checks/out/empty.json`） | 0.25 |
| M4 | 参考解 | `solution/files/pipeline/`（`engine.py` 287 行 + `runner.py` 197 行 + `cli.py` 33 行 + `__init__.py`）、`solution/solve.sh` | `checks/verify.py --mode oracle` → reward 1.0、94/94、2.88 s；edge 0.03 s / dev 0.08 s / hidden 2.13 s | 1.0 |
| M5 | 判分脚本 | `tests/test.sh`、`tests/test_outputs.py`（646 行、94 CHECK / 6 组：S12 F27 W24 O8 I8 A15） | `python3 checks/verify.py --mode oracle` → `oracle_checks=94/94`；empty → `11/94`、reward 0.0 | 0.75 |
| M6 | 审计与变异 | `checks/{verify,audit,mutation}.py`；`docs/{anti_cheat_audit,mutation_report,telemetry}.md` | `checks/verify.py --mode mutants` → 15/15 单点被抓 + 1/1 等价仍 94/94；`checks/audit.py` → 15/15 | 0.75 |
| M7 | 交付 | `meta.json` / `meta-files.json`、`README.md`、`SOURCES.md`、`.github/workflows/verify.yml` | `python3 tools/mkmeta.py --check` → `mismatch=0 extra=0` | 0.25 |

## 三套数据规模（实测，`expected/summary.json`）

| 集 | 事件行 | 事件文件 | 工单 | 拒绝 | 越线 | 合并组 | 子单 | 水位线 |
|---|---|---|---|---|---|---|---|---|
| dev | 2,325 | 4 | 616 | 21 | 12 | 4 | 132 | 2026-08-19T23:59:59 |
| edge | 83（含 2 坏行） | 1 | 28 | 15 | 4 | 2 | 1 | 2026-10-31T23:59:59 |
| hidden | 77,274 | 4 | 20,382 | 925 | 696 | 118 | 4,528 | 2026-08-27T23:59:59 |

edge 另有 `late/late_round2.jsonl`（7 条迟到事件）与第二轮水位线 2026-11-30T23:59:59；迟到回填后 32 张工单、6 条 `late_impact`。
