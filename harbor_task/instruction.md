# 「12345」便民热线工单主题库增量管道重构（政务系统 · 数据管道 · 专家）

## 0. 任务目标

`/app/pipeline` 里是一套历史遗留的一次性导入脚本（`legacy.py`）：它按**到达顺序** append 工单，不认事件时间、不看水位线、不认组织沿革、不做重复诉求合并、不认节假日历、增量就整表重算。你的任务是在**同一个 CLI 契约**下把它重做成一条可复算、可增量、可解释的「12345 热线工单主题库」数据管道：

- 事件时间（event_time）与到达时间（ingest_time）分离，按水位线（watermark）切分「已定论」与「仍可能变化」；
- 超过水位线的事件进 side output，不污染主表；迟到事件可经 `--late-arrival` 回填，并产出精确到事件的影响清单；
- 同一呼叫者、同一标准类目在时间窗内的重复诉求合并，一次办结后又来的来电挂成子单；
- 组织沿革（部门拆分/撤并）按**受理时点**归属，同时产出「受理时点归属」与「当前归属」两套口径；
- 时限（SLA）按工作分钟算：只看工作日的上下午时段，扣午休、扣节假日、认调休上班；
- 分区可幂等重写，`--resume` 时不重写内容未变的分区文件。

验收会在三套数据上运行你的管道并逐单元格比对输出：

| 数据集 | 位置 | 说明 |
|---|---|---|
| dev（可见） | `/app/data/dev/` | 可见小规模样例（2,325 行事件、616 张工单），日常自测 |
| edge（可见） | `/app/data/edge/` | 最小边界集（83 行事件，含 2 条坏行；另有 `late/late_round2.jsonl` 7 条迟到事件），每条规则都有一个最小例；判分用同一份数据的副本 |
| hidden（不可见） | 判分时提供，结构同 dev | 77,274 行事件、4 个事件文件、20,382 张工单，脏数据比例与规模都不同 |

三套数据 schema 完全相同，只换数据不换契约：**任何对 dev 数据的硬编码、任何「只在 dev 上对」的写法都会在 hidden 上崩掉**。

约束：Python 3.9+，**只用标准库**（无 pandas、无 pytest、无网络）；输出必须逐字节确定：同输入、同参数两次运行，所有产物 sha256 一致。

---

## 1. CLI 契约

```
python3 -m pipeline.cli run --input <DIR> --out <DIR> --watermark <YYYY-MM-DDTHH:MM:SS>
                           [--late-arrival <FILE>] [--resume]
```

| 参数 | 含义 |
|---|---|
| `--input DIR` | 输入目录（含 `spec/` 与 `events/`） |
| `--out DIR` | 输出目录（不存在则创建；已存在则覆盖写） |
| `--watermark ISO` | 水位线，`YYYY-MM-DDTHH:MM:SS`（无时区后缀）。缺失或无法解析 → **退出码 2，不写任何产物** |
| `--late-arrival FILE` | 迟到事件文件（JSONL，结构同 `events/*.jsonl`）。**该文件不在 `events/` 目录里**，本轮与主数据一起参与校验/去重/计算 |
| `--resume` | 增量模式：读 `--out` 下上一轮的 `state.json`，据此产出 `late_impact.csv`，并跳过内容未变的分区文件重写（见 §7.2） |

- 退出码：成功 0；规格损坏（必需 spec 文件缺失/解析失败、必需列缺失、`events/` 目录不存在）或水位线非法 → 2，且不写任何产物。
- 标准输出打印一行摘要即可，格式不限（参考实现打印 `tickets=N partitions=N rejects=N beyond=N late=N`）。判分只看产物文件与退出码。
- 必须从任意工作目录、以 `cwd=/app` 执行 `python3 -m pipeline.cli ...` 可用。

---

## 2. 输入目录结构

```
<input>/
  spec/
    workhours.json      # 工作时段与合并窗口（必需）
    calendar.csv        # 工作日历覆盖（可选）
    org.csv             # 组织沿革表（必需）
    category_map.csv    # 源类目 → 标准类目（必需）
    sla.csv             # 标准类目 → SLA 工作分钟（必需）
  events/
    *.jsonl             # 事件文件（至少 1 个），文件名随意
```

- `events/` 只读**直接子文件**（不递归子目录），只认 `.jsonl` 扩展名，文件名升序后依次读。
- 跳过空行（只含空白字符的行）；每个非空行必须是一个 JSON 对象。
- 同一文件内，**行号 = 物理行号，从 1 起，空行也占行号**。

### 2.1 `spec/workhours.json`

```json
{"start": "08:30", "lunch_start": "12:00", "lunch_end": "13:30", "end": "17:30", "merge_window_hours": 24}
```

- 四个时刻为 `HH:MM`；工作时段 = `[start, lunch_start)` 与 `[lunch_end, end)`，同一工作日内两段。
- `merge_window_hours`：整数，重复诉求合并窗口（小时）。

### 2.2 `spec/calendar.csv`（可选）

`date,is_workday,note`，`date` 为 `YYYY-MM-DD`，`is_workday` 只认 `1`（工作日）与 `0`（非工作日），其他值忽略该行。

**工作日判定**：日期在 `calendar.csv` 有覆盖 → 取覆盖值；否则 `周一至周五` 为工作日、周六日为休息日。
日历覆盖跨月、跨年都要算对（数据可能跨 2026 年 5 月至 12 月）。

### 2.3 `spec/org.csv` — 组织沿革表（时点维度）

`dept_id,dept_name,current_id,valid_from,valid_to`

| 列 | 说明 |
|---|---|
| `dept_id` | 部门代码（事件里 `dept_id` 引用的就是它） |
| `dept_name` | 部门名称 |
| `current_id` | **当前归属**部门代码：机构改革后该部门并入/改挂到哪个部门；空 = 就是自己 |
| `valid_from` | 该代码在该时点的生效起点 `YYYY-MM-DDTHH:MM:SS`（**含**） |
| `valid_to` | 失效终点 `YYYY-MM-DDTHH:MM:SS`（**不含**），空 = 无终点 |

- 时点查询：给定 `dept_id` 与时刻 `t`，命中 `valid_from <= t < valid_to`（`valid_to` 空视为无穷）的那一行。同一 `dept_id` 的多行区间不重叠。
- 命中不到任何行 → 该事件 `E_DEPT` 拒绝（见 §4）。**机构改革后旧代码失效**：改革时点之后仍用旧代码的事件是脏数据。
- 两套口径：
  - **受理时点归属** `dept_accept` = 受理来电（call）时点命中行的 `dept_id`（= 该 call 的 `dept_id`）；
  - **当前归属** `dept_current` = 同一命中行的 `current_id`，为空时退化为 `dept_id`。

### 2.4 `spec/category_map.csv`

`src_category,std_category`：热线原始类目 → 标准类目。标准类目共 6 个：`市容环境`、`交通出行`、`住房保障`、`教育医疗`、`劳动就业`、`市场监管`（以 `category_map.csv` 的取值为准）。

### 2.5 `spec/sla.csv`

`std_category,sla_work_minutes`：标准类目 → 时限（**工作分钟**，整数）。

---

## 3. 事件模型

每行一个 JSON 对象。

**核心字段**（所有类型都必填）：`event_id`、`ticket_no`、`type`、`event_time`、`ingest_time`。
时间戳格式只接受 `YYYY-MM-DDTHH:MM:SS`（空格写法、缺秒、非法日历日/越界时分秒都算解析失败）。

| `type` | 含义 | 额外必填字段 |
|---|---|---|
| `call` | 受理来电（一张工单的开始） | `caller_key`、`channel`、`src_category`、`dept_id` |
| `transfer` | 转办 | `dept_id`、`from_dept` |
| `handle` | 承办 | `dept_id`、`operator` |
| `finish` | 办结 | `dept_id`、`result_code` |
| `callback` | 回访 | `satisfaction`（整数 1–5） |

「必填/非空」= 键存在且值不为 `null`、不为空串。

---

## 4. 校验、拒绝与去重

按下列**固定顺序**判定，命中第一条即拒绝，写入 `rejects.csv`：

| 序 | `reason_code` | 条件 |
|---|---|---|
| 1 | `E_PARSE` | 该行不是合法 JSON；或解析结果不是 JSON 对象（数组/字符串/数字等），此时 detail 记 `not an object` |
| 2 | `E_TYPE` | `type` 不在 5 个枚举内 |
| 3 | `E_FIELD` | 核心字段缺失/非字符串/空串；或该类型的额外必填字段缺失/为空 |
| 4 | `E_TIME` | `event_time` 或 `ingest_time` 不能按 `YYYY-MM-DDTHH:MM:SS` 解析；或 `event_time > ingest_time` |
| 5 | `E_FIELD` | `callback` 的 `satisfaction` 不是整数或不在 1–5（整数，以及能解析成整数的字符串如 `"3"`，按整数接受；越界、非数字字符串如 `"x"`、空串一律此码） |
| 6 | `E_CATEGORY` | `call` 的 `src_category` 不在 `category_map.csv` 中 |
| 7 | `E_DEPT` | 带 `dept_id` 的类型（call/transfer/handle/finish）在 `event_time` 时点命中不到 `org.csv` 有效行 |

`rejects.csv` 列（顺序固定）：`source,line,event_id,ticket_no,reason_code,detail`

- 行序：校验拒绝与孤儿拒绝（`E_ORPHAN`）合并后，统一按 `(source, line)` 升序写出。

- `source` = 事件文件**基名**（如 `hotline_a.jsonl`）；`line` = 1 起物理行号。
- `detail` = 自由文本（说明原因，确定性、单行、≤120 字符）；判分不比对 detail 文字，只要求非空且 ≤120 字符。
- 被拒记录在 `event_id`/`ticket_no` 上尽量回填原值（解析失败或非对象时为空串），截断到 64 字符。

**去重**：全部通过校验的合法事件（主文件 + `--late-arrival` 文件合并在一起）按 `(ingest_time, source 基名, line)` 升序排序，`event_id` 第一次出现的那条保留，其余同 `event_id` 的事件计入 `events_duplicate`，**不进 rejects**。

---

## 5. 水位线与事件归集

- 水位线 `W = --watermark`（按字符串原样写进产物）。
- 合法且去重后的事件：
  - `event_time <= W` → **已定论**，参与工单计算（`events_applied`）；
  - `event_time > W` → 进 `side_output.csv`（**不影响任何工单、汇总与状态**，`events_beyond_watermark`）。
- 被拒事件无论时间早晚都只进 `rejects.csv`，不进 side output。
- 工单的 SLA 计时若尚未办结，以 `W` 作为「算到什么时候」。

`side_output.csv` 列：`event_id,event_type,ticket_no,event_time,ingest_time`，按 `(event_time, event_id)` 升序。

---

## 6. 工单构建（已定论事件 → 工单事实表）

### 6.1 单张工单的原始事实

先按 `ticket_no` 把已定论事件分组：

- 没有任何 `call` 事件的 `ticket_no`：该 ticket_no 下的**每条**已定论事件各记一条 `E_ORPHAN` 拒绝，不产出工单。
- 有 `call` 的：
  - 主 call = 按 `(event_time, event_id)` 升序第一条 `call`；`accept_time` = 它的 `event_time`，`std_category` = 它的 `src_category` 经映射，`channel`、`caller_key`、`dept_accept`/`dept_current` 都取自它（`dept_current` 取该 call 时点的 org 行，见 §2.3）；
  - `finish_time` = 该 ticket_no 下按 `(event_time, event_id)` 升序**第一条** `finish` 的 `event_time`；无则空串；
  - `satisfaction` = 该 ticket_no 下按 `(event_time, event_id)` 升序**最后一条** `callback` 的 `satisfaction`；无则空串；
  - 该 ticket_no 下 `call` 事件条数记为该单的原始来电数（可大于 1：同一单多通来电）。

### 6.2 重复诉求合并 / 子单

按 `(caller_key, std_category)` 分桶（两个字段都取主 call 的值），桶内按 `(accept_time, ticket_no)` 升序逐张处理，维护一个「当前组」：

1. 桶内第一张 → 开新组：`first = accept_time`，`finish = 该单 finish_time`（无则空），`parent = ""`。
2. 之后每张单 `t`：
   - `within = (t.accept_time - 当前组 first) <= merge_window_hours 小时`（**恰好等于窗口算 within**）；
   - `closed = 当前组 finish 非空 且 t.accept_time > 当前组 finish`；
   - 若 `within` 且 `not closed` → **并入**当前组；组 `finish` 更新规则：`t.finish_time` 为空则组 `finish` 不变；`t.finish_time` 非空时，若组 `finish` 为空则取 `t.finish_time`，否则取两者较晚者（即组 `finish` = 组内所有非空 `finish_time` 的最大值）；
   - 否则 → 开新组：`first = t.accept_time`，`finish = t.finish_time`，`parent = 当前组主单 ticket_no`（当且仅当 `closed` 为真；否则 `parent = ""`，即「窗口过了但上一组还没办结」只开新组、不挂父单）。

每个组产出一行工单，`ticket_no` = 组主单（= 组内 `(accept_time, ticket_no)` 最小的那张单）的 `ticket_no`：

| 列 | 取值 |
|---|---|
| `ticket_no` | 组主单 ticket_no |
| `parent_ticket_no` | 见 6.2；顶级单空串 |
| `accept_time` | 组主单的 `accept_time`（= 组 `first`） |
| `std_category` / `channel` / `caller_key` | 组主单的值 |
| `dept_accept` / `dept_current` | 组主单的受理时点归属 / 当前归属 |
| `merged_calls` | 组内**所有成员单**的 `call` 事件条数之和 |
| `merged_from` | 组内成员 ticket_no 升序，用 `\|` 连接（单成员组就是它自己） |
| `finish_time` | 组 `finish`；未办结为空串 |
| `satisfaction` | 组内各成员单中 `satisfaction` 非空、且其回访时刻最晚的那个值（并列时取 `(accept_time, ticket_no)` 更早的成员）；全组都无 → 空串 |
| `sla_work_minutes` | `sla.csv` 里该 `std_category` 的值；查不到记 0 |
| `partition` | 主单 `accept_time` 的 `YYYY-MM` |

---

## 7. 产物

`--out` 目录下（文件名与列顺序固定）：

| 文件 | 内容 |
|---|---|
| `tickets.csv` | 全部工单（§7.1） |
| `partitions/<YYYY-MM>/tickets.csv` | 按 `partition` 分月的同一张表（§7.2） |
| `dept_monthly.csv` | 部门月度考核汇总，两套口径（§7.3） |
| `late_impact.csv` | 迟到回填影响清单（§7.4） |
| `rejects.csv` | 拒绝清单（§4） |
| `side_output.csv` | 超水位线事件（§5） |
| `dq_report.json` | 数据质量与守恒对账（§7.5） |
| `state.json` | 增量状态（§7.6） |

CSV 一律 UTF-8、`\n` 换行、首行表头、无 BOM、无多余空格。

### 7.1 `tickets.csv`

列（顺序固定，16 列）：

```
ticket_no,parent_ticket_no,accept_time,std_category,channel,caller_key,
dept_accept,dept_current,merged_calls,merged_from,finish_time,status,
sla_work_minutes,used_work_minutes,satisfaction,partition
```

行序按 `(accept_time, ticket_no)` 升序。

**工作分钟与状态**：

- `used_work_minutes`：`[accept_time, end)` 内落在「工作日 × 工作时段」的总秒数 ÷ 60 向下取整到整分钟；`end` = `finish_time`（已办结）或 `W`（未办结）。两段工作时段分别为 `[start, lunch_start)` 与 `[lunch_end, end_of_day)`，左闭右开，跨日累加。
- `status`：
  - 已办结：`used > sla` → `FINISHED_OVERDUE`，否则 `FINISHED_OK`（**恰好用满 = OK**）；
  - 未办结：`used > sla` → `OPEN_OVERDUE`，否则 `OPEN`。

### 7.2 分区写出与 `--resume`

- 每月一个文件：`partitions/<YYYY-MM>/tickets.csv`，列与行序同 `tickets.csv`（只含该月）。
- 必须**原子写**：先写 `<file>.tmp` 再 `os.replace` 到正式文件名，不留 `.tmp`。
- `--resume` 时：若该月上一轮 `state.json.partitions[month]` 记录的 sha256 与本轮将写内容一致、且目标文件存在 → **不重写该文件**（文件 mtime/inode 保持不变），删掉临时文件；内容变了的月份才重写；上一轮有而本轮没有的月份，删掉旧分区文件。
- 不带 `--resume` 时：`partitions/` 目录先清空再写。
- `state.json.partitions` 记录的就是**写出的分区文件的 sha256**（十六进制小写）。

### 7.3 `dept_monthly.csv`

列（顺序固定，11 列）：

```
month,caliber,dept_id,tickets,finished,overdue,open,calls,sla_avg_work_minutes,satisfaction_avg,callback_count
```

- `caliber` 两个值：`accept`（按 `dept_accept` 分组）与 `current`（按 `dept_current` 分组）。
- 分组键 = `(month, dept)`，`month` = `partition`。两套口径**都**从同一份 `tickets.csv` 出发。
- 行序：先全部 `accept` 行（按 `month`、`dept_id` 升序），再全部 `current` 行（同样按 `month`、`dept_id` 升序）。某口径某月某部门没有工单就不出行。
- 列含义（针对该组工单）：
  - `tickets`：工单数；
  - `finished`：`finish_time` 非空的工单数；
  - `overdue`：`status` 以 `OVERDUE` 结尾的工单数；
  - `open`：`status` 以 `OPEN` 开头的工单数；
  - `calls`：`merged_calls` 之和；
  - `sla_avg_work_minutes`：**仅已办结工单**的 `used_work_minutes` 之和 ÷ `finished`，四舍五入（半值进位 ROUND_HALF_UP）到 1 位小数；`finished = 0` 时为空串；
  - `satisfaction_avg`：`satisfaction` 非空工单的满意度均值，同样 1 位小数 ROUND_HALF_UP；无则空串；
  - `callback_count`：`satisfaction` 非空的工单数。

### 7.4 `late_impact.csv`

列：`event_id,event_type,ticket_no,event_time,partition,effect`。
**只有**同时满足：传了 `--late-arrival`、`--resume` 且读到了上一轮 `state.json` 的 `watermark` 时才可能有数据；否则文件仍要写（只有表头）。

**同一水位线重跑（幂等）**：`--resume` 且上一轮 `state.json` 的 `watermark` 与本轮 `--watermark` 字符串完全相同时，视为同一轮重跑——`prev_watermark` 沿用上一轮 state 的 `prev_watermark`，`late_impact.csv` 沿用上一轮已算出的行（可在 `state.json` 里保留一份 `late_impact` 行以支持重跑），其余产物逐字节不变。

候选 = 本轮「已定论」事件中，`source` 基名等于迟到文件基名、且 `event_time <= 上一轮 watermark` 的事件（这些就是「迟到的已定论事件」）。

**「上一轮」的口径**：若上一轮 `state.json` 的 `watermark` **严格早于**本轮水位线 → 上一轮 watermark = 它的 `watermark`，上一轮主单清单 = 它的 `tickets`；否则（同一水位线 `--resume` 重跑）→ 沿用它的 `prev_watermark` 与 `prev_tickets`。这条保证同一水位线重跑逐字节幂等。

对每条候选计算：

| 事件类型 | `effect` |
|---|---|
| `call` | 该 `ticket_no` **不在**上一轮主单清单里、且它最终归属的主单号 ≠ 自身 → `merged_call`；不在上一轮且归属主单 = 自身 → `new_ticket`；在上一轮主单清单里 → `call_count_changed` |
| `finish` | `updated_finish` |
| `callback` | `updated_callback` |
| `transfer` / `handle` | `no_change` |

- 「最终归属的主单」= 本轮 `tickets.csv` 里 `merged_from` 含该 `ticket_no` 的那张工单的 `ticket_no`（本身是主单就是它自己）。
- `partition` = 归属主单的 `partition`；本轮找不到归属主单时用 `event_time` 的 `YYYY-MM`。
- 行序按 `(event_time, event_id)` 升序；`late_backfilled` = 本文件行数。

### 7.5 `dq_report.json`

UTF-8 JSON 对象，键如下（语义必须一致，值与守恒式见 §8）：

| 键 | 含义 |
|---|---|
| `watermark` | 本轮 `--watermark` 原样字符串 |
| `prev_watermark` | 上一轮水位线（仅 `--resume` 且读到上一轮 state 时）；否则 `null` |
| `events_total` | 主文件 + 迟到文件的行数总账：`events_valid + events_duplicate + 校验拒绝数`（**不含**孤儿拒绝） |
| `events_valid` | 通过校验（含超水位线）且去重后的事件数 |
| `events_duplicate` | 因 `event_id` 重复被丢弃的事件数 |
| `events_beyond_watermark` | 合法事件中 `event_time > W` 的条数 |
| `events_applied` | 参与计算的已定论事件数 |
| `rejects_total` | `rejects.csv` 行数 = 校验拒绝数 + 孤儿拒绝数 |
| `rejects_by_reason` | `{reason_code: 条数}`，只列出现过的码，键升序 |
| `tickets` | `tickets.csv` 行数 |
| `merged_groups` | `merged_from` 含 `\|` 的工单数（真正发生过合并的组数） |
| `subtickets` | `parent_ticket_no` 非空的工单数 |
| `org_attribution_diff` | `dept_accept != dept_current` 的工单数 |
| `partitions` | 本轮写出的分区月份列表，升序 |
| `late_backfilled` | `late_impact.csv` 行数（无迟到文件时为 0） |

### 7.6 `state.json`

至少包含（键名固定；允许附加键，例如上一轮的 `late_impact` 行）：

```json
{"watermark": "本轮水位线字符串",
 "prev_watermark": "上一轮水位线或 null",
 "prev_tickets": ["上一轮主单号清单；首轮为 []"],
 "partitions": {"2026-08": "<该月分区文件 sha256>", "...": "..."},
 "tickets": ["本轮全部主单号，字典序升序"],
 "counts": { "与 dq_report.json 相同" }}
```

---

## 8. 守恒与对账（必须成立）

1. `events_total = events_valid + events_duplicate + (rejects_total − 孤儿拒绝数)`，且 `events_valid = events_applied + events_beyond_watermark`。
2. `events_applied` = 已定论合法事件数；`tickets` = `tickets.csv` 行数 = `dept_monthly.csv` 里 `caliber=accept` 各行 `tickets` 之和 = `caliber=current` 各行 `tickets` 之和。
3. `merged_calls` 之和（`caliber=accept` 的 `calls` 之和）= 已定论事件中属于产出工单的 `call` 事件条数（即 `call` 事件总数 − 孤儿 `call` 事件数）。
4. `rejects_total = len(rejects.csv)` = `sum(rejects_by_reason.values())`；`rejects_by_reason` 的键 ⊆ 7 个枚举码。
5. `merged_groups` = `merged_from` 含 `|` 的工单数；`late_backfilled` = `late_impact.csv` 行数。
6. 同 `month / caliber / dept` 的 `finished + open` 不必等于 `tickets` 但 `overdue <= tickets`，且 `open` 恰等于落进 open 态的工单数。

---

## 9. 起点工程与已知缺陷

`/app/pipeline/legacy.py` 能跑完 dev 但不满足本契约，典型缺陷（重构时逐条修掉）：

1. 按文件到达顺序 append，不看 `event_time`，不做水位线切分，也没有 side output；
2. 事件时间戳解析宽松（接受空格写法），坏行直接跳过、不写 `rejects.csv`；
3. 不去重（同 `event_id` 重复计入）；
4. 不读 `org.csv`：部门直接取事件里的 `dept_id`，没有受理时点归属与当前归属两套口径；
5. 不做重复诉求合并，也没有子单与 `parent_ticket_no`；
6. SLA 按自然分钟算：不扣午休、不认节假日、不认调休上班；
7. 未办结工单没有 `used_work_minutes`/超期态；
8. `dept_monthly.csv` 只有一套口径、没有均值列；
9. 没有 `late_impact.csv`、`dq_report.json`、`state.json`；
10. 输出列比契约少，且没有稳定排序；不管 `--resume`。

---

## 10. 判分与自查（不泄漏测试细节）

判分在 `edge`（可见）+ `dev`（可见）+ `hidden`（不可见）三套数据上运行你的 `pipeline.cli`，并把产物与**独立预言机**的期望逐项比对：契约与列头、工单事实表逐单元格、部门月报两套口径与舍入、水位线切分与 side output、迟到回填的两轮增量（`--resume` + `--late-arrival`）、组织时点归属、幂等与分区不重写、守恒对账。

自查建议（本机 python3.9 即可，无需 Docker）：

```
cd /app
python3 -m pipeline.cli run --input data/dev  --out /tmp/o_dev  --watermark 2026-08-19T23:59:59
python3 -m pipeline.cli run --input data/edge --out /tmp/o_edge --watermark 2026-10-31T23:59:59
# 第二轮（迟到回填）：
python3 -m pipeline.cli run --input data/edge --out /tmp/o_edge --watermark 2026-11-30T23:59:59 \
        --late-arrival data/edge/late/late_round2.jsonl --resume
```

同一命令连跑两次，`tickets.csv`、`dept_monthly.csv`、`rejects.csv`、`side_output.csv`、`late_impact.csv`、`dq_report.json`、`state.json`、分区文件的 sha256 必须完全一致。
