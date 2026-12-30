#!/usr/bin/env python3
"""18705 独立预言机（只给测试用，绝不被参考解 import）。

用法：
    python3 reference.py <input_dir> <out_summary.json> --watermark ISO \
        [--late-arrival FILE] [--prev-state STATE.json]

计算 18705「12345 便民热线工单主题库」在给定水位线下的全部期望产物：
tickets / dept_monthly / late_impact / rejects / side_output / dq_report / state。
纯标准库，Python 3.9+。
"""
import argparse
import csv
import hashlib
import io
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

TS_FMT = "%Y-%m-%dT%H:%M:%S"
EVENT_TYPES = ("call", "transfer", "handle", "finish", "callback")
REQUIRED = {
    "call": ("caller_key", "channel", "src_category", "dept_id"),
    "transfer": ("dept_id", "from_dept"),
    "handle": ("dept_id", "operator"),
    "finish": ("dept_id", "result_code"),
    "callback": ("satisfaction",),
}
REASON_CODES = ("E_PARSE", "E_TYPE", "E_FIELD", "E_TIME", "E_DEPT", "E_CATEGORY", "E_ORPHAN")

TICKET_COLS = ["ticket_no", "parent_ticket_no", "accept_time", "std_category", "channel", "caller_key",
               "dept_accept", "dept_current", "merged_calls", "merged_from", "finish_time", "status",
               "sla_work_minutes", "used_work_minutes", "satisfaction", "partition"]
MONTHLY_COLS = ["month", "caliber", "dept_id", "tickets", "finished", "overdue", "open", "calls",
                "sla_avg_work_minutes", "satisfaction_avg", "callback_count"]
LATE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "partition", "effect"]
REJECT_COLS = ["source", "line", "event_id", "ticket_no", "reason_code", "detail"]
SIDE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "ingest_time"]


# ---------------------------------------------------------------- spec loading
def load_csv(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def hhmm(text):
    hh, mm = text.split(":")
    return int(hh) * 60 + int(mm)


def load_spec(input_dir):
    sp_dir = os.path.join(input_dir, "spec")
    with open(os.path.join(sp_dir, "workhours.json"), encoding="utf-8") as fh:
        wh_raw = json.load(fh)
    wh = {
        "start": hhmm(wh_raw["start"]),
        "lunch_start": hhmm(wh_raw["lunch_start"]),
        "lunch_end": hhmm(wh_raw["lunch_end"]),
        "end": hhmm(wh_raw["end"]),
        "merge_hours": int(wh_raw.get("merge_window_hours", 24)),
    }
    calendar = {}
    cal_path = os.path.join(sp_dir, "calendar.csv")
    if os.path.isfile(cal_path):
        for r in load_csv(cal_path):
            v = r["is_workday"].strip()
            if v in ("0", "1"):
                calendar[r["date"].strip()] = (v == "1")
    category_map = {}
    for r in load_csv(os.path.join(sp_dir, "category_map.csv")):
        category_map[r["src_category"]] = r["std_category"]
    sla = {}
    for r in load_csv(os.path.join(sp_dir, "sla.csv")):
        sla[r["std_category"]] = int(r["sla_work_minutes"])
    org_rows = []
    for r in load_csv(os.path.join(sp_dir, "org.csv")):
        org_rows.append({
            "dept_id": r["dept_id"].strip(),
            "dept_name": r.get("dept_name", ""),
            "current_id": (r.get("current_id") or "").strip(),
            "from": r["valid_from"].strip(),
            "to": (r.get("valid_to") or "").strip(),
        })
    return {"wh": wh, "calendar": calendar, "category_map": category_map, "sla": sla, "org": org_rows}


def org_lookup(spec, dept_id, when_text):
    """受理时点 when_text（YYYY-MM-DDTHH:MM:SS）在 org 沿革表里命中的那一行。"""
    found = None
    for row in spec["org"]:
        if row["dept_id"] != dept_id:
            continue
        if row["from"] <= when_text and (row["to"] == "" or when_text < row["to"]):
            if found is None or row["from"] > found["from"]:
                found = row
    return found


# ------------------------------------------------------------ work-minute math
def is_workday(day, calendar):
    key = day.strftime("%Y-%m-%d")
    if key in calendar:
        return calendar[key]
    return day.weekday() < 5


def work_minutes(start_dt, end_dt, spec):
    """[start, end) 内落在工作日工作时段（上午段 + 下午段）的整分钟数。"""
    if end_dt <= start_dt:
        return 0
    wh = spec["wh"]
    windows = ((wh["start"], wh["lunch_start"]), (wh["lunch_end"], wh["end"]))
    total_sec = 0
    cur_day = start_dt.date()
    while cur_day <= end_dt.date():
        if is_workday(cur_day, spec["calendar"]):
            base = datetime(cur_day.year, cur_day.month, cur_day.day)
            for w_start, w_end in windows:
                seg_lo = max(start_dt, base + timedelta(minutes=w_start))
                seg_hi = min(end_dt, base + timedelta(minutes=w_end))
                if seg_hi > seg_lo:
                    total_sec += int((seg_hi - seg_lo).total_seconds())
        cur_day = cur_day + timedelta(days=1)
    return total_sec // 60


def fmt_ts(dt):
    return dt.strftime(TS_FMT)


def parse_ts(text):
    if not isinstance(text, str):
        raise ValueError("timestamp is not a string")
    return datetime.strptime(text, TS_FMT)


def round_half_up_1(num, den):
    if den == 0:
        return ""
    return str((Decimal(num) / Decimal(den)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


# ------------------------------------------------------------------- ingest
def scan_lines(paths):
    """按给定顺序读文件，产出 (basename, line_no, obj_or_None, err)。"""
    items = []
    for path in paths:
        base = os.path.basename(path)
        with open(path, encoding="utf-8") as fh:
            for lineno, raw in enumerate(fh, 1):
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw.strip())
                except Exception as exc:  # noqa: BLE001
                    items.append((base, lineno, None, str(exc)))
                else:
                    items.append((base, lineno, obj, None))
    return items


def classify(obj, spec):
    """返回 (reason_code, detail) 或 (None, normalized_event_dict)。"""
    if not isinstance(obj, dict):
        return "E_PARSE", "not an object"
    etype = obj.get("type")
    if etype not in EVENT_TYPES:
        return "E_TYPE", "unknown type %r" % (etype,)
    for core in ("event_id", "ticket_no", "event_time", "ingest_time"):
        if not isinstance(obj.get(core), str) or not obj.get(core):
            return "E_FIELD", "missing %s" % core
    for req in REQUIRED[etype]:
        if obj.get(req) in (None, ""):
            return "E_FIELD", "missing %s" % req
    try:
        ev_time = parse_ts(obj["event_time"])
        in_time = parse_ts(obj["ingest_time"])
    except Exception:  # noqa: BLE001
        return "E_TIME", "unparseable timestamp"
    if ev_time > in_time:
        return "E_TIME", "event_time later than ingest_time"
    out = dict(obj)
    if etype == "callback":
        try:
            sat = int(obj["satisfaction"])
        except Exception:  # noqa: BLE001
            return "E_FIELD", "satisfaction not int"
        if sat < 1 or sat > 5:
            return "E_FIELD", "satisfaction out of range"
        out["satisfaction"] = sat
    if etype == "call" and obj["src_category"] not in spec["category_map"]:
        return "E_CATEGORY", "unmapped src_category %r" % (obj["src_category"],)
    if "dept_id" in REQUIRED[etype]:
        if org_lookup(spec, obj["dept_id"], obj["event_time"]) is None:
            return "E_DEPT", "dept %r not valid at %s" % (obj["dept_id"], obj["event_time"])
    out["_ev"] = ev_time
    out["_in"] = in_time
    return None, out


def ingest(paths, spec):
    rejects, valid = [], []
    for base, lineno, obj, err in scan_lines(paths):
        if err is not None:
            rejects.append({"source": base, "line": lineno, "event_id": "", "ticket_no": "",
                            "reason_code": "E_PARSE", "detail": err[:120]})
            continue
        code, payload = classify(obj, spec)
        if code is not None:
            src_obj = obj if isinstance(obj, dict) else {}
            rejects.append({"source": base, "line": lineno,
                            "event_id": str(src_obj.get("event_id", ""))[:64],
                            "ticket_no": str(src_obj.get("ticket_no", ""))[:64],
                            "reason_code": code, "detail": payload[:120]})
            continue
        payload["_src"] = base
        payload["_line"] = lineno
        valid.append(payload)
    valid.sort(key=lambda e: (e["_in"], e["_src"], e["_line"]))
    seen = set()
    kept, ndup = [], 0
    for e in valid:
        if e["event_id"] in seen:
            ndup += 1
            continue
        seen.add(e["event_id"])
        kept.append(e)
    kept.sort(key=lambda e: (e["_ev"], e["type"], e["event_id"]))
    return kept, rejects, ndup


# ------------------------------------------------------------------- tickets
def ticket_of_events(evs, spec):
    """单个 ticket_no 下的全部事件 → 原始工单记录或 None（无 call → 孤儿）。"""
    calls = sorted([e for e in evs if e["type"] == "call"], key=lambda e: (e["_ev"], e["event_id"]))
    if not calls:
        return None, evs
    first_call = calls[0]
    std = spec["category_map"][first_call["src_category"]]
    finishes = sorted([e for e in evs if e["type"] == "finish"], key=lambda e: (e["_ev"], e["event_id"]))
    callbacks = sorted([e for e in evs if e["type"] == "callback"], key=lambda e: (e["_ev"], e["event_id"]))
    org_row = org_lookup(spec, first_call["dept_id"], first_call["event_time"])
    rec = {
        "ticket_no": first_call["ticket_no"],
        "call": first_call,
        "std_category": std,
        "accept_dt": first_call["_ev"],
        "finish_dt": finishes[0]["_ev"] if finishes else None,
        "sat": callbacks[-1]["satisfaction"] if callbacks else "",
        "sat_dt": callbacks[-1]["_ev"] if callbacks else None,
        "dept_accept": org_row["dept_id"],
        "dept_current": org_row["current_id"] or org_row["dept_id"],
        "n_calls": len(calls),
    }
    return rec, None


def build(raw_recs, spec):
    """合并 / 子单编排：按 (caller_key, std_category) 串行窗口分组。"""
    buckets = defaultdict(list)
    for rec in raw_recs.values():
        buckets[(rec["call"]["caller_key"], rec["std_category"])].append(rec)
    window = timedelta(hours=spec["wh"]["merge_hours"])
    tickets = []
    for key in sorted(buckets):
        seq = sorted(buckets[key], key=lambda r: (r["accept_dt"], r["ticket_no"]))
        groups = []
        for rec in seq:
            if not groups:
                groups.append({"master": rec, "first": rec["accept_dt"], "finish": rec["finish_dt"],
                               "members": [rec], "parent": ""})
                continue
            cur = groups[-1]
            within = (rec["accept_dt"] - cur["first"]) <= window
            closed = cur["finish"] is not None and rec["accept_dt"] > cur["finish"]
            if within and not closed:
                cur["members"].append(rec)
                if rec["finish_dt"] is not None and (cur["finish"] is None or rec["finish_dt"] > cur["finish"]):
                    cur["finish"] = rec["finish_dt"]
            else:
                groups.append({"master": rec, "first": rec["accept_dt"], "finish": rec["finish_dt"],
                               "members": [rec], "parent": cur["master"]["ticket_no"] if closed else ""})
        for g in groups:
            m = g["master"]
            members = g["members"]
            latest_sat, latest_sat_dt = "", None
            for x in members:
                if x["sat"] != "" and (latest_sat_dt is None or x["sat_dt"] > latest_sat_dt):
                    latest_sat, latest_sat_dt = x["sat"], x["sat_dt"]
            tickets.append({
                "ticket_no": m["ticket_no"],
                "parent_ticket_no": g["parent"],
                "accept_time": fmt_ts(m["accept_dt"]),
                "std_category": m["std_category"],
                "channel": m["call"]["channel"],
                "caller_key": m["call"]["caller_key"],
                "dept_accept": m["dept_accept"],
                "dept_current": m["dept_current"],
                "merged_calls": sum(x["n_calls"] for x in members),
                "merged_from": "|".join(sorted(x["ticket_no"] for x in members)),
                "finish_time": fmt_ts(g["finish"]) if g["finish"] else "",
                "sla_work_minutes": spec["sla"].get(m["std_category"], 0),
                "satisfaction": latest_sat,
                "partition": m["accept_dt"].strftime("%Y-%m"),
                "_accept_dt": m["accept_dt"],
                "_finish_dt": g["finish"],
            })
    return tickets


def add_status(tickets, spec, watermark_dt):
    for t in tickets:
        sla = t["sla_work_minutes"]
        if t["finish_time"]:
            used = work_minutes(t["_accept_dt"], t["_finish_dt"], spec)
            t["used_work_minutes"] = used
            t["status"] = "FINISHED_OVERDUE" if used > sla else "FINISHED_OK"
        else:
            used = work_minutes(t["_accept_dt"], watermark_dt, spec)
            t["used_work_minutes"] = used
            t["status"] = "OPEN_OVERDUE" if used > sla else "OPEN"
    tickets.sort(key=lambda t: (t["accept_time"], t["ticket_no"]))
    return tickets


def monthly_rows(tickets):
    out = []
    for caliber, field in (("accept", "dept_accept"), ("current", "dept_current")):
        agg = defaultdict(list)
        for t in tickets:
            agg[(t["partition"], t[field])].append(t)
        for month, dept in sorted(agg):
            ts = agg[(month, dept)]
            fin = [t for t in ts if t["finish_time"]]
            sats = [int(t["satisfaction"]) for t in ts if t["satisfaction"] != ""]
            out.append({
                "month": month, "caliber": caliber, "dept_id": dept, "tickets": len(ts),
                "finished": len(fin),
                "overdue": sum(1 for t in ts if t["status"] in ("FINISHED_OVERDUE", "OPEN_OVERDUE")),
                "open": sum(1 for t in ts if t["status"] in ("OPEN", "OPEN_OVERDUE")),
                "calls": sum(t["merged_calls"] for t in ts),
                "sla_avg_work_minutes": round_half_up_1(sum(t["used_work_minutes"] for t in fin), len(fin)),
                "satisfaction_avg": round_half_up_1(sum(sats), len(sats)),
                "callback_count": len(sats),
            })
    return out


def render_csv(cols, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c, "") for c in cols])
    return buf.getvalue()


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------- compute
def compute(input_dir, watermark, late_file=None, prev_state=None):
    spec = load_spec(input_dir)
    wm_dt = parse_ts(watermark)
    event_files = sorted(
        os.path.join(input_dir, "events", n)
        for n in os.listdir(os.path.join(input_dir, "events"))
        if n.endswith(".jsonl")
    )
    paths = list(event_files) + ([late_file] if late_file else [])
    valid, inv_rejects, ndup = ingest(paths, spec)
    applied = [e for e in valid if e["_ev"] <= wm_dt]
    beyond = [e for e in valid if e["_ev"] > wm_dt]

    per_ticket = defaultdict(list)
    for e in applied:
        per_ticket[e["ticket_no"]].append(e)
    raw, orphan_rejects = {}, []
    for tno in sorted(per_ticket):
        rec, orphans = ticket_of_events(per_ticket[tno], spec)
        if rec is None:
            for e in orphans:
                orphan_rejects.append({"source": e["_src"], "line": e["_line"], "event_id": e["event_id"],
                                       "ticket_no": tno, "reason_code": "E_ORPHAN", "detail": "no call event"})
        else:
            raw[tno] = rec

    tickets = add_status(build(raw, spec), spec, wm_dt)
    rejects = sorted(inv_rejects + orphan_rejects, key=lambda r: (r["source"], r["line"]))
    monthly = monthly_rows(tickets)

    by_month = defaultdict(list)
    for t in tickets:
        by_month[t["partition"]].append(t)
    part_sha = {}
    for month in sorted(by_month):
        part_sha[month] = sha256_text(render_csv(TICKET_COLS, by_month[month]))

    prev_wm = None
    prev_ticket_list = []
    if prev_state:
        pwm = prev_state.get("watermark")
        if pwm and pwm < watermark:
            prev_wm = pwm
            prev_ticket_list = list(prev_state.get("tickets") or [])
        else:
            prev_wm = prev_state.get("prev_watermark")
            prev_ticket_list = list(prev_state.get("prev_tickets") or [])
    prev_tickets = set(prev_ticket_list)
    late_rows = []
    if late_file and prev_wm:
        master_of = {}
        ticket_index = {}
        for t in tickets:
            ticket_index[t["ticket_no"]] = t
            for member in t["merged_from"].split("|"):
                master_of[member] = t["ticket_no"]
        late_base = os.path.basename(late_file)
        for e in applied:
            if e["_src"] != late_base or fmt_ts(e["_ev"]) > prev_wm:
                continue
            tno = e["ticket_no"]
            master = master_of.get(tno, tno)
            master_ticket = ticket_index.get(master)
            if e["type"] == "call":
                if tno not in prev_tickets and master != tno:
                    effect = "merged_call"
                elif tno not in prev_tickets:
                    effect = "new_ticket"
                else:
                    effect = "call_count_changed"
            elif e["type"] == "finish":
                effect = "updated_finish"
            elif e["type"] == "callback":
                effect = "updated_callback"
            else:
                effect = "no_change"
            late_rows.append({
                "event_id": e["event_id"], "event_type": e["type"], "ticket_no": tno,
                "event_time": e["event_time"],
                "partition": master_ticket["partition"] if master_ticket else e["_ev"].strftime("%Y-%m"),
                "effect": effect,
            })
        late_rows.sort(key=lambda r: (r["event_time"], r["event_id"]))

    side = sorted(({"event_id": e["event_id"], "event_type": e["type"], "ticket_no": e["ticket_no"],
                    "event_time": e["event_time"], "ingest_time": e["ingest_time"]} for e in beyond),
                  key=lambda r: (r["event_time"], r["event_id"]))

    by_reason = defaultdict(int)
    for r in rejects:
        by_reason[r["reason_code"]] += 1
    dq = {
        "watermark": watermark,
        "prev_watermark": prev_wm,
        "events_total": len(valid) + ndup + len(inv_rejects),
        "events_valid": len(valid),
        "events_duplicate": ndup,
        "events_beyond_watermark": len(beyond),
        "events_applied": len(applied),
        "rejects_total": len(rejects),
        "rejects_by_reason": dict(sorted(by_reason.items())),
        "tickets": len(tickets),
        "merged_groups": sum(1 for t in tickets if "|" in t["merged_from"]),
        "subtickets": sum(1 for t in tickets if t["parent_ticket_no"]),
        "org_attribution_diff": sum(1 for t in tickets if t["dept_accept"] != t["dept_current"]),
        "partitions": sorted(part_sha),
        "late_backfilled": len(late_rows),
    }
    state = {"watermark": watermark, "prev_watermark": prev_wm, "prev_tickets": prev_ticket_list,
             "partitions": part_sha,
             "tickets": sorted(t["ticket_no"] for t in tickets), "counts": dq}
    return {
        "tickets": [{k: v for k, v in t.items() if not k.startswith("_")} for t in tickets],
        "dept_monthly": monthly,
        "late_impact": late_rows,
        "rejects": rejects,
        "side_output": side,
        "dq_report": dq,
        "state": state,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("input_dir")
    ap.add_argument("out_json")
    ap.add_argument("--watermark", required=True)
    ap.add_argument("--late-arrival", default=None)
    ap.add_argument("--prev-state", default=None)
    ns = ap.parse_args(argv)
    prev = None
    if ns.prev_state:
        with open(ns.prev_state, encoding="utf-8") as fh:
            prev = json.load(fh)
    doc = compute(ns.input_dir, ns.watermark, ns.late_arrival, prev)
    with open(ns.out_json, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
