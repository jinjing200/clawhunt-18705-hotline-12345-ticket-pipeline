# 18705 模型盲测试做记录（model_trial）

- 撰写时间：2026-12-30 18:30 CST（**进行中版本**，回执后本节数字会被替换为实测值）
- 目的：验证「只给题面 + 起始工程」时，一个不知道参考解与判分脚本的做题者能否读懂题面、做出能过判分的实现；同时收集题面模糊处。

## 1. 试做设置

| 项 | 值 |
|---|---|
| 试做者 | 独立子代理（首领 18:07 CST 起，标识 `trial_20261230_r1`），与本包作者不同上下文 |
| 可见范围 | 只有 `docs/runs/trial_20261230_r1/instruction.md`（22,911 字节）与 `docs/runs/trial_20261230_r1/app/`（`pipeline/{legacy.py,cli.py}` + `data/dev` + `data/edge` 输入） |
| 禁止读取 | `harbor_task/solution/`、`harbor_task/tests/`（含 `expected/`、`reference.py`）、`checks/`、`docs/`、`README.md`、`SOURCES.md` |
| 工作目录 | `docs/runs/trial_20261230_r1/app`（与交付包隔离的副本，不进 meta 清单） |
| 计时 | `TRIAL.log` 逐条时间戳（CST），由试做者自己追加 |
| 判分 | 试做结束后，由作者把该 `app/pipeline/` 拷进干净 `/app`，跑 `harbor_task/tests/test.sh` 取 `reward.json` |

## 2. 过程记录（TRIAL.log 原文）

```
2026-12-30 18:07 CST chief: blind trial started (only instruction.md + app/ copy; no solution/tests/checks)
2026-12-30 18:03:58 CST start
2026-12-30 18:04:09 CST 读完题面
2026-12-30 18:25:27 CST
start
2026-12-30 18:26:57 CST 读完题面(§0-§10)+edge样例，开始写 core.py
```

- 18:03–18:04 第一轮起跑，读完题面后停顿（期间本机断网，18:07 由首领重启副本）。
- 18:25:27 重新起跑，18:26:57 读完题面 §0–§10 与 edge 样例，18:27:27 改写 `cli.py`、18:28:00 写出 `pipeline/core.py`，在推进。

## 3. 回执（待补，不预填）

| 项 | 值 |
|---|---|
| 实际耗时 | 待回执 |
| 判分 reward | 待回执 |
| 通过 / 总数 | 待回执 |
| 失败 CHECK 与原因 | 待回执 |
| 题面模糊处 / 自相矛盾处（试做者逐条列） | 待回执 |

> 本节在试做回执到达前一律留空，不写估计值。若试做未能在交付前跑完，本节写明「未完成」与实际停在哪一步，不编造 reward。
