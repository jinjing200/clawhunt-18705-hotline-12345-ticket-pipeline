# 18705 模型盲测试做记录（model_trial）

- 记录时间：2026-12-30 18:40 CST（回执已到，以下全部为实测值）
- 目的：验证「只给题面 + 起始工程」时，不知道参考解与判分脚本的做题者能否读懂题面并做出能过判分的实现；同时暴露题面模糊处。

## 1. 试做设置

| 项 | 值 |
|---|---|
| 试做者 | 独立子代理 `trial_20261230_r1`（首领 18:07 CST 起，与作者不同上下文、不共享作者的实现） |
| 可见范围 | 只有 `docs/runs/trial_20261230_r1/instruction.md`（试做时的题面，22,911 字节）与 `docs/runs/trial_20261230_r1/app/`（`pipeline/{legacy.py,cli.py}` + `data/dev` + `data/edge` 输入） |
| 禁止读取 | `harbor_task/solution/`、`harbor_task/tests/`（含 `expected/`、`reference.py`）、`checks/`、`docs/`、`README.md`、`SOURCES.md` |
| 产出位置 | `docs/runs/trial_20261230_r1/app/pipeline/core.py`（27,553 字节，新建）、`cli.py`（1,127 字节，重写）；`legacy.py` 未动 |
| 判分方式 | 作者把试做者的 `pipeline/` 拷进干净 `/app`（`environment/app` 副本），跑 `harbor_task/tests/test.sh`，读 `/logs/verifier/reward.json` |

## 2. 过程（`docs/runs/trial_20261230_r1/TRIAL.log` 原文）

```
2026-12-30 18:07 CST chief: blind trial started (only instruction.md + app/ copy; no solution/tests/checks)
2026-12-30 18:03:58 CST start
2026-12-30 18:04:09 CST 读完题面
2026-12-30 18:25:27 CST
start
2026-12-30 18:26:57 CST 读完题面(§0-§10)+edge样例，开始写 core.py
2026-12-30 18:29:14 CST 写完 core.py+cli.py；dev 616 单/edge 28 单首次跑通
2026-12-30 18:29:14 CST edge 二轮 --late-arrival+--resume 跑通（32 单, late=6）；幂等/确定性/exit2 全过
2026-12-30 18:29:14 CST 优化工作分钟前缀和、复核守恒式，写 REPORT.md
```

| 项 | 实测 |
|---|---|
| 墙钟总时长 | 18:03:58 → 18:29:14，约 **25 分 16 秒**（其中 18:04–18:25 停摆 21 分钟，试做者无输出） |
| 有效编码 + 自测 | 18:26:57 → 18:29:14，约 **2 分 17 秒**（模型生成速度受限，非人工工时） |
| 自测动作 | dev 616 单 / edge 28 单；edge 二轮 `--late-arrival --resume` → 32 单、late=6；幂等/确定性/exit 2 自查；守恒式脚本核对 |

## 3. 判分结果（作者复跑实测）

```
SUMMARY|total=94|passed=88|failed=6      reward=0.0（88/94）
```

| 失败 CHECK | 组 | 现象 | 根因 |
|---|---|---|---|
| W16 | W 水位线 | `rejects.csv` 逐行比对（dev，21 行） | **题面未规定 `rejects.csv` 行序**：试做者写成「校验拒绝在前、孤儿拒绝在后」，预言机是两类合并后按 `(source, line)` 排序 |
| W17 | W 水位线 | `rejects.csv` 逐行比对（hidden，925 行） | 同上 |
| F03 | F 功能 | hidden `tickets.csv` 第 273 行起不同 | **§6.2 合并组 `finish` 更新规则措辞与预言机不一致**：旧题面写「任一方为空则不更新」，试做者按字面实现（组尚无办结时新成员已办结不写入），预言机取「所有非空 `finish_time` 的最大值」→ hidden 上 13 个合并组的 `finish_time`/`status`/`used_work_minutes` 偏离 |
| F06 | F 功能 | hidden `dept_monthly.csv` 2026-05 accept D01 行不同（321/206/113 vs 322/205/112，942.9 vs 944.2） | 同上（finish 缺失导致 finished/overdue/open 与 SLA 均值偏离） |
| A06 | A 审计 | `dq_report.json` hidden：`subtickets got=4515 want=4528` | 同上（13 个子单未挂父单） |
| A09 | A 审计 | `state.json` hidden 主单清单/分区 sha256 不一致 | 同上（同一批 13 个工单） |

- 通过的 88 条含：全部 12 条 S 契约（CLI 退出码、7 个产物表头列序）、全部 24 条 W 中除 rejects 行序外的 22 条、8 条 O 组织时点全过、8 条 I 幂等/增量全过、hidden 77,274 事件 1.57 s 跑完。
- **dev 与 edge 全过、hidden 才炸**：两处缺陷都只在 hidden 规模上暴露，说明 hidden 集确实承担了「抓边界口径」的作用。

## 4. 试做者自报的存疑点与处理

| # | 试做者原话（`REPORT.md` §未解决/存疑） | 处理 |
|---|---|---|
| 1 | `rejects.csv` 行序题面未规定 | **已修题面**：§4 新增「行序：校验拒绝与孤儿拒绝（`E_ORPHAN`）合并后，统一按 `(source, line)` 升序写出」 |
| 2 | 合并组内「任一方 finish 为空则不更新」按字面实现 | **已修题面**：§6.2 改为「`t.finish_time` 为空则组 `finish` 不变；非空时组 `finish` 为空则取它，否则取较晚者（= 组内所有非空 `finish_time` 的最大值）」，与预言机一致 |
| 3 | `callback` 的 `satisfaction` 为字符串数字（如 `"3"`）时按非整数拒；题面「已能解析成整数」有歧义 | **已修题面**：§4 第 5 行改为「整数，以及能解析成整数的字符串如 `"3"`，按整数接受；越界、非数字字符串如 `"x"`、空串一律 `E_FIELD`」（与预言机 `int(obj["satisfaction"])` 一致；三套数据里只有整数与 `"x"`） |

题面修改后：`instruction.md` 22,911 → **23,215 字节**（仍 11 节 §0–§10）；作者复跑 `python3 checks/verify.py --mode all` → `ok=true`（oracle 94/94 reward 1.0、empty 0.0、determinism 3/3、mutants 15/15 + 等价 1/1）；`tests/`、`solution/`、数据均未改动。

## 5. 结论

- 题面可读性：试做者读完 §0–§10 即写出 27.5 KB 实现，dev/edge 一次跑通，88/94；失分 6 条全部落在两处题面措辞缺陷上，无一处需要猜隐藏数据。
- 修正后预计同一实现可达 94/94（**未验证**：未再跑第二轮盲测；两处缺陷是确定性的行序与取最大值规则，dev/edge 已过）。
- 建议：若时间允许，可在提交前用修正后的题面再跑一轮 r2 复核（约 25 分钟墙钟）。
