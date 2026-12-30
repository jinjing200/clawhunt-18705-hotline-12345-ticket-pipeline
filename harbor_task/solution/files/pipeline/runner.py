"""18705 参考实现：编排（分区写出、部门月报、迟到影响、状态文件）。"""
import csv
import glob
import hashlib
import json
import os
import shutil
from collections import defaultdict

from . import engine as E


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def write_csv(path, cols, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def write_json(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")


def status_of(t, sp, W):
    sla = t["sla_work_minutes"]
    if t["finish_time"]:
        used = E.work_minutes(t["_accept_dt"], t["_finish_dt"], sp)
        t["used_work_minutes"] = used
        t["status"] = "FINISHED_OVERDUE" if used > sla else "FINISHED_OK"
    else:
        elapsed = E.work_minutes(t["_accept_dt"], W, sp)
        t["used_work_minutes"] = elapsed
        t["status"] = "OPEN_OVERDUE" if elapsed > sla else "OPEN"


def run(input_dir, out_dir, watermark, late_file=None, resume=False):
    sp = E.load_spec(input_dir)
    W = E.parse_ts(watermark)
    prev = None
    st_path = os.path.join(out_dir, "state.json")
    if resume and os.path.isfile(st_path):
        with open(st_path, encoding="utf-8") as fh:
            prev = json.load(fh)
    ev_files = sorted(glob.glob(os.path.join(input_dir, "events", "*.jsonl")))
    paths = list(ev_files) + ([late_file] if late_file else [])
    valid, rejects, dups = E.ingest(paths, sp)
    in_window = [e for e in valid if e["_event_time"] <= W]
    beyond = [e for e in valid if e["_event_time"] > W]
    tickets, orphans, raw, groups = E.build_tickets(in_window, sp, W)
    n_invalid = len(rejects)
    rejects = rejects + orphans
    rejects.sort(key=lambda r: (r["source"], r["line"]))
    for t in tickets:
        t["_accept_dt"] = E.parse_ts(t["accept_time"])
        t["_finish_dt"] = E.parse_ts(t["finish_time"]) if t["finish_time"] else None
        status_of(t, sp, W)
    tickets.sort(key=lambda t: (t["accept_time"], t["ticket_no"]))
    part_rows = defaultdict(list)
    for t in tickets:
        part_rows[t["partition"]].append(t)
    # 分区写出
    pdir = os.path.join(out_dir, "partitions")
    if not resume and os.path.isdir(pdir):
        shutil.rmtree(pdir)
    prev_parts = (prev or {}).get("partitions", {})
    parts = {}
    for month in sorted(part_rows):
        rows = sorted(part_rows[month], key=lambda t: (t["accept_time"], t["ticket_no"]))
        p = os.path.join(pdir, month, "tickets.csv")
        tmp = p + ".tmp"
        write_csv(tmp, E.TICKET_COLS, rows)
        h = sha256_file(tmp)
        parts[month] = h
        if resume and prev_parts.get(month) == h and os.path.isfile(p):
            os.remove(tmp)
        else:
            os.replace(tmp, p)
    for month in list(prev_parts):
        if month not in parts and resume:
            old = os.path.join(pdir, month, "tickets.csv")
            if os.path.isfile(old):
                os.remove(old)
    write_csv(os.path.join(out_dir, "tickets.csv"), E.TICKET_COLS, tickets)
    # 部门月报（两套口径）
    monthly = []
    for caliber, col in (("accept", "dept_accept"), ("current", "dept_current")):
        agg = defaultdict(list)
        for t in tickets:
            agg[(t["partition"], t[col])].append(t)
        for (month, dept) in sorted(agg):
            ts = agg[(month, dept)]
            fin = [t for t in ts if t["finish_time"]]
            sat = [int(t["satisfaction"]) for t in ts if t["satisfaction"] != ""]
            monthly.append({
                "month": month, "caliber": caliber, "dept_id": dept, "tickets": len(ts),
                "finished": len(fin),
                "overdue": sum(1 for t in ts if t["status"].endswith("OVERDUE")),
                "open": sum(1 for t in ts if t["status"].startswith("OPEN")),
                "calls": sum(t["merged_calls"] for t in ts),
                "sla_avg_work_minutes": E.round1(sum(t["used_work_minutes"] for t in fin), len(fin)),
                "satisfaction_avg": E.round1(sum(sat), len(sat)),
                "callback_count": len(sat),
            })
    write_csv(os.path.join(out_dir, "dept_monthly.csv"), E.MONTHLY_COLS, monthly)
    # 迟到影响：上一轮水位线 = 上轮 state.watermark（严格早于本轮才推进），
    # 否则沿用上轮 state.prev_watermark —— 保证同一水位线 --resume 重跑逐字节幂等。
    late_rows = []
    prev_wm = None
    prev_ticket_list = []
    if prev:
        pwm = prev.get("watermark")
        if pwm and pwm < watermark:
            prev_wm = pwm
            prev_ticket_list = list(prev.get("tickets") or [])
        else:
            prev_wm = prev.get("prev_watermark")
            prev_ticket_list = list(prev.get("prev_tickets") or [])
    if late_file and prev_wm:
        prev_tickets = set(prev_ticket_list)
        master_of = {}
        ticket_index = {}
        for t in tickets:
            ticket_index[t["ticket_no"]] = t
            for m in t["merged_from"].split("|"):
                master_of[m] = t["ticket_no"]
        for e in in_window:
            if e["_src"] != os.path.basename(late_file):
                continue
            if e["_event_time"].strftime("%Y-%m-%dT%H:%M:%S") > prev_wm:
                continue
            tno = e["ticket_no"]
            master = master_of.get(tno, tno)
            pt = ticket_index.get(master)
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
            partition = pt["partition"] if pt else e["_event_time"].strftime("%Y-%m")
            late_rows.append({"event_id": e["event_id"], "event_type": e["type"], "ticket_no": tno,
                              "event_time": e["event_time"], "partition": partition, "effect": effect})
        late_rows.sort(key=lambda r: (r["event_time"], r["event_id"]))
    write_csv(os.path.join(out_dir, "late_impact.csv"), E.LATE_COLS, late_rows)
    write_csv(os.path.join(out_dir, "rejects.csv"), E.REJECT_COLS, rejects)
    side = [{"event_id": e["event_id"], "event_type": e["type"], "ticket_no": e["ticket_no"],
             "event_time": e["event_time"], "ingest_time": e["ingest_time"]} for e in beyond]
    side.sort(key=lambda r: (r["event_time"], r["event_id"]))
    write_csv(os.path.join(out_dir, "side_output.csv"),
              ["event_id", "event_type", "ticket_no", "event_time", "ingest_time"], side)
    by_reason = defaultdict(int)
    for r in rejects:
        by_reason[r["reason_code"]] += 1
    dq = {
        "watermark": watermark, "prev_watermark": prev_wm,
        "events_total": len(valid) + dups + n_invalid,
        "events_valid": len(valid), "events_duplicate": dups,
        "events_beyond_watermark": len(beyond), "events_applied": len(in_window),
        "rejects_total": len(rejects), "rejects_by_reason": dict(sorted(by_reason.items())),
        "tickets": len(tickets),
        "merged_groups": sum(1 for t in tickets if "|" in t["merged_from"]),
        "subtickets": sum(1 for t in tickets if t["parent_ticket_no"]),
        "org_attribution_diff": sum(1 for t in tickets if t["dept_accept"] != t["dept_current"]),
        "partitions": sorted(parts),
        "late_backfilled": len(late_rows),
    }
    write_json(os.path.join(out_dir, "dq_report.json"), dq)
    state = {"watermark": watermark, "prev_watermark": prev_wm, "prev_tickets": prev_ticket_list,
             "partitions": parts,
             "tickets": sorted(t["ticket_no"] for t in tickets), "counts": dq}
    write_json(st_path, state)
    return dq


class Counter(dict):
    def __missing__(self, k):
        return 0
