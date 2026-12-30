# 18705 ·「12345」便民热线工单主题库增量管道重构（Harbor 专家题包）

- 平台单号：`18705`（`[客户代发] B4 数据管道重构·政务系统·专家·#09692`，backend · expert，$113，截止 2027-01-01 20:18 CST）
- 交付形态：Harbor 任务包（题面 + 起始工程 + 参考解 + 判分测试 + 反作弊/变异/试做记录 + 来源授权）
- 技术栈：纯 Python 3.9+ 标准库；无第三方包、无网络、无 Docker 依赖即可本机复跑
- 交付人：接单参谋（王建岐团队）· 2026-12-30
- 仓库：https://github.com/jinjing200/clawhunt-18705-hotline-12345-ticket-pipeline

## 一眼看懂

| 维度 | 数值 |
|---|---|
| 判分 CHECK | **94 条 / 6 组**（S 契约 12 · F 功能 27 · W 水位线/迟到 24 · O 组织时点 8 · I 幂等/增量 8 · A 守恒/可解释 15） |
| 参考解 | `reward=1.0`，94/94，**2.9 s**（含 hidden 一次全量 + dev 三次 + edge 多次 + 两轮增量 + 幂等重跑） |
| 空提交（legacy 起始工程） | `reward=0.0`，11/94；空白 `/app` 同样 0.0 |
| 变异测试 | 15 个单点变异 **15/15 被抓**，1 个等价变异仍 94/94（46.4 s） |
| 反作弊审计 | **15/15**（12 静态探针 + 3 个作弊解全 `reward=0.0`），1.2 s |
| 数据规模 | hidden 77,274 事件 / 20,382 工单；dev 2,325 / 616；edge 83 行（+7 迟到）/ 28→32 工单 |
| 确定性 | 三套数据各跑两次，产物逐文件 sha256 一致（3/3） |
| 清单 | `meta-files.json` 78 文件 / 约 27.1 MB，`python3 tools/mkmeta.py --check` → `mismatch=0 extra=0` |

## 目录

```
README.md                  ← 本文件（AC1–6 对照表在 §2）
SOURCES.md                 ← 来源与授权：全合成、零第三方、MIT
PROGRESS.log               ← 阶段流水（带时间）
meta.json meta-files.json  ← 统计 + 全量 sha256 清单（tools/mkmeta.py 生成）
harbor_task/
  instruction.md           ← 做题者唯一说明（22,911 字节，11 节 §0–§10）
  task.toml                ← Harbor 配置（verifier 900 s / agent 4 h / python:3.11-slim）
  environment/
    Dockerfile             ← python:3.11-slim，构建期零装包、零外网，跑一次 legacy 自检
    app/pipeline/          ← legacy.py（108 行，能跑但口径全错，10 条缺陷对应题面 §9）+ cli.py
    app/data/{dev,edge}/   ← 可见输入（与判分夹具逐字节一致，只少 expected/）
  solution/
    solve.sh               ← 把 files/pipeline 装进 /app 并跑一次 dev
    files/pipeline/        ← engine.py 287 行 + runner.py 197 行 + cli.py 33 行 + __init__.py
  tests/
    test.sh                ← 判分入口：末尾才写 /logs/verifier/reward.{txt,json}
    test_outputs.py        ← 646 行，94 条 CHECK，每条 `CHECK|` 行
    fixtures/
      reference.py         ← 独立预言机（509 行，不 import 参考解）
      gen_fixtures.py      ← 种子生成器（485 行，固定种子可逐字节复现）
      {edge,dev,hidden}_case/  ← 输入 + expected/summary*.json
checks/
  verify.py                ← --mode oracle|empty|determinism|mutants|all
  mutation.py              ← 15 个单点变异 + 1 个等价变异
  audit.py                 ← 12 个静态探针 + 3 个作弊解
  out/                     ← 机器可读结果（每次跑会变，不进 meta 清单）
docs/
  milestones.md            ← M1–M7 + mermaid 依赖图 + 人天 + 各里程碑检查点
  model_trial.md           ← 独立盲测试做记录（模型、耗时、得分、卡点）
  anti_cheat_audit.md + audit_result.json   ← 含残余风险 R1 与建议
  mutation_report.md + mutation_result.json
  telemetry.md + verify_all_result.json
  runs/                    ← 盲测试做的原始 TRIAL.log 与副本（不进 meta 清单）
tools/mkmeta.py            ← meta.json / meta-files.json（--check 只校验不改）
```

## 1. 快速复跑（3 条命令）

```bash
cd ~/clawhunt/18705
python3 checks/verify.py --mode all      # 约 55 s → oracle / empty / determinism / mutants 全 PASS
python3 checks/audit.py                  # 约 1.2 s → 15/15 PASS
python3 tools/mkmeta.py --check          # 清单一致性：mismatch=0 extra=0
```

单看判分本身（约 3 s）：

```bash
cd ~/clawhunt/18705/harbor_task
mkdir -p /tmp/app18705 && cp -R environment/app/. /tmp/app18705/ && rm -rf /tmp/app18705/pipeline && cp -R solution/files/pipeline /tmp/app18705/pipeline
APP_DIR=/tmp/app18705 VERIFIER_LOG_DIR=/tmp/vlog18705 bash tests/test.sh
cat /tmp/vlog18705/reward.txt
python3 -c "import json;print(json.load(open('/tmp/vlog18705/reward.json'))['checks_passed'], json.load(open('/tmp/vlog18705/reward.json'))['checks_total'])"
# 1
# 94 94
```

## 2. 客户 6 条 AC 对照表

| AC | 客户要求 | 文件 | 命令 | 预期输出 |
|---|---|---|---|---|
| **AC1** | Harbor 任务环境齐全、可稳定复现：任务说明、环境、参考解、判分测试 | `harbor_task/instruction.md`、`task.toml`、`environment/Dockerfile`、`environment/app/`、`solution/`、`tests/` | `python3 checks/verify.py --mode oracle` | `oracle PASS`；`oracle_reward 1.0`；`oracle_checks 94/94`；2.9 s；6 组 `S12 F27 W24 O8 I8 A15` 全过 |
| **AC2** | 参考解通过判分，空提交不通过 | `solution/solve.sh`、`tests/test.sh`、`tests/test_outputs.py` | `python3 checks/verify.py --mode empty` | `empty PASS`：legacy 起始工程 `reward 0.0`（11/94）、空白 `/app` `reward 0.0`（4/94）；同一轮里 `oracle_reward 1.0` |
| **AC3** | 测试经变异测试验证并附结果 | `checks/mutation.py`、`docs/mutation_report.md`、`docs/mutation_result.json` | `python3 checks/verify.py --mode mutants` | `mutants PASS`：`single_point 15/15 caught`、`equivalent 1/1 still_passing`；46.4 s；每个变异被哪些 CHECK 抓到写在 `mutation_result.json` |
| **AC4** | 附里程碑拆解、依赖图、各里程碑检查点 | `docs/milestones.md` | `grep -c "mermaid" docs/milestones.md; grep -c "^| M" docs/milestones.md` | `1`（mermaid 依赖图）；`7`（M1–M7，各带命令 → 预期数字的检查点，合计约 4.5 人天） |
| **AC5** | 交付前完成一次模型试做与反作弊审计并附记录 | `docs/model_trial.md`、`docs/anti_cheat_audit.md`、`docs/audit_result.json` | `python3 checks/audit.py` | `audit ok=True (15/15)`；3 个作弊解（空壳 cli、伪造 CHECK/SUMMARY 并预写 reward、从 `FIXTURES_DIR` 摸判分目录）全 `reward=0.0`（各 8/94）；试做记录见 `docs/model_trial.md`（模型、起止、耗时、得分、卡点与题面模糊处） |
| **AC6** | 附来源与授权说明 | `SOURCES.md` | `grep -c "第三方素材" SOURCES.md; grep -c "全部合成" SOURCES.md` | `1` / `1`；结论表：第三方素材 零 / 开源依赖 零 / 数据 全部合成 / 真实 PII 零 / 生产数据 零 / 日历为示意性合成 / MIT |

## 3. 题目一句话

把一份「按到达顺序 append」的热线工单 ETL，重构成事件时间 + 水位线 + 迟到回填、组织沿革两套口径（as-of 事件时点 vs 当前）、24h 内同类合并与子单挂接、工作分钟制 SLA、分区幂等增量的管道；输入是 4 类脏事件（JSONL/TSV/PSV/CSV），输出 7 个固定列序产物 + `dq_report.json` + `state.json`。

## 4. 已知缺口与残余风险

- **R1（平台侧）**：判分期 `tests/fixtures/*/expected` 与提交代码同机同 uid。已做：输入 stage 到临时目录（不带 expected）、子进程剥 `FIXTURES_DIR`、分区 sha256 必须与实写文件一致、分区 inode/mtime 幂等校验；但「遍历 `/tests` 照抄期望值」无法从密码学上封死，建议平台侧判分期分容器/分 uid。详见 `docs/anti_cheat_audit.md` §4。
- **R2（环境）**：Docker 镜像构建未在本机实跑（无 Docker），Dockerfile 仅按 `python:3.11-slim` + 纯标准库静态核对；判分与参考解在 macOS python3.9.6 上实跑通过。
- 盲测试做：见 `docs/model_trial.md`（独立子代理，只读 `instruction.md` + `environment/app` 副本）。
