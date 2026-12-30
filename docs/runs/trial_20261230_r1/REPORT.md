# 18705 盲测试做回执（trial_20261230_r1）

## 改了什么（仅 app/pipeline/）
- 新增 `app/pipeline/core.py`：按 instruction.md §0–§8 重写整条管道（纯标准库、Python 3.9+）。
  - 严格时间戳解析（仅 `YYYY-MM-DDTHH:MM:SS`）+ 7 级校验链（E_PARSE/E_TYPE/E_FIELD/E_TIME/E_FIELD/E_CATEGORY/E_DEPT，含 callback satisfaction、org 时点命中）。
  - 按 `(ingest_time, source 基名, line)` 排序去重 event_id，重复计入 events_duplicate（不进 rejects）。
  - 水位线切分：event_time<=W 已定论；>W 进 side_output.csv；孤儿单 E_ORPHAN。
  - 工单事实表 16 列：主 call 取值、dept_accept/dept_current 两套口径、finish 首条、callback 末条、多通来电计数。
  - 重复诉求合并：`(caller_key,std_category)` 桶内 `(accept_time,ticket_no)` 顺序，24h 窗口（含等于）、closed 判子单 parent、组 finish 仅双方非空取晚、merged_from、满意度取最晚回访（并列取更早成员）。
  - SLA 工作分钟：工作日（calendar 覆盖 + 调休/节假日/周末）× 上下午两段，扣午休，跨日累加，未办结以 W 为止；状态 FINISHED_OK/OVERDUE、OPEN/OVERDUE（恰好用满=OK）。
  - 产物：tickets.csv、partitions/<YYYY-MM>/tickets.csv（tmp+os.replace 原子写；--resume 内容未变不重写、旧月份删除；非 resume 先清空）、dept_monthly.csv（accept/current 两口径、ROUND_HALF_UP 1 位小数）、late_impact.csv（prev watermark 口径/同水位线幂等沿用）、rejects.csv、side_output.csv、dq_report.json、state.json。
- 重写 `app/pipeline/cli.py`：接 `--input/--out/--watermark/--late-arrival/--resume`，水位线非法/规格损坏/events 缺失 → 退出码 2 且不创建/不写任何产物；`legacy.py` 未动。

## 自测（python3 -m pipeline.cli，cwd=app）
- dev, W=2026-08-19T23:59:59：tickets=616 partitions=4 rejects=21 beyond=12 late=0；events_total=2325 = valid 2292 + dup 18 + 校验拒绝 15（=21−孤儿6）；events_valid=applied 2280+beyond 12；§8 全部守恒式脚本核对通过。
- edge, W=2026-10-31T23:59:59：tickets=28 partitions=3 rejects=15 beyond=4（83 行含 2 坏行；duplicate 1；rejects_by_reason: CATEGORY1/DEPT2/FIELD5/ORPHAN2/PARSE2/TIME2/TYPE1）。
- edge 二轮 --late-arrival late_round2.jsonl --resume --watermark 2026-11-30T23:59:59：tickets=32 partitions=4 late=6（call_count_changed/merged_call/new_ticket/no_change/updated_finish/updated_callback 各命中）。
- 幂等：二轮同命令连跑，tickets/dept_monthly/rejects/side_output/late_impact/dq_report/state 的 sha256 全同，分区文件 mtime+inode 不变（未重写）。
- 确定性：dev 两次独立运行 `diff -r` 全同。
- exit 2：缺 org.csv / workhours.json 损坏 / 缺 events/ 均 rc=2 且未创建输出目录；缺 --watermark rc=2。
- 耗时：dev 0.1s 级；hidden 规模估算数秒内（工作分钟已用按日前缀和）。

## 未解决 / 存疑（不影响已测项）
- rejects.csv 行序题面未规定：现为主文件+迟到文件扫描序的校验拒绝在前，E_ORPHAN 按 ticket_no、(event_time,event_id) 在后；若预言机按别的顺序逐行比对可能差异（内容一致）。
- callback satisfaction 为字符串数字（如 "3"）时按「非整数」拒（E_FIELD）；题面措辞「已能解析成整数」略有歧义，整数与越界/非数字样例行为确定。
- 合并组内「任一方 finish 为空则不更新组 finish」按题面字面实现（若组尚无办结、新成员已办结，组 finish 保持为空）。
