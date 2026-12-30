"""旧版一次性导入脚本（能跑，但结果不对）。

已知缺陷（重构时必须逐条修掉，题面 §9 有对照）：
  1. 按文件到达顺序 append，不看 event_time，不做水位线切分，也没有 side output；
  2. 时间戳解析宽松（允许空格写法），坏行直接跳过、不写 rejects.csv；
  3. 同一 event_id 重复出现也照单全收；
  4. 不读 org.csv：部门就取事件里的 dept_id，没有受理时点归属与「当前归属」两套口径；
  5. 不做重复诉求合并，也不产出子单 parent_ticket_no；
  6. SLA 按自然分钟算：不扣午休、不认节假日、不认调休上班；
  7. 未办结工单不算 used_work_minutes，也没有 OPEN / OPEN_OVERDUE 状态；
  8. dept_monthly.csv 只有一套口径，没有均值列；
  9. 没有 late_impact.csv / dq_report.json / state.json，也不管 --resume；
 10. 输出列比契约少，且没有稳定排序。
"""
import csv
import json
import os
from datetime import datetime

LEGACY_TICKET_COLS = ["ticket_no", "accept_time", "std_category", "channel", "caller_key",
                      "dept_id", "merged_calls", "finish_time", "status", "sla_work_minutes",
                      "used_work_minutes", "satisfaction"]
LEGACY_MONTHLY_COLS = ["month", "dept_id", "tickets", "finished", "calls"]
TS_LOOSE = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")


def _bytes_minutes(text):
    for f in TS_LOOSE:
        try:
            return datetime.strptime(text, f)
        except (TypeError, ValueError):
            continue
    return None


def _read_csv(path):
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def run(input_dir, out_dir, watermark=None, late_file=None, resume=False):
    os.makedirs(out_dir, exist_ok=True)
    cmap = {r["src_category"]: r["std_category"] for r in _read_csv(os.path.join(input_dir, "spec", "category_map.csv"))}
    sla = {r["std_category"]: int(r["sla_work_minutes"]) for r in _read_csv(os.path.join(input_dir, "spec", "sla.csv"))}
    ev_dir = os.path.join(input_dir, "events")
    files = sorted(n for n in os.listdir(ev_dir) if n.endswith(".jsonl"))
    tickets = {}
    for name in files:
        with open(os.path.join(ev_dir, name), encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(obj, dict) or "ticket_no" not in obj:
                    continue
                tno = obj["ticket_no"]
                t = tickets.setdefault(tno, {"ticket_no": tno, "accept_time": "", "std_category": "",
                                             "channel": "", "caller_key": "", "dept_id": "",
                                             "merged_calls": 0, "finish_time": "", "satisfaction": ""})
                if obj.get("type") == "call":
                    t["merged_calls"] += 1
                    if not t["accept_time"]:
                        t["accept_time"] = obj.get("event_time", "")
                        t["channel"] = obj.get("channel", "")
                        t["caller_key"] = obj.get("caller_key", "")
                        t["std_category"] = cmap.get(obj.get("src_category"), "")
                        t["dept_id"] = obj.get("dept_id", "")
                elif obj.get("type") == "finish" and not t["finish_time"]:
                    t["finish_time"] = obj.get("event_time", "")
                elif obj.get("type") == "callback":
                    t["satisfaction"] = obj.get("satisfaction", "")
    rows = []
    for t in tickets.values():
        a = _bytes_minutes(t["accept_time"])
        f = _bytes_minutes(t["finish_time"])
        t["sla_work_minutes"] = sla.get(t["std_category"], 0)
        if a and f:
            t["used_work_minutes"] = int((f - a).total_seconds() // 60)
            t["status"] = "FINISHED_OVERDUE" if t["used_work_minutes"] > t["sla_work_minutes"] else "FINISHED_OK"
        else:
            t["used_work_minutes"] = ""
            t["status"] = "OPEN"
        rows.append(t)
    with open(os.path.join(out_dir, "tickets.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LEGACY_TICKET_COLS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    monthly = {}
    for r in rows:
        key = (r["accept_time"][:7], r["dept_id"])
        m = monthly.setdefault(key, {"month": key[0], "dept_id": key[1], "tickets": 0, "finished": 0, "calls": 0})
        m["tickets"] += 1
        if r["finish_time"]:
            m["finished"] += 1
        m["calls"] += r["merged_calls"]
    with open(os.path.join(out_dir, "dept_monthly.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LEGACY_MONTHLY_COLS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for k in sorted(monthly):
            w.writerow(monthly[k])
    return len(rows)
