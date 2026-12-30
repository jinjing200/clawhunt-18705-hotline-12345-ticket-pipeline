# 18705 造包简报（~45–60 分钟目标：今天 13:00 前主体全过）

题目：problem 18705（bid 108870，$113，jev_trial，assignment_deadline 2027-01-01 20:18 CST）。
主题：**政务服务 · 12345 便民热线工单主题库**——把按到达顺序 append 的热线工单 ETL 重构为
「事件时间 + 水位线 + 迟到回填 + 组织时点归属（两套口径）+ 24h 合并/子单 + 工作分钟 SLA」的增量管道。

## 直接复用（已在本目录）
- `tools/mkmeta.py`：写 meta.json/meta-files.json（sha256 全量）；`--check` 复核。已改号 18705/#09692。
- `.github/workflows/verify.yml`：verify all → audit → mkmeta --check。

## 照 18704 模板改场景（~/clawhunt/18704 是现成参照，40 分钟造完）
| 18704 文件 | 18705 要改成 |
|---|---|
| harbor_task/instruction.md（35KB，19 节） | 同一骨架换规则：CLI `python3 -m pipeline.cli run --input DIR --out DIR --watermark ISO [--late-arrival FILE] [--resume]`；事件源 话务/转办/承办/回访 JSONL+CSV；spec：org_scd.csv（部门拆分生效日）、calendar.csv（节假日）、category_map.csv、sla_policy.csv、watermark.txt |
| harbor_task/environment/app/pipeline/{cli,legacy}.py | 新的 legacy：按到达顺序 append、不看事件时间、组织取当前、不去重合并、不认日历，带已知错处 docstring |
| harbor_task/tests/fixtures/reference.py（独立预言机） | 18705 版参考实现（两套口径、合并组、SLA 工作分钟、分区幂等） |
| harbor_task/tests/fixtures/gen_fixtures.py | dev（~1k 工单）/ edge（每条规则最小例）/ hidden（≥2 万工单、≥6 万事件）三套，seed 公开+held-out |
| harbor_task/tests/test_outputs.py（110 CHECK / 6 组） | 18705 版约 60–110 CHECK：S 契约 8 / F 功能 18 / W 水位线迟到 10 / O 组织时点 8 / I 幂等增量 7 / A 可解释 4（可按 18704 粒度加密） |
| harbor_task/solution/{solve.sh,files/pipeline/*} | 参考解（分阶段模块） |
| checks/{verify,audit,mutation}.py | 改任务常量与组名；变异 ≥8 单点 + ≥1 等价 |
| docs/{milestones,anti_cheat_audit,mutation_report,telemetry,model_trial}.md + README/SOURCES | 按实测数字填 |

## 铁律
- 不许写没跑过的数字；每个数字都要能在 checks/out/*.json 找到出处。
- instruction 只写目标/输入/产物/约束，不泄漏 tests；判分只读输入算结论。
- 纯标准库 py3.9 可跑，无网络、无第三方包。
- 完成后跑：`python3 checks/verify.py --mode all`（ok=true）、`python3 checks/audit.py`、`python3 tools/mkmeta.py`、`--check`，把结果 append 进 PROGRESS.log（每 10–15 分钟至少一行）。
