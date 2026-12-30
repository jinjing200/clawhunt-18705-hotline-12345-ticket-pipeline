# 18705「12345」便民热线工单主题库增量管道重构 — Harbor 题包

Harbor 格式可直接交付的题目包：`harbor_task/` 是题目本体（instruction / environment / solution / tests）。

| 项 | 内容 |
|---|---|
| 题目 | problem **18705**「`[客户代发] B4 数据管道重构·政务系统·专家·#09692`」 |
| 场景 | 把按到达顺序 append 的热线工单 ETL，重构成「事件时间 + 水位线 + 迟到回填 + 组织沿革两套口径 + 24h 合并/子单 + 工作分钟 SLA + 分区幂等」的增量管道 |
| 规模 | hidden 77,274 事件 / 20,382 工单；dev 2,325 / 616；edge 83 行边界集 |
| 判分 | `harbor_task/tests/test_outputs.py`：**94 条 CHECK / 6 组**（S 契约 12 · F 功能 27 · W 水位线/迟到 24 · O 组织时点 8 · I 幂等/增量 8 · A 守恒/可解释 15），全过 `reward=1` |
| 参考解 | `harbor_task/solution/`（`solve.sh` + `files/pipeline/{engine,runner,cli}.py`，纯标准库） |
| 自验 | `python3 checks/verify.py --mode all` → oracle 94/94 reward 1.0 · empty reward 0.0 · determinism 3/3 · mutants 15/15 + 等价 1/1 |
| 反作弊 | `python3 checks/audit.py` → 15/15（12 静态 + 3 作弊解）；残余风险 R1 见 `docs/anti_cheat_audit.md` §4 |
| 清单 | `meta.json` / `meta-files.json`（`python3 tools/mkmeta.py --check`） |

## 目录

```
harbor_task/
  instruction.md            题面（11 节 §0–§10，22.9 KB）
  task.toml                 Harbor 配置（verifier 900 s / agent 4 h）
  environment/
    Dockerfile              python:3.11-slim，COPY app/，构建期跑一次 legacy 自检
    app/pipeline/           legacy.py（有 10 条缺陷的起始工程）+ cli.py
    app/data/{dev,edge}/    可见输入（与判分夹具逐字节一致，只少 expected/）
  solution/
    solve.sh                装参考解并跑一次 dev
    files/pipeline/         engine.py 287 行 / runner.py 197 行 / cli.py 33 行
  tests/
    test.sh                 判分入口：写 /logs/verifier/reward.{txt,json}
    test_outputs.py         94 CHECK
    fixtures/
      reference.py          独立预言机（509 行）
      gen_fixtures.py       种子生成器（485 行）
      {edge,dev,hidden}_case/  输入 + expected/summary*.json
checks/
  verify.py                 4 段自验（oracle / empty / determinism / mutants）
  mutation.py               15 单点变异 + 1 等价变异
  audit.py                  12 静态探针 + 3 作弊解
  out/                      机器可读结果（每次运行重写）
docs/                       milestones / anti_cheat_audit / mutation_report / telemetry + 结果副本
tools/mkmeta.py             meta.json + meta-files.json（sha256 全量）
```

## 一键复核

```bash
python3 checks/verify.py --mode all     # ok=true：oracle 94/94 · empty 0.0 · determinism 3/3 · mutants 15/15
python3 checks/audit.py                 # 15/15
python3 tools/mkmeta.py --check         # mismatch=0 extra=0
```

每步结果同时写 `checks/out/<step>.json`；本机 macOS python3.9.6 实测：verify all ≈ 55 s、audit ≈ 1.2 s。
