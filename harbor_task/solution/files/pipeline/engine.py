"""18705 参考实现核心引擎（只用 Python 标准库）。

处理模型：事件时间 + 水位线 + 迟到回填 + 组织时点归属（两套口径）+ 24h 重复诉求合并/子单 + 工作分钟 SLA。
"""
import csv
import hashlib
import json
import os
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

EVENT_TYPES = ("call", "transfer", "handle", "finish", "callback")
REASON_CODES = ("E_PARSE", "E_TYPE", "E_FIELD", "E_TIME", "E_DEPT", "E_CATEGORY", "E_ORPHAN")
REQUIRED = {
    "call": ("caller_key", "channel", "src_category", "dept_id"),
    "transfer": ("dept_id", "from_dept"),
    "handle": ("dept_id", "operator"),
    "finish": ("dept_id", "result_code"),
    "callback": ("satisfaction",),
}
STATUS = ("FINISHED_OK", "FINISHED_OVERDUE", "OPEN", "OPEN_OVERDUE")
TS = "%Y-%m-%dT%H:%M:%S"

TICKET_COLS = ["ticket_no", "parent_ticket_no", "accept_time", "std_category", "channel", "caller_key",
               "dept_accept", "dept_current", "merged_calls", "merged_from", "finish_time", "status",
               "sla_work_minutes", "used_work_minutes", "satisfaction", "partition"]
MONTHLY_COLS = ["month", "caliber", "dept_id", "tickets", "finished", "overdue", "open", "calls",
                "sla_avg_work_minutes", "satisfaction_avg", "callback_count"]
LATE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "partition", "effect"]
REJECT_COLS = ["source", "line", "event_id", "ticket_no", "reason_code", "detail"]


def parse_ts(s):
    if not isinstance(s, str):
        raise ValueError("not a string")
    return datetime.strptime(s, TS)


def fmt_ts(d):
    return d.strftime(TS)


def round1(num, den):
    if den == 0:
        return ""
    v = (Decimal(num) / Decimal(den)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return str(v)


def read_csv(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def load_spec(input_dir):
    spec = os.path.join(input_dir, "spec")
    with open(os.path.join(spec, "workhours.json"), encoding="utf-8") as fh:
        wh = json.load(fh)
    wh["_start"] = _hm(wh["start"])
    wh["_lunch_start"] = _hm(wh["lunch_start"])
    wh["_lunch_end"] = _hm(wh["lunch_end"])
    wh["_end"] = _hm(wh["end"])
    cal = {}
    for r in read_csv(os.path.join(spec, "calendar.csv")):
        cal[r["date"]] = (r["is_workday"].strip() == "1")
    org = read_csv(os.path.join(spec, "org.csv"))
    for r in org:
        r["_from"] = r["valid_from"].strip()
        r["_to"] = r["valid_to"].strip()
    cmap = {}
    for r in read_csv(os.path.join(spec, "category_map.csv")):
        cmap[r["src_category"]] = r["std_category"]
    sla = {}
    for r in read_csv(os.path.join(spec, "sla.csv")):
        sla[r["std_category"]] = int(r["sla_work_minutes"])
    return {"workhours": wh, "calendar": cal, "org": org, "category_map": cmap, "sla": sla}


def _hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def _is_workday(day, cal):
    k = day.strftime("%Y-%m-%d")
    if k in cal:
        return cal[k]
    return day.weekday() < 5


def work_minutes(a, b, sp):
    """[a, b) 落在工作日的工作时段内的整分钟数（向下取整到分钟）。"""
    if b <= a:
        return 0
    wh = sp["workhours"]
    cal = sp["calendar"]
    total_sec = 0
    day = a.date()
    last = b.date()
    wins = [(wh["_start"], wh["_lunch_start"]), (wh["_lunch_end"], wh["_end"])]
    while day <= last:
        if _is_workday(day, cal):
            midnight = datetime(day.year, day.month, day.day)
            for ws, we in wins:
                lo = max(a, midnight + timedelta(minutes=ws))
                hi = min(b, midnight + timedelta(minutes=we))
                if hi > lo:
                    total_sec += int((hi - lo).total_seconds())
        day += timedelta(days=1)
    return total_sec // 60


def org_asof(sp, dept_id, when):
    key = fmt_ts(when) if isinstance(when, datetime) else when
    hits = [r for r in sp["org"] if r["dept_id"] == dept_id
            and r["_from"] <= key and (r["_to"] == "" or key < r["_to"])]
    if not hits:
        return None
    hits.sort(key=lambda r: r["_from"])
    return hits[-1]


def read_event_lines(paths):
    """返回 [(source, line_no, raw_obj_or_None, parse_error)]"""
    out = []
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            for i, line in enumerate(fh, 1):
                s = line.strip()
                if not s:
                    continue
                try:
                    out.append((os.path.basename(p), i, json.loads(s), None))
                except Exception as exc:  # noqa: BLE001
                    out.append((os.path.basename(p), i, None, str(exc)))
    return out


def validate(obj, sp):
    """返回 (reason_code, detail) 或 (None, event_dict)。"""
    if not isinstance(obj, dict):
        return "E_PARSE", "not an object"
    et = obj.get("type")
    if et not in EVENT_TYPES:
        return "E_TYPE", "unknown type %r" % (et,)
    for k in ("event_id", "ticket_no", "event_time", "ingest_time"):
        if not isinstance(obj.get(k), str) or not obj.get(k):
            return "E_FIELD", "missing %s" % k
    for k in REQUIRED[et]:
        if k not in obj or obj[k] in (None, ""):
            return "E_FIELD", "missing %s" % k
    try:
        ev_t = parse_ts(obj["event_time"])
        in_t = parse_ts(obj["ingest_time"])
    except Exception:
        return "E_TIME", "unparseable timestamp"
    if ev_t > in_t:
        return "E_TIME", "event_time later than ingest_time"
    if et == "callback":
        try:
            sat = int(obj["satisfaction"])
        except Exception:
            return "E_FIELD", "satisfaction not int"
        if sat < 1 or sat > 5:
            return "E_FIELD", "satisfaction out of range"
        obj = dict(obj, satisfaction=sat)
    if et == "call":
        if obj["src_category"] not in sp["category_map"]:
            return "E_CATEGORY", "unmapped src_category %r" % obj["src_category"]
    if "dept_id" in REQUIRED[et] or et == "call":
        if org_asof(sp, obj["dept_id"], ev_t) is None:
            return "E_DEPT", "dept %r not valid at %s" % (obj["dept_id"], obj["event_time"])
    return None, dict(obj, _event_time=ev_t, _ingest_time=in_t)


def ingest(paths, sp):
    """解析 / 校验 / 去重。返回 (valid_events, rejects, n_dup)."""
    rejects = []
    valid = []
    for src, lineno, obj, err in read_event_lines(paths):
        if err is not None:
            rejects.append({"source": src, "line": lineno, "event_id": "", "ticket_no": "",
                            "reason_code": "E_PARSE", "detail": err[:120]})
            continue
        code, payload = validate(obj, sp)
        if code is not None:
            src_obj = obj if isinstance(obj, dict) else {}
            rejects.append({"source": src, "line": lineno,
                            "event_id": str(src_obj.get("event_id", ""))[:64],
                            "ticket_no": str(src_obj.get("ticket_no", ""))[:64],
                            "reason_code": code, "detail": payload[:120]})
            continue
        payload["_src"] = src
        payload["_line"] = lineno
        valid.append(payload)
    valid.sort(key=lambda e: (e["_ingest_time"], e["_src"], e["_line"]))
    seen = {}
    dups = 0
    kept = []
    for e in valid:
        if e["event_id"] in seen:
            dups += 1
            continue
        seen[e["event_id"]] = True
        kept.append(e)
    kept.sort(key=lambda e: (e["_event_time"], e["type"], e["event_id"]))
    return kept, rejects, dups


def build_tickets(events, sp, watermark):
    """events: 已去重、已限制 event_time <= watermark。返回 (tickets list of dict, orphan_rejects)."""
    by_ticket = defaultdict(list)
    for e in events:
        by_ticket[e["ticket_no"]].append(e)
    raw = {}
    orphan = []
    for tno, evs in by_ticket.items():
        calls = [e for e in evs if e["type"] == "call"]
        if not calls:
            for e in evs:
                orphan.append({"source": e["_src"], "line": e["_line"], "event_id": e["event_id"],
                               "ticket_no": tno, "reason_code": "E_ORPHAN", "detail": "no call event"})
            continue
        calls.sort(key=lambda e: (e["_event_time"], e["event_id"]))
        call = calls[0]
        std = sp["category_map"][call["src_category"]]
        finishes = sorted([e for e in evs if e["type"] == "finish"], key=lambda e: (e["_event_time"], e["event_id"]))
        finish_t = finishes[0]["_event_time"] if finishes else None
        cbs = sorted([e for e in evs if e["type"] == "callback"], key=lambda e: (e["_event_time"], e["event_id"]))
        sat = cbs[-1]["satisfaction"] if cbs else ""
        sat_time = cbs[-1]["_event_time"] if cbs else None
        org_row = org_asof(sp, call["dept_id"], call["_event_time"])
        raw[tno] = {"ticket_no": tno, "call": call, "std_category": std, "accept_time": call["_event_time"],
                    "finish_time": finish_t, "satisfaction": sat, "sat_time": sat_time,
                    "dept_accept": org_row["dept_id"],
                    "dept_current": org_row["current_id"] or org_row["dept_id"],
                    "members": [tno], "calls": 1, "parent_ticket_no": "", "_n_call_events": len(calls)}
    # 合并 / 子单：按 (caller_key, std_category) 串行处理
    deg = defaultdict(list)
    for t in raw.values():
        deg[(t["call"]["caller_key"], t["std_category"])].append(t)
    window = timedelta(hours=sp["workhours"]["merge_window_hours"])
    groups = []
    for key in sorted(deg):
        seq = sorted(deg[key], key=lambda t: (t["accept_time"], t["ticket_no"]))
        cur = None
        for t in seq:
            if cur is None:
                cur = {"master": t, "first": t["accept_time"], "finish": t["finish_time"],
                       "members": [t], "parent": ""}
                groups.append(cur)
                continue
            gap_ok = (t["accept_time"] - cur["first"]) <= window
            finished_before = cur["finish"] is not None and t["accept_time"] > cur["finish"]
            if gap_ok and not finished_before:
                cur["members"].append(t)
                if t["finish_time"] and (cur["finish"] is None or t["finish_time"] > cur["finish"]):
                    cur["finish"] = t["finish_time"]
            else:
                parent = cur["master"]["ticket_no"] if finished_before else ""
                cur = {"master": t, "first": t["accept_time"], "finish": t["finish_time"],
                       "members": [t], "parent": parent}
                groups.append(cur)
    tickets = []
    for g in groups:
        m = g["master"]
        members = g["members"]
        tno = m["ticket_no"]
        merged_from = "|".join(sorted(x["ticket_no"] for x in members))
        calls = sum(x["_n_call_events"] for x in members)
        sat = ""
        sat_best = None
        for x in members:
            if x["satisfaction"] != "" and (sat_best is None or x["sat_time"] > sat_best):
                sat_best = x["sat_time"]
                sat = x["satisfaction"]
        tickets.append({
            "ticket_no": tno, "parent_ticket_no": g["parent"], "accept_time": fmt_ts(m["accept_time"]),
            "std_category": m["std_category"], "channel": m["call"]["channel"],
            "caller_key": m["call"]["caller_key"], "dept_accept": m["dept_accept"],
            "dept_current": m["dept_current"], "merged_calls": calls, "merged_from": merged_from,
            "finish_time": fmt_ts(g["finish"]) if g["finish"] else "",
            "sla_work_minutes": sp["sla"].get(m["std_category"], 0),
            "satisfaction": sat, "partition": m["accept_time"].strftime("%Y-%m"),
        })
    return tickets, orphan, raw, groups
