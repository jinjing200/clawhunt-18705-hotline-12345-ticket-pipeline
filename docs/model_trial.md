# 18705 · 模型试做记录（盲测）

## 设计与边界

- 试做者：独立子代理（同模型、独立会话，**不看**出题产物），**只允许**读试做目录下的 `instruction.md`（题面副本，22,911 字节）与
  `app/`（起始工程副本：`pipeline/cli.py`、`pipeline/legacy.py`、可见数据 `data/{dev,edge}`）。
- **禁止**读 `harbor_task/solution`、`harbor_task/tests`（含 `fixtures/expected`、`reference.py`）、`checks/`、`tools/`、`README.md`、`SOURCES.md` 及其他单号目录。
- 工作目录 `docs/runs/trial_20261230_r1/`：子代理在里面把 `app/pipeline` 改到能过 dev/edge 的自测；往 `TRIAL.log` 追加行；结束写 `REPORT.md`。
- 评分方式：出题方把子代理改完的 `app/` 当 `APP_DIR`，跑完整判分脚本 `harbor_task/tests/test_outputs.py`（94 条 CHECK，含它没见过的
  `hidden_case` 77,274 条事件 / 20,382 工单），取 reward 与各 CHECK 组通过数。判分原始输出在 `docs/runs/trial_20261230_r1/GRADE_output.txt`。

## 时间线（如实记录）

| 时间（CST） | 事件 |
|---|---|
| 18:03:58 | 第 1 次起跑，18:04:09 读完题面后停顿，无产出 |
| 18:25:27 | 重新起跑（同一试做目录，干净副本） |
| 18:26:57 | 读完 `instruction.md` §0–§10 + edge 样例，开始写 `core.py` |
| 18:27:27 | 重写 `app/pipeline/cli.py`；18:28 写出 `core.py`（27,553 B） |
| 18:29:14 | 自测跑通：dev 616 单 / edge 28 单；edge 二轮 `--late-arrival --resume` 得 32 单（late=6）；幂等/确定性/exit 2 全过；写 `REPORT.md` |
| 18:31 | 出题方判分（下表） |

- 实际编码耗时约 4 分钟（18:25:27 → 18:29:14），读题约 1.5 分钟；第 1 次起跑的中断属子代理侧停摆，未计入。
- 试做者产出：`docs/runs/trial_20261230_r1/app/pipeline/core.py`（新建，27.5 KB）、`cli.py`（重写，1.1 KB）；`legacy.py` 未动。

## 判分实测

命令（仓库根目录，python3.9.6）：
`APP_DIR=docs/runs/trial_20261230_r1/app FIXTURES_DIR=harbor_task/tests/fixtures python3 harbor_task/tests/test_outputs.py`

结果：**`SUMMARY total=94 passed=88 failed=6` → reward 0.0**（6 组中 S_contract 12/12、O_org 8/8、I_idem 8/8 全过；失分集中在 hidden 的合并组办结规则与 rejects.csv 行序）。

| CHECK | 组 | 失分内容 |
|---|---|---|
| F03 | F_feature | hidden `tickets.csv` 逐单元格比对：row 273（TS0007450）第 11 列 `finish` 空 vs 期望 `2026-05-07T19:…` —— 合并组内一方无 finish 时，试做者按「任一方为空则组 finish 保持为空」实现 |
| F06 | F_feature | hidden `dept_monthly.csv` row 0 计数微差（322/205/112 vs 321/206/113，工时 944.2 vs 942.9）：同一合并组 finish 口径影响到 5 月 SLA 逾期归类 |
| W16 | W_watermark | dev `rejects.csv` 21 行逐行比对：row 1 试做者 `E_FIELD` vs 期望 `E_ORPHAN` —— 行序不同（内容相同）：试做者把 E_ORPHAN 排在文件扫描序的校验拒绝之后 |
| W17 | W_watermark | hidden `rejects.csv` 925 行，同一行序问题（row 4 起） |
| A06 | A_audit | hidden `dq_report.json`：`subtickets got=4515 want=4528` —— 子单判定依赖合并组是否 closed，同 F03 口径差异 |
| A09 | A_audit | hidden `state.json` 比对（水位线/主单清单/分区 sha256/counts）不等：`counts` 与 `dq_report` 同源差异 |

## 试做者反馈的题面含糊处（原文见 `docs/runs/trial_20261230_r1/REPORT.md` §未解决）

1. `rejects.csv` 行序题面未规定（试做者按「校验拒绝按扫描序在前、E_ORPHAN 在后」实现，与预言机行序不同）。
2. callback 的 satisfaction 为字符串数字（如 `"3"`）时按「非整数」拒（E_FIELD）；题面「已能解析成整数」措辞略有歧义。
3. 合并组内一方 finish 为空时，组 finish 是否取另一方的非空值 —— 题面按字面读会被实现成「双方都非空才更新」。

## 结论

- 题面**可以独立做出 88/94**（含未见过的 hidden 集 77,274 事件 / 20,382 工单，dev 616 单与 edge 双轮 32 单全对），
  剩余 6 条集中在两处规则（合并组 finish 取值、rejects.csv 行序），属「题面写死一句规则即可闭合」的范围；说明题目可解、难度合适
  （专家题：约 4 分钟出主体、边界规则仍会错）。
- 本次未改动题面与判分（与 18704、18706 处理一致）；如需提高通过率，可在 instruction 的「工单构建」节写明「组 finish = 各成员非空 finish 的较晚者」，
  并在「校验/拒绝」节写明 `rejects.csv` 按 `(source, line)` 升序输出。
- 判分口径提醒：试做在 dev/edge 可见数据上仅 W16 一行序失分，hidden 放大到 5 条，说明仅靠可见数据自测不足以暴露 hidden 规模下的同源差异。
