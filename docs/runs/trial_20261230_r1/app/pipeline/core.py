"""12345 hotline ticket theme-mart pipeline (v2, contract-complete)."""
import csv
import hashlib
import io
import json
import os
import re
import shutil
from datetime import datetime, timedelta, time
from decimal import Decimal, ROUND_HALF_UP

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
TYPES = {"call", "transfer", "handle", "finish", "callback"}
CORE_FIELDS = ("event_id", "ticket_no", "type", "event_time", "ingest_time")
EXTRA_FIELDS = {
    "call": ("caller_key", "channel", "src_category", "dept_id"),
    "transfer": ("dept_id", "from_dept"),
    "handle": ("dept_id", "operator"),
    "finish": ("dept_id", "result_code"),
    "callback": ("satisfaction",),
}
DEPT_TYPES = {"call", "transfer", "handle", "finish"}

TICKET_COLS = ["ticket_no", "parent_ticket_no", "accept_time", "std_category", "channel",
               "caller_key", "dept_accept", "dept_current", "merged_calls", "merged_from",
               "finish_time", "status", "sla_work_minutes", "used_work_minutes",
               "satisfaction", "partition"]
MONTHLY_COLS = ["month", "caliber", "dept_id", "tickets", "finished", "overdue", "open",
                "calls", "sla_avg_work_minutes", "satisfaction_avg", "callback_count"]
REJECT_COLS = ["source", "line", "event_id", "ticket_no", "reason_code", "detail"]
SIDE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "ingest_time"]
LATE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "partition", "effect"]


class SpecError(Exception):
    pass


class BadWatermark(Exception):
    pass


def parse_ts_strict(text):
    if not isinstance(text, str) or not TS_RE.match(text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def parse_hhmm(text):
    if not isinstance(text, str):
        raise SpecError("bad HH:MM")
    m = re.match(r"^(\d{1,2}):(\d{2})$", text.strip())
    if not m:
        raise SpecError("bad HH:MM")
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        raise SpecError("bad HH:MM")
    return time(h, mi)


def read_csv_rows(path, required_cols):
    if not os.path.isfile(path):
        raise SpecError("missing spec file: %s" % path)
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            fieldnames = reader.fieldnames or []
            for c in required_cols:
                if c not in fieldnames:
                    raise SpecError("missing column %s in %s" % (c, path))
            return [dict(r) for r in reader]
    except SpecError:
        raise
    except Exception:
        raise SpecError("cannot parse %s" % path)


class Spec(object):
    pass


def load_spec(input_dir):
    spec_dir = os.path.join(input_dir, "spec")
    if not os.path.isdir(spec_dir):
        raise SpecError("missing spec dir")
    wh_path = os.path.join(spec_dir, "workhours.json")
    if not os.path.isfile(wh_path):
        raise SpecError("missing workhours.json")
    try:
        with open(wh_path, encoding="utf-8") as fh:
            wh = json.load(fh)
    except Exception:
        raise SpecError("cannot parse workhours.json")
    if not isinstance(wh, dict):
        raise SpecError("workhours.json not an object")
    for k in ("start", "lunch_start", "lunch_end", "end"):
        if k not in wh:
            raise SpecError("workhours missing %s" % k)
    s = Spec()
    s.w_start = parse_hhmm(wh["start"])
    s.w_lunch_start = parse_hhmm(wh["lunch_start"])
    s.w_lunch_end = parse_hhmm(wh["lunch_end"])
    s.w_end = parse_hhmm(wh["end"])
    mw = wh.get("merge_window_hours")
    try:
        if isinstance(mw, bool) or not isinstance(mw, int):
            mw = int(mw)
    except Exception:
        raise SpecError("bad merge_window_hours")
    s.merge_window = timedelta(hours=mw)

    cmap = {}
    for r in read_csv_rows(os.path.join(spec_dir, "category_map.csv"),
                           ("src_category", "std_category")):
        src = (r.get("src_category") or "").strip()
        std = (r.get("std_category") or "").strip()
        if src:
            cmap[src] = std
    s.cmap = cmap

    sla = {}
    for r in read_csv_rows(os.path.join(spec_dir, "sla.csv"), ("std_category", "sla_work_minutes")):
        std = (r.get("std_category") or "").strip()
        raw = (r.get("sla_work_minutes") or "").strip()
        try:
            val = int(raw)
        except Exception:
            raise SpecError("bad sla value")
        if std:
            sla[std] = val
    s.sla = sla

    org = {}
    for r in read_csv_rows(os.path.join(spec_dir, "org.csv"),
                           ("dept_id", "dept_name", "current_id", "valid_from", "valid_to")):
        dept_id = (r.get("dept_id") or "").strip()
        if not dept_id:
            continue
        vf = parse_ts_strict((r.get("valid_from") or "").strip())
        if vf is None:
            raise SpecError("bad org valid_from")
        vt_raw = (r.get("valid_to") or "").strip()
        vt = None
        if vt_raw != "":
            vt = parse_ts_strict(vt_raw)
            if vt is None:
                raise SpecError("bad org valid_to")
        cur = (r.get("current_id") or "").strip()
        org.setdefault(dept_id, []).append((vf, vt, dept_id, cur if cur else dept_id))
    s.org = org

    cal = {}
    cal_path = os.path.join(spec_dir, "calendar.csv")
    if os.path.isfile(cal_path):
        try:
            with open(cal_path, encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                fn = reader.fieldnames or []
                if "date" in fn and "is_workday" in fn:
                    for r in reader:
                        d = (r.get("date") or "").strip()
                        v = (r.get("is_workday") or "").strip()
                        if v not in ("1", "0"):
                            continue
                        try:
                            dt = datetime.strptime(d, "%Y-%m-%d").date()
                        except Exception:
                            continue
                        cal[dt] = (v == "1")
        except Exception:
            pass
    s.calendar = cal
    return s


def is_workday(spec, d):
    v = spec.calendar.get(d)
    if v is not None:
        return v
    return d.weekday() < 5


def org_lookup(spec, dept_id, t):
    rows = spec.org.get(dept_id)
    if not rows:
        return None
    for vf, vt, did, cur in rows:
        if vf <= t and (vt is None or t < vt):
            return (did, cur)
    return None


def validate_event(obj, spec):
    if not isinstance(obj, dict):
        return ("E_PARSE", "not an object")
    t = obj.get("type")
    if not isinstance(t, str) or t not in TYPES:
        return ("E_TYPE", "bad type")
    for f in CORE_FIELDS:
        v = obj.get(f)
        if not isinstance(v, str) or v == "":
            return ("E_FIELD", "missing/invalid core field %s" % f)
    for f in EXTRA_FIELDS[t]:
        v = obj.get(f)
        if f == "satisfaction":
            if v is None or v == "":
                return ("E_FIELD", "missing satisfaction")
            continue
        if not isinstance(v, str) or v == "":
            return ("E_FIELD", "missing/invalid field %s" % f)
    et = parse_ts_strict(obj["event_time"])
    it = parse_ts_strict(obj["ingest_time"])
    if et is None or it is None:
        return ("E_TIME", "bad timestamp")
    if et > it:
        return ("E_TIME", "event_time > ingest_time")
    if t == "callback":
        sat = obj.get("satisfaction")
        if isinstance(sat, bool) or not isinstance(sat, int) or sat < 1 or sat > 5:
            return ("E_FIELD", "bad satisfaction")
    if t == "call":
        if obj["src_category"] not in spec.cmap:
            return ("E_CATEGORY", "unknown src_category")
    if t in DEPT_TYPES:
        if org_lookup(spec, obj["dept_id"], et) is None:
            return ("E_DEPT", "no org row at event_time")
    return None


def id_field(obj, key):
    if isinstance(obj, dict):
        v = obj.get(key)
        if isinstance(v, str):
            return v[:64]
    return ""


def iter_event_file(path, source):
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, raw in enumerate(fh, 1):
            s = raw.strip()
            if not s:
                continue
            yield source, lineno, s


def collect_events(input_dir, spec, late_file):
    ev_dir = os.path.join(input_dir, "events")
    if not os.path.isdir(ev_dir):
        raise SpecError("events dir missing")
    sources = []
    for name in sorted(os.listdir(ev_dir)):
        p = os.path.join(ev_dir, name)
        if os.path.isfile(p) and name.endswith(".jsonl"):
            sources.append((p, name))
    if late_file is not None:
        if not os.path.isfile(late_file):
            raise SpecError("late arrival file missing")
        sources.append((late_file, os.path.basename(late_file)))

    rejects = []
    valid = []
    total_lines = 0
    for path, source in sources:
        for src, lineno, s in iter_event_file(path, source):
            total_lines += 1
            try:
                obj = json.loads(s)
            except Exception:
                rejects.append({"source": src, "line": lineno, "event_id": "", "ticket_no": "",
                                "reason_code": "E_PARSE", "detail": "invalid json"})
                continue
            if not isinstance(obj, dict):
                rejects.append({"source": src, "line": lineno, "event_id": "", "ticket_no": "",
                                "reason_code": "E_PARSE", "detail": "not an object"})
                continue
            err = validate_event(obj, spec)
            if err is not None:
                rejects.append({"source": src, "line": lineno,
                                "event_id": id_field(obj, "event_id"),
                                "ticket_no": id_field(obj, "ticket_no"),
                                "reason_code": err[0], "detail": err[1][:120]})
                continue
            obj = dict(obj)
            obj["_source"] = src
            obj["_line"] = lineno
            obj["_et"] = parse_ts_strict(obj["event_time"])
            obj["_it"] = parse_ts_strict(obj["ingest_time"])
            valid.append(obj)

    valid.sort(key=lambda o: (o["ingest_time"], o["_source"], o["_line"]))
    seen = set()
    deduped = []
    dup_count = 0
    for o in valid:
        if o["event_id"] in seen:
            dup_count += 1
            continue
        seen.add(o["event_id"])
        deduped.append(o)
    return deduped, rejects, dup_count, total_lines


def build_day_prefix(spec, days):
    """Return (min_date, prefix): prefix[i] = total work seconds in full days [min_date, min_date+i)."""
    if not days:
        return None, []
    lo = min(days)
    hi = max(days)
    prefix = [0]
    d = lo
    while d <= hi:
        wd = is_workday(spec, d)
        if wd:
            full = 0
            for st, en in ((spec.w_start, spec.w_lunch_start), (spec.w_lunch_end, spec.w_end)):
                full += int((datetime.combine(d, en) - datetime.combine(d, st)).total_seconds())
        else:
            full = 0
        prefix.append(prefix[-1] + full)
        d = d + timedelta(days=1)
    return lo, prefix


def day_partial(spec, d, a, b):
    total = 0
    for st, en in ((spec.w_start, spec.w_lunch_start), (spec.w_lunch_end, spec.w_end)):
        seg_a = datetime.combine(d, st)
        seg_b = datetime.combine(d, en)
        lo = a if a > seg_a else seg_a
        hi = b if b < seg_b else seg_b
        if hi > lo:
            total += int((hi - lo).total_seconds())
    return total


def work_seconds(spec, a, b, day_prefix):
    if b <= a:
        return 0
    lo_date, prefix = day_prefix
    da = a.date()
    db = b.date()
    if da == db:
        if not is_workday(spec, da):
            return 0
        return day_partial(spec, da, a, b)
    total = 0
    if is_workday(spec, da):
        total += day_partial(spec, da, a, datetime.combine(da, time(23, 59, 59)) + timedelta(seconds=1))
    if is_workday(spec, db):
        total += day_partial(spec, db, datetime.combine(db, time(0, 0, 0)), b)
    ia = (da - lo_date).days + 1
    ib = (db - lo_date).days
    if ib > ia:
        total += prefix[ib] - prefix[ia]
    return total


def round1(num, den):
    if den == 0:
        return ""
    val = (Decimal(num) / Decimal(den)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return str(val)


def run_pipeline(input_dir, out_dir, watermark, late_file=None, resume=False):
    if not isinstance(watermark, str) or parse_ts_strict(watermark) is None:
        raise BadWatermark("invalid watermark")
    W_text = watermark
    W = parse_ts_strict(watermark)

    spec = load_spec(input_dir)
    deduped, rejects, dup_count, total_lines = collect_events(input_dir, spec, late_file)

    applied = []
    beyond = []
    for o in deduped:
        if o["_et"] <= W:
            applied.append(o)
        else:
            beyond.append(o)
    beyond.sort(key=lambda o: (o["event_time"], o["event_id"]))

    by_ticket = {}
    for o in applied:
        by_ticket.setdefault(o["ticket_no"], []).append(o)

    orphan_rejects = []
    raws = {}
    for tno in sorted(by_ticket):
        evs = by_ticket[tno]
        calls = [e for e in evs if e["type"] == "call"]
        if not calls:
            for e in sorted(evs, key=lambda e: (e["event_time"], e["event_id"])):
                orphan_rejects.append({
                    "source": e["_source"], "line": e["_line"],
                    "event_id": e["event_id"][:64], "ticket_no": e["ticket_no"][:64],
                    "reason_code": "E_ORPHAN", "detail": "no call event for ticket"})
            continue
        evs_sorted = sorted(evs, key=lambda e: (e["event_time"], e["event_id"]))
        main_call = next(e for e in evs_sorted if e["type"] == "call")
        finishes = [e for e in evs_sorted if e["type"] == "finish"]
        finish_time = finishes[0]["event_time"] if finishes else ""
        callbacks = [e for e in evs_sorted if e["type"] == "callback"]
        if callbacks:
            cb = callbacks[-1]
            satisfaction = cb["satisfaction"]
            cb_time = cb["event_time"]
        else:
            satisfaction = None
            cb_time = ""
        hit = org_lookup(spec, main_call["dept_id"], main_call["_et"])
        raws[tno] = {
            "ticket_no": tno,
            "accept_time": main_call["event_time"],
            "accept_dt": main_call["_et"],
            "std_category": spec.cmap[main_call["src_category"]],
            "channel": main_call["channel"],
            "caller_key": main_call["caller_key"],
            "dept_accept": hit[0],
            "dept_current": hit[1],
            "calls": len(calls),
            "finish_time": finish_time,
            "finish_dt": parse_ts_strict(finish_time) if finish_time else None,
            "satisfaction": satisfaction,
            "cb_time": cb_time,
            "cb_dt": parse_ts_strict(cb_time) if cb_time else None,
        }

    buckets = {}
    for tno, r in raws.items():
        buckets.setdefault((r["caller_key"], r["std_category"]), []).append(r)

    groups = []
    for key in sorted(buckets):
        items = sorted(buckets[key], key=lambda r: (r["accept_time"], r["ticket_no"]))
        cur = None
        for r in items:
            if cur is None:
                cur = {"first_dt": r["accept_dt"], "first": r["accept_time"],
                       "finish": r["finish_time"], "finish_dt": r["finish_dt"],
                       "parent": "", "members": [r]}
                continue
            within = (r["accept_dt"] - cur["first_dt"]) <= spec.merge_window
            closed = bool(cur["finish"]) and r["accept_time"] > cur["finish"]
            if within and not closed:
                cur["members"].append(r)
                if cur["finish"] and r["finish_time"] and r["finish_time"] > cur["finish"]:
                    cur["finish"] = r["finish_time"]
                    cur["finish_dt"] = r["finish_dt"]
            else:
                groups.append(cur)
                cur = {"first_dt": r["accept_dt"], "first": r["accept_time"],
                       "finish": r["finish_time"], "finish_dt": r["finish_dt"],
                       "parent": cur["members"][0]["ticket_no"] if closed else "",
                       "members": [r]}
        if cur is not None:
            groups.append(cur)

    all_days = []
    for g in groups:
        all_days.append(g["first_dt"].date())
        if g["finish_dt"] is not None:
            all_days.append(g["finish_dt"].date())
        else:
            all_days.append(W.date())
    day_prefix = build_day_prefix(spec, all_days)
    ticket_rows = []
    for g in groups:
        members = g["members"]
        main = members[0]
        best_sat = ""
        best_dt = None
        best_rank = None
        for m in members:
            if m["satisfaction"] is None:
                continue
            rank = (m["accept_time"], m["ticket_no"])
            if best_dt is None or m["cb_dt"] > best_dt or (m["cb_dt"] == best_dt and rank < best_rank):
                best_sat = str(m["satisfaction"])
                best_dt = m["cb_dt"]
                best_rank = rank
        finished = bool(g["finish"])
        end_dt = g["finish_dt"] if finished else W
        used = work_seconds(spec, g["first_dt"], end_dt, day_prefix) // 60
        sla = spec.sla.get(main["std_category"], 0)
        if finished:
            status = "FINISHED_OVERDUE" if used > sla else "FINISHED_OK"
        else:
            status = "OPEN_OVERDUE" if used > sla else "OPEN"
        ticket_rows.append({
            "ticket_no": main["ticket_no"],
            "parent_ticket_no": g["parent"],
            "accept_time": main["accept_time"],
            "std_category": main["std_category"],
            "channel": main["channel"],
            "caller_key": main["caller_key"],
            "dept_accept": main["dept_accept"],
            "dept_current": main["dept_current"],
            "merged_calls": sum(m["calls"] for m in members),
            "merged_from": "|".join(sorted(m["ticket_no"] for m in members)),
            "finish_time": g["finish"],
            "status": status,
            "sla_work_minutes": sla,
            "used_work_minutes": used,
            "satisfaction": best_sat,
            "partition": main["accept_time"][:7],
            "_finished": finished,
        })
    ticket_rows.sort(key=lambda r: (r["accept_time"], r["ticket_no"]))

    def monthly_for(caliber, field):
        agg = {}
        for r in ticket_rows:
            key = (r["partition"], r[field])
            a = agg.setdefault(key, {"tickets": 0, "finished": 0, "overdue": 0, "open": 0,
                                     "calls": 0, "used_sum": 0, "sat_sum": 0, "sat_n": 0})
            a["tickets"] += 1
            if r["_finished"]:
                a["finished"] += 1
                a["used_sum"] += r["used_work_minutes"]
            if r["status"].endswith("OVERDUE"):
                a["overdue"] += 1
            if r["status"].startswith("OPEN"):
                a["open"] += 1
            a["calls"] += r["merged_calls"]
            if r["satisfaction"] != "":
                a["sat_n"] += 1
                a["sat_sum"] += int(r["satisfaction"])
        out = []
        for key in sorted(agg):
            a = agg[key]
            out.append({
                "month": key[0], "caliber": caliber, "dept_id": key[1],
                "tickets": a["tickets"], "finished": a["finished"],
                "overdue": a["overdue"], "open": a["open"], "calls": a["calls"],
                "sla_avg_work_minutes": round1(a["used_sum"], a["finished"]),
                "satisfaction_avg": round1(a["sat_sum"], a["sat_n"]),
                "callback_count": a["sat_n"],
            })
        return out

    monthly_rows = monthly_for("accept", "dept_accept") + monthly_for("current", "dept_current")

    all_rejects = rejects + orphan_rejects
    reason_counts = {}
    for r in all_rejects:
        reason_counts[r["reason_code"]] = reason_counts.get(r["reason_code"], 0) + 1

    prev_state = None
    if resume:
        sp = os.path.join(out_dir, "state.json")
        if os.path.isfile(sp):
            try:
                with open(sp, encoding="utf-8") as fh:
                    prev_state = json.load(fh)
                if not isinstance(prev_state, dict):
                    prev_state = None
            except Exception:
                prev_state = None

    prev_wm_raw = None
    if prev_state is not None:
        prev_wm_raw = prev_state.get("watermark")
        same_wm = (prev_wm_raw == W_text)
        if same_wm:
            prev_watermark = prev_state.get("prev_watermark")
            prev_tickets = prev_state.get("prev_tickets") or []
        else:
            prev_watermark = prev_state.get("watermark")
            prev_tickets = prev_state.get("tickets") or []
    else:
        same_wm = False
        prev_watermark = None
        prev_tickets = []

    late_rows = []
    if late_file is not None and resume and prev_state is not None and prev_wm_raw is not None:
        if same_wm:
            stored = prev_state.get("late_impact")
            if isinstance(stored, list):
                for r in stored:
                    if isinstance(r, dict) and all(c in r for c in LATE_COLS):
                        late_rows.append({c: r[c] for c in LATE_COLS})
        elif prev_watermark is not None:
            prev_ticket_set = set(prev_tickets)
            owner = {}
            part_of = {}
            for r in ticket_rows:
                part_of[r["ticket_no"]] = r["partition"]
                for m in r["merged_from"].split("|"):
                    owner[m] = r["ticket_no"]
            late_base = os.path.basename(late_file)
            cands = [e for e in applied
                     if e["_source"] == late_base and e["event_time"] <= prev_watermark]
            cands.sort(key=lambda e: (e["event_time"], e["event_id"]))
            for e in cands:
                tno = e["ticket_no"]
                own = owner.get(tno)
                t = e["type"]
                if t == "call":
                    if tno in prev_ticket_set:
                        effect = "call_count_changed"
                    elif own is not None and own != tno:
                        effect = "merged_call"
                    else:
                        effect = "new_ticket"
                elif t == "finish":
                    effect = "updated_finish"
                elif t == "callback":
                    effect = "updated_callback"
                else:
                    effect = "no_change"
                part = part_of.get(own, e["event_time"][:7]) if own is not None else e["event_time"][:7]
                late_rows.append({"event_id": e["event_id"], "event_type": t,
                                  "ticket_no": tno, "event_time": e["event_time"],
                                  "partition": part, "effect": effect})

    dq = {
        "watermark": W_text,
        "prev_watermark": prev_watermark,
        "events_total": len(applied) + len(beyond) + dup_count + len(rejects),
        "events_valid": len(deduped),
        "events_duplicate": dup_count,
        "events_beyond_watermark": len(beyond),
        "events_applied": len(applied),
        "rejects_total": len(all_rejects),
        "rejects_by_reason": {k: reason_counts[k] for k in sorted(reason_counts)},
        "tickets": len(ticket_rows),
        "merged_groups": sum(1 for r in ticket_rows if "|" in r["merged_from"]),
        "subtickets": sum(1 for r in ticket_rows if r["parent_ticket_no"] != ""),
        "org_attribution_diff": sum(1 for r in ticket_rows if r["dept_accept"] != r["dept_current"]),
        "partitions": sorted(set(r["partition"] for r in ticket_rows)),
        "late_backfilled": len(late_rows),
    }

    os.makedirs(out_dir, exist_ok=True)

    def csv_bytes(cols, rows):
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        return buf.getvalue().encode("utf-8")

    def write_bytes_atomic(path, data):
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)

    write_bytes_atomic(os.path.join(out_dir, "tickets.csv"), csv_bytes(TICKET_COLS, ticket_rows))
    write_bytes_atomic(os.path.join(out_dir, "dept_monthly.csv"), csv_bytes(MONTHLY_COLS, monthly_rows))
    write_bytes_atomic(os.path.join(out_dir, "rejects.csv"), csv_bytes(REJECT_COLS, all_rejects))
    write_bytes_atomic(os.path.join(out_dir, "side_output.csv"), csv_bytes(SIDE_COLS,
                       [{"event_id": e["event_id"], "event_type": e["type"],
                         "ticket_no": e["ticket_no"], "event_time": e["event_time"],
                         "ingest_time": e["ingest_time"]} for e in beyond]))
    write_bytes_atomic(os.path.join(out_dir, "late_impact.csv"), csv_bytes(LATE_COLS, late_rows))
    write_bytes_atomic(os.path.join(out_dir, "dq_report.json"),
                       (json.dumps(dq, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    part_dir = os.path.join(out_dir, "partitions")
    by_month = {}
    for r in ticket_rows:
        by_month.setdefault(r["partition"], []).append(r)
    months = sorted(by_month)
    prev_parts = {}
    if resume and prev_state is not None and isinstance(prev_state.get("partitions"), dict):
        prev_parts = prev_state["partitions"]
    if not resume:
        if os.path.isdir(part_dir):
            shutil.rmtree(part_dir)
        os.makedirs(part_dir, exist_ok=True)
    else:
        os.makedirs(part_dir, exist_ok=True)
        for old_month in list(prev_parts):
            if old_month not in by_month:
                old_path = os.path.join(part_dir, old_month, "tickets.csv")
                if os.path.isfile(old_path):
                    os.remove(old_path)
                old_dir = os.path.join(part_dir, old_month)
                if os.path.isdir(old_dir):
                    try:
                        os.rmdir(old_dir)
                    except OSError:
                        pass
    part_shas = {}
    for m in months:
        content = csv_bytes(TICKET_COLS, by_month[m])
        sha = hashlib.sha256(content).hexdigest()
        part_shas[m] = sha
        mdir = os.path.join(part_dir, m)
        os.makedirs(mdir, exist_ok=True)
        fpath = os.path.join(mdir, "tickets.csv")
        tmp = fpath + ".tmp"
        if resume and prev_state is not None and prev_parts.get(m) == sha and os.path.isfile(fpath):
            if os.path.exists(tmp):
                os.remove(tmp)
            continue
        write_bytes_atomic(fpath, content)

    state = {
        "watermark": W_text,
        "prev_watermark": prev_watermark,
        "prev_tickets": list(prev_tickets),
        "partitions": part_shas,
        "tickets": sorted(r["ticket_no"] for r in ticket_rows),
        "counts": dq,
        "late_impact": late_rows,
    }
    write_bytes_atomic(os.path.join(out_dir, "state.json"),
                       (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    return {"tickets": len(ticket_rows), "partitions": len(months),
            "rejects": len(all_rejects), "beyond": len(beyond), "late": len(late_rows)}
