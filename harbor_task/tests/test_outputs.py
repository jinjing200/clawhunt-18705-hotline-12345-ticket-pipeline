#!/usr/bin/env python3
"""Verifier for problem 18705: 「12345」便民热线工单主题库增量管道.

Runs the solver CLI (python3 -m pipeline.cli run ...) on
  * edge_case   - visible boundary dataset (every rule has a minimal example)
  * dev_case    - visible development dataset (~2.3k events)
  * hidden_case - held-out dataset (~77k events / 20.4k tickets)
  * edge_case two-round incremental run with --late-arrival + --resume
  * repeat runs for determinism / resume idempotence
and compares every output against expected JSON produced by the independent
oracle in fixtures/reference.py.

Each check prints:  CHECK|<id>|<group>|PASS/FAIL|<name>|<detail>
Last line:          SUMMARY|total=N|passed=N|failed=N
Exit code 0 only if every check passes.  Stdlib only (python3.9+).
"""
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.environ.get("APP_DIR") or "/app"
FIXTURES = os.environ.get("FIXTURES_DIR") or os.path.join(HERE, "fixtures")
PYTHON = os.environ.get("PYTHON") or sys.executable

TICKET_COLS = ["ticket_no", "parent_ticket_no", "accept_time", "std_category", "channel", "caller_key",
               "dept_accept", "dept_current", "merged_calls", "merged_from", "finish_time", "status",
               "sla_work_minutes", "used_work_minutes", "satisfaction", "partition"]
MONTHLY_COLS = ["month", "caliber", "dept_id", "tickets", "finished", "overdue", "open", "calls",
                "sla_avg_work_minutes", "satisfaction_avg", "callback_count"]
LATE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "partition", "effect"]
REJ_COLS = ["source", "line", "event_id", "ticket_no", "reason_code", "detail"]
SIDE_COLS = ["event_id", "event_type", "ticket_no", "event_time", "ingest_time"]
REASONS = set(["E_PARSE", "E_TYPE", "E_FIELD", "E_TIME", "E_DEPT", "E_CATEGORY", "E_ORPHAN"])
STATUSES = set(["FINISHED_OK", "FINISHED_OVERDUE", "OPEN", "OPEN_OVERDUE"])
CSV_FILES = ["tickets.csv", "dept_monthly.csv", "late_impact.csv", "rejects.csv", "side_output.csv"]

_checks = []
_tmp = []


def ck(cid, group, name, cond, detail=""):
    ok = bool(cond)
    _checks.append((cid, group, ok))
    sys.stdout.write("CHECK|%s|%s|%s|%s|%s\n" % (cid, group, "PASS" if ok else "FAIL", name,
                                                str(detail).replace("\n", " ")[:300]))
    sys.stdout.flush()
    return ok


def copy_input(src, dest):
    """把输入集 stage 到随机临时目录：只拷输入（spec/events/late），不拷 expected/（skip）。"""
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("expected"))
    return dest


def tmpdir(tag):
    d = tempfile.mkdtemp(prefix="hot18705_%s_" % tag)
    _tmp.append(d)
    return d


def child_env():
    env = dict(os.environ)
    for key in ("FIXTURES_DIR", "VERIFIER_LOG_DIR"):
        env.pop(key, None)
    return env


def run_cli(input_dir, out_dir, watermark, extra=(), timeout=300):
    cmd = [PYTHON, "-m", "pipeline.cli", "run", "--input", input_dir, "--out", out_dir,
           "--watermark", watermark] + list(extra)
    t0 = time.time()
    p = subprocess.run(cmd, cwd=APP_DIR, env=child_env(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)
    return {"rc": p.returncode, "out": p.stdout, "err": p.stderr, "secs": time.time() - t0}


def raw_bytes(out_dir, rel):
    path = os.path.join(out_dir, rel)
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def sha256_file(path):
    if not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_table(out_dir, rel):
    """返回 (header, rows)；缺文件返回 (None, None)。"""
    path = os.path.join(out_dir, rel)
    if not os.path.isfile(path):
        return None, None
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return [], []
    return rows[0], rows[1:]


def read_json(out_dir, rel):
    path = os.path.join(out_dir, rel)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def norm(v):
    return "" if v is None else str(v)


def exp_rows(items, cols):
    return [[norm(x.get(c)) for c in cols] for x in items]


def first_diff(got, want):
    if got == want:
        return ""
    if len(got) != len(want):
        for i in range(min(len(got), len(want))):
            if got[i] != want[i]:
                return "rows=%d want=%d first diff at %d: %s || %s" % (len(got), len(want), i,
                                                                       got[i], want[i])
        return "rows=%d want=%d" % (len(got), len(want))
    for i in range(len(got)):
        if got[i] != want[i]:
            return "row %d: %s || %s" % (i, got[i], want[i])
    return ""


def table_eq(cid, group, name, out_dir, rel, cols, items):
    hdr, rows = read_table(out_dir, rel)
    want = exp_rows(items, cols)
    if hdr is None:
        return ck(cid, group, name, False, "missing " + rel)
    if hdr != cols:
        return ck(cid, group, name, False, "header=%s" % hdr)
    return ck(cid, group, name, rows == want, first_diff(rows, want))


def by_ticket(out_dir):
    hdr, rows = read_table(out_dir, "tickets.csv")
    if hdr is None:
        return {}
    out = {}
    for r in rows:
        d = dict(zip(hdr, r))
        if "ticket_no" not in d:
            continue
        out[d["ticket_no"]] = d
    return out


def monthly_index(out_dir):
    hdr, rows = read_table(out_dir, "dept_monthly.csv")
    if hdr is None:
        return {}
    out = {}
    for r in rows:
        d = dict(zip(hdr, r))
        if not all(k in d for k in ("month", "caliber", "dept_id")):
            continue
        out[(d["month"], d["caliber"], d["dept_id"])] = d
    return out


def output_hashes(out_dir):
    """5 个顶层 CSV + 两个 JSON + 全部分区文件 → {相对路径: sha256}。"""
    res = {}
    for name in CSV_FILES:
        res[name] = sha256_file(os.path.join(out_dir, name))
    for name in ("dq_report.json", "state.json"):
        res[name] = sha256_file(os.path.join(out_dir, name))
    pdir = os.path.join(out_dir, "partitions")
    if os.path.isdir(pdir):
        for root, _dirs, files in os.walk(pdir):
            for f in sorted(files):
                p = os.path.join(root, f)
                res[os.path.relpath(p, out_dir)] = sha256_file(p)
    return res


def main():
    global in_edge, in_dev, in_hid, W_edge, W_edge2, W_dev, W_hid, late_file
    meta_edge = json.load(open(os.path.join(FIXTURES, "edge_case", "expected", "meta.json"), encoding="utf-8"))
    meta_dev = json.load(open(os.path.join(FIXTURES, "dev_case", "expected", "meta.json"), encoding="utf-8"))
    meta_hid = json.load(open(os.path.join(FIXTURES, "hidden_case", "expected", "meta.json"), encoding="utf-8"))
    W_edge, W_dev, W_hid = meta_edge["watermark"], meta_dev["watermark"], meta_hid["watermark"]
    W_edge2 = meta_edge["second_watermark"]
    exp_edge = json.load(open(os.path.join(FIXTURES, "edge_case", "expected", "summary.json"), encoding="utf-8"))
    exp_late = json.load(open(os.path.join(FIXTURES, "edge_case", "expected", "summary_late.json"), encoding="utf-8"))
    exp_dev = json.load(open(os.path.join(FIXTURES, "dev_case", "expected", "summary.json"), encoding="utf-8"))
    exp_hid = json.load(open(os.path.join(FIXTURES, "hidden_case", "expected", "summary.json"), encoding="utf-8"))

    work = tmpdir("work")
    in_edge = copy_input(os.path.join(FIXTURES, "edge_case"), os.path.join(work, "in_edge"))
    in_dev = copy_input(os.path.join(FIXTURES, "dev_case"), os.path.join(work, "in_dev"))
    in_hid = copy_input(os.path.join(FIXTURES, "hidden_case"), os.path.join(work, "in_hid"))
    late_file = os.path.join(in_edge, meta_edge["late_file"])
    out_edge = os.path.join(work, "out_edge")
    out_dev = os.path.join(work, "out_dev")
    out_hid = os.path.join(work, "out_hid")

    # ------------------------------------------------------------ S 契约
    r_edge = run_cli(in_edge, out_edge, W_edge)
    r_dev = run_cli(in_dev, out_dev, W_dev)
    r_hid = run_cli(in_hid, out_hid, W_hid, timeout=600)
    ck("S01", "S_contract", "CLI 退出码 0（edge/dev/hidden）",
       r_edge["rc"] == 0 and r_dev["rc"] == 0 and r_hid["rc"] == 0,
       "rc=%s/%s/%s err=%s" % (r_edge["rc"], r_dev["rc"], r_hid["rc"], (r_edge["err"] or r_dev["err"] or r_hid["err"])[-160:]))

    for cid, rel, cols, tag in (
            ("S02", "tickets.csv", TICKET_COLS, "tickets"),
            ("S03", "dept_monthly.csv", MONTHLY_COLS, "monthly"),
            ("S04", "rejects.csv", REJ_COLS, "rejects"),
            ("S05", "side_output.csv", SIDE_COLS, "side"),
            ("S06", "late_impact.csv", LATE_COLS, "late")):
        hdr, _rows = read_table(out_edge, rel)
        ck(cid, "S_contract", "%s 表头与列序（edge）" % rel, hdr == cols, "header=%s" % (hdr,))

    need = ["tickets.csv", "dept_monthly.csv", "late_impact.csv", "rejects.csv", "side_output.csv",
            "dq_report.json", "state.json"]
    missing = [n for n in need if not os.path.isfile(os.path.join(out_edge, n))]
    ck("S07", "S_contract", "8 类产物齐全（edge）", not missing and os.path.isdir(os.path.join(out_edge, "partitions")),
       "missing=%s" % missing)

    dq_edge = read_json(out_edge, "dq_report.json") or {}
    st_edge = read_json(out_edge, "state.json") or {}
    dq_keys = ["watermark", "prev_watermark", "events_total", "events_valid", "events_duplicate",
               "events_beyond_watermark", "events_applied", "rejects_total", "rejects_by_reason", "tickets",
               "merged_groups", "subtickets", "org_attribution_diff", "partitions", "late_backfilled"]
    ck("S08", "S_contract", "dq_report.json 键齐全且水位线原样回显",
       all(k in dq_edge for k in dq_keys) and dq_edge.get("watermark") == W_edge,
       "missing=%s wm=%s" % ([k for k in dq_keys if k not in dq_edge], dq_edge.get("watermark")))
    st_keys = ["watermark", "prev_watermark", "prev_tickets", "partitions", "tickets", "counts"]
    ck("S09", "S_contract", "state.json 键齐全",
       all(k in st_edge for k in st_keys) and isinstance(st_edge.get("tickets"), list),
       "missing=%s" % [k for k in st_keys if k not in st_edge])

    out_bad = os.path.join(work, "out_badwm")
    r_bad = run_cli(in_edge, out_bad, "2026-10-31 23:59:59")
    ck("S10", "S_contract", "水位线非法 → 退出码 2 且不写产物",
       r_bad["rc"] == 2 and not os.path.isfile(os.path.join(out_bad, "tickets.csv")),
       "rc=%s files=%s" % (r_bad["rc"], os.listdir(out_bad) if os.path.isdir(out_bad) else []))

    bad_spec = os.path.join(work, "in_nospec")
    shutil.copytree(in_edge, bad_spec)
    os.remove(os.path.join(bad_spec, "spec", "sla.csv"))
    r_badspec = run_cli(bad_spec, os.path.join(work, "out_badspec"), W_edge)
    ck("S11", "S_contract", "缺必需 spec 文件 → 退出码 2",
       r_badspec["rc"] == 2, "rc=%s" % r_badspec["rc"])

    crlf = []
    for name in CSV_FILES:
        b = raw_bytes(out_edge, name)
        if b is None or b"\r" in b or b.startswith(b"\xef\xbb\xbf"):
            crlf.append(name)
    ck("S12", "S_contract", "CSV 无 BOM、LF 换行", not crlf, "bad=%s" % crlf)

    # ------------------------------------------------------------ F 功能
    table_eq("F01", "F_feature", "edge tickets.csv 逐单元格 == 预言机", out_edge, "tickets.csv", TICKET_COLS, exp_edge["tickets"])
    table_eq("F02", "F_feature", "dev tickets.csv 逐单元格 == 预言机", out_dev, "tickets.csv", TICKET_COLS, exp_dev["tickets"])
    table_eq("F03", "F_feature", "hidden tickets.csv 逐单元格 == 预言机", out_hid, "tickets.csv", TICKET_COLS, exp_hid["tickets"])
    table_eq("F04", "F_feature", "edge dept_monthly.csv == 预言机", out_edge, "dept_monthly.csv", MONTHLY_COLS, exp_edge["dept_monthly"])
    table_eq("F05", "F_feature", "dev dept_monthly.csv == 预言机", out_dev, "dept_monthly.csv", MONTHLY_COLS, exp_dev["dept_monthly"])
    table_eq("F06", "F_feature", "hidden dept_monthly.csv == 预言机", out_hid, "dept_monthly.csv", MONTHLY_COLS, exp_hid["dept_monthly"])

    te = by_ticket(out_edge)

    def tget(tno, col, default=None):
        return te.get(tno, {}).get(col, default)

    ck("F07", "F_feature", "24h 内同呼叫者同类目合并（T1001←T1002），merged_calls 累加 3",
       tget("T1001", "merged_from") == "T1001|T1002" and tget("T1001", "merged_calls") == "3"
       and "T1002" not in te,
       "merged_from=%s calls=%s T1002_in=%s" % (tget("T1001", "merged_from"), tget("T1001", "merged_calls"), "T1002" in te))
    ck("F08", "F_feature", "合并组取最晚办结、最晚回访（T1001 finish 08-04T11:00 sat 4）",
       tget("T1001", "finish_time") == "2026-08-04T11:00:00" and tget("T1001", "satisfaction") == "4",
       "finish=%s sat=%s" % (tget("T1001", "finish_time"), tget("T1001", "satisfaction")))
    ck("F09", "F_feature", "合并窗口边界：恰好 24h 合并（T1003←T1004），多 1 秒另起且不挂父单（T1005）",
       tget("T1003", "merged_from") == "T1003|T1004" and tget("T1005", "merged_from") == "T1005"
       and tget("T1005", "parent_ticket_no") == "",
       "T1003=%s T1005=%s/%s" % (tget("T1003", "merged_from"), tget("T1005", "merged_from"), tget("T1005", "parent_ticket_no")))
    ck("F10", "F_feature", "办结后再来电 → 子单 parent_ticket_no=T1006",
       tget("T1007", "parent_ticket_no") == "T1006", "parent=%s" % tget("T1007", "parent_ticket_no"))
    ck("F11", "F_feature", "同呼叫者不同标准类目不合并（T1008 市容环境 / T1009 交通出行）",
       tget("T1008", "merged_from") == "T1008" and tget("T1009", "merged_from") == "T1009"
       and tget("T1009", "std_category") == "交通出行" and tget("T1008", "std_category") == "市容环境",
       "T1008=%s T1009=%s" % (tget("T1008", "merged_from"), tget("T1009", "merged_from")))
    ck("F12", "F_feature", "同一工单多通 call 计入 merged_calls（T1010=3，单成员组）",
       tget("T1010", "merged_calls") == "3" and tget("T1010", "merged_from") == "T1010",
       "calls=%s from=%s" % (tget("T1010", "merged_calls"), tget("T1010", "merged_from")))
    ck("F13", "F_feature", "回访取最晚一条（T1010 sat 5 覆盖 3）",
       tget("T1010", "satisfaction") == "5", "sat=%s" % tget("T1010", "satisfaction"))
    ck("F14", "F_feature", "办结取最早一条（T1011 finish 08-13T17:00）",
       tget("T1011", "finish_time") == "2026-08-13T17:00:00", "finish=%s" % tget("T1011", "finish_time"))
    ck("F15", "F_feature", "扣午休：11:00→14:30 = 120 工作分钟",
       tget("T1012", "used_work_minutes") == "120" and tget("T1012", "status") == "FINISHED_OK",
       "used=%s status=%s" % (tget("T1012", "used_work_minutes"), tget("T1012", "status")))
    ck("F16", "F_feature", "扣周末：周五17:00→周一09:30 = 90",
       tget("T1013", "used_work_minutes") == "90", "used=%s" % tget("T1013", "used_work_minutes"))
    ck("F17", "F_feature", "扣国庆假期（calendar）：09-30T17:00→10-08T09:00 = 60",
       tget("T1014", "used_work_minutes") == "60", "used=%s" % tget("T1014", "used_work_minutes"))
    ck("F18", "F_feature", "认调休上班（周六 10-10 工作）：T1015 = 120",
       tget("T1015", "used_work_minutes") == "120", "used=%s" % tget("T1015", "used_work_minutes"))
    ck("F19", "F_feature", "SLA 边界：恰好用满 960 = FINISHED_OK；961 = FINISHED_OVERDUE",
       tget("T1016", "used_work_minutes") == "960" and tget("T1016", "status") == "FINISHED_OK"
       and tget("T1017", "used_work_minutes") == "961" and tget("T1017", "status") == "FINISHED_OVERDUE",
       "T1016=%s/%s T1017=%s/%s" % (tget("T1016", "used_work_minutes"), tget("T1016", "status"),
                                    tget("T1017", "used_work_minutes"), tget("T1017", "status")))
    ck("F20", "F_feature", "未办结但未超期：T1018 = OPEN / 90 分钟（算到水位线）",
       tget("T1018", "status") == "OPEN" and tget("T1018", "used_work_minutes") == "90",
       "status=%s used=%s" % (tget("T1018", "status"), tget("T1018", "used_work_minutes")))
    ck("F21", "F_feature", "未办结且超期：T1003 = OPEN_OVERDUE",
       tget("T1003", "status") == "OPEN_OVERDUE", "status=%s" % tget("T1003", "status"))

    mi = monthly_index(out_edge)
    m_row = mi.get(("2026-10", "accept", "D18"), {})
    ck("F22", "F_feature", "SLA 均值 ROUND_HALF_UP：(1+0+0+0)/4 = 0.25 → 0.3；满意度 4.5",
       m_row.get("sla_avg_work_minutes") == "0.3" and m_row.get("satisfaction_avg") == "4.5"
       and m_row.get("callback_count") == "2",
       "row=%s" % m_row)
    blank_rows = [k for k, v in mi.items() if v["finished"] == "0"]
    ck("F23", "F_feature", "无已办结工单的分组 sla_avg 为空串（且确实存在这样的分组）",
       bool(blank_rows) and all(mi[k]["sla_avg_work_minutes"] == "" and mi[k]["sla_avg_work_minutes"] != "0" for k in blank_rows),
       "groups=%d sample=%s" % (len(blank_rows), blank_rows[:2]))
    ck("F24", "F_feature", "源类目映射标准类目（l_social→劳动就业、h_rent→住房保障）",
       tget("T1026", "std_category") == "劳动就业" and tget("T1024", "std_category") == "住房保障",
       "T1026=%s T1024=%s" % (tget("T1026", "std_category"), tget("T1024", "std_category")))
    ck("F25", "F_feature", "合并组 channel/caller_key 取主单（T1001 phone，不取 T1002 的 app）",
       tget("T1001", "channel") == "phone" and tget("T1001", "caller_key") == "K1",
       "channel=%s caller=%s" % (tget("T1001", "channel"), tget("T1001", "caller_key")))
    bad_status = []
    for d in (out_edge, out_dev, out_hid):
        hdr_s, rows_s = read_table(d, "tickets.csv")
        idx = hdr_s.index("status") if hdr_s and "status" in hdr_s else -1
        bad_status += [r[idx] for r in (rows_s or []) if idx >= 0 and r[idx] not in STATUSES]
    ck("F26", "F_feature", "status 取值 ⊆ 4 个枚举（三套数据）", not bad_status, "bad=%s" % sorted(set(bad_status))[:6])
    ck("F27", "F_feature", "sla_work_minutes 取自 sla.csv（T1011 劳动就业=4320）",
       tget("T1011", "sla_work_minutes") == "4320", "sla=%s" % tget("T1011", "sla_work_minutes"))

    # ------------------------------------------------------- W 水位线 / 迟到
    table_eq("W01", "W_watermark", "edge side_output.csv == 预言机（4 条越线事件）", out_edge, "side_output.csv", SIDE_COLS, exp_edge["side_output"])
    table_eq("W02", "W_watermark", "dev side_output.csv == 预言机", out_dev, "side_output.csv", SIDE_COLS, exp_dev["side_output"])
    table_eq("W03", "W_watermark", "hidden side_output.csv == 预言机（696 条）", out_hid, "side_output.csv", SIDE_COLS, exp_hid["side_output"])
    ck("W04", "W_watermark", "越线事件不产出工单：T1034/T1035 不在 edge 工单表",
       "T1034" not in te and "T1035" not in te, "T1034_in=%s T1035_in=%s" % ("T1034" in te, "T1035" in te))
    ck("W05", "W_watermark", "越线新工单未出现且越线办结未生效（T1018 首轮 OPEN、无 finish_time）",
       "T1034" not in te and "T1035" not in te and tget("T1018", "finish_time") == "",
       "T1034_in=%s T1035_in=%s T1018_finish=%r" % ("T1034" in te, "T1035" in te, tget("T1018", "finish_time")))

    out_r = os.path.join(work, "out_round1")
    r1 = run_cli(in_edge, out_r, W_edge)
    part10 = os.path.join(out_r, "partitions", "2026-10", "tickets.csv")
    sha_before = output_hashes(out_r)
    r2 = run_cli(in_edge, out_r, W_edge2, extra=["--late-arrival", late_file, "--resume"])
    # 第二轮之后（第三轮 --resume 同参重跑之前）取分区文件的 inode/mtime
    st10_before = os.stat(part10) if os.path.isfile(part10) else None
    ck("W06", "W_watermark", "两轮增量（--late-arrival + --resume）退出码 0", r1["rc"] == 0 and r2["rc"] == 0,
       "rc=%s/%s err=%s" % (r1["rc"], r2["rc"], (r2["err"] or "")[-160:]))
    dq_late = read_json(out_r, "dq_report.json") or {}
    ck("W07", "W_watermark", "迟到回填记 prev_watermark / watermark / late_backfilled=6",
       dq_late.get("prev_watermark") == W_edge and dq_late.get("watermark") == W_edge2
       and dq_late.get("late_backfilled") == 6,
       "prev=%s wm=%s late=%s" % (dq_late.get("prev_watermark"), dq_late.get("watermark"), dq_late.get("late_backfilled")))
    table_eq("W08", "W_watermark", "迟到回填后 tickets.csv == 预言机（与一次性全量重算一致）", out_r, "tickets.csv", TICKET_COLS, exp_late["tickets"])
    table_eq("W09", "W_watermark", "迟到回填后 dept_monthly.csv == 预言机", out_r, "dept_monthly.csv", MONTHLY_COLS, exp_late["dept_monthly"])
    table_eq("W10", "W_watermark", "late_impact.csv 逐行 == 预言机", out_r, "late_impact.csv", LATE_COLS, exp_late["late_impact"])
    hdr, li_rows = read_table(out_r, "late_impact.csv")
    effects = set(r[5] for r in (li_rows or []))
    ck("W11", "W_watermark", "六种 effect 都出现（new_ticket/merged_call/call_count_changed/updated_finish/updated_callback/no_change）",
       effects == set(["new_ticket", "merged_call", "call_count_changed", "updated_finish", "updated_callback", "no_change"]),
       "effects=%s" % sorted(effects))
    table_eq("W12", "W_watermark", "迟到回填后 side_output.csv == 预言机（W2 之后无越线）", out_r, "side_output.csv", SIDE_COLS, exp_late["side_output"])
    return finish(work, out_edge, out_dev, out_hid, out_r, te, exp_edge, exp_dev, exp_hid, exp_late, in_edge, W_edge, in_dev, W_dev,
                  r_edge, r_dev, r_hid, r1, r2, sha_before, st10_before, part10, mi, dq_edge, dq_late)


def finish(work, out_edge, out_dev, out_hid, out_r, te, exp_edge, exp_dev, exp_hid, exp_late, in_edge, W_edge,
           in_dev, W_dev, r_edge, r_dev, r_hid, r1, r2, sha_before, st10_before, part10, mi, dq_edge, dq_late):
    tl = by_ticket(out_r)

    ck("W13", "W_watermark", "迟到回访/办结生效（T1007 finish 08-12T09:00、sat 5、720 分钟）",
       tl.get("T1007", {}).get("finish_time") == "2026-08-12T09:00:00"
       and tl.get("T1007", {}).get("satisfaction") == "5"
       and tl.get("T1007", {}).get("used_work_minutes") == "720",
       "T1007=%s" % tl.get("T1007"))
    ck("W14", "W_watermark", "迟到来电并入既有主单（T1001 merged_from=T1001|T1002|T2002，calls 5）",
       tl.get("T1001", {}).get("merged_from") == "T1001|T1002|T2002"
       and tl.get("T1001", {}).get("merged_calls") == "5",
       "T1001=%s" % tl.get("T1001"))

    # 拒绝清单：source/line/event_id/ticket_no/reason_code 逐行比对，detail 只查非空 ≤120
    def norm_rej(rows):
        out = []
        for r in rows:
            d = dict(zip(REJ_COLS, r))
            out.append([d["source"], d["line"], d["event_id"], d["ticket_no"], d["reason_code"]])
        return out

    for cid, out_dir, exp, label in (("W15", out_edge, exp_edge, "edge"),
                                     ("W16", out_dev, exp_dev, "dev"),
                                     ("W17", out_hid, exp_hid, "hidden")):
        hdr, rows = read_table(out_dir, "rejects.csv")
        got = norm_rej(rows or [])
        want = norm_rej(exp_rows(exp["rejects"], REJ_COLS))
        det_ok = all(r[5].strip() and len(r[5]) <= 120 and "\n" not in r[5] for r in (rows or []))
        ck(cid, "W_watermark", "rejects.csv 逐行 == 预言机（%s，%d 行）+ detail 合规" % (label, len(want)),
           hdr == REJ_COLS and got == want and det_ok,
           first_diff(got, want) or ("header=%s" % (hdr,) if hdr != REJ_COLS else ("detail bad" if not det_ok else "")))

    for cid, out_dir, exp, label in (("W18", out_edge, exp_edge, "edge"),
                                     ("W19", out_dev, exp_dev, "dev"),
                                     ("W20", out_hid, exp_hid, "hidden")):
        dq = read_json(out_dir, "dq_report.json") or {}
        hdr, rows = read_table(out_dir, "rejects.csv")
        codes = set(r[4] for r in (rows or []))
        cnt = {}
        for c in codes:
            cnt[c] = sum(1 for r in (rows or []) if r[4] == c)
        ok = (codes <= REASONS and dq.get("rejects_by_reason") == dict(sorted(cnt.items()))
              and dq.get("rejects_by_reason") == exp["dq_report"]["rejects_by_reason"]
              and dq.get("rejects_total") == len(rows or []))
        ck(cid, "W_watermark", "原因码枚举闭合 + rejects_by_reason 与明细一致（%s）" % label, ok,
           "codes=%s dq=%s want=%s" % (sorted(codes - REASONS), dq.get("rejects_by_reason"),
                                        exp["dq_report"]["rejects_by_reason"]))

    # 孤儿、重复
    hdr, rej_rows = read_table(out_edge, "rejects.csv")
    orph = [r for r in (rej_rows or []) if r[4] == "E_ORPHAN"]
    ck("W21", "W_watermark", "无 call 的 ticket_no 记 E_ORPHAN 且不产出工单（TO1，2 条）",
       len(orph) == 2 and all(r[3] == "TO1" for r in orph) and "TO1" not in te,
       "orphans=%s" % [(r[1], r[3], r[4]) for r in orph])
    ck("W22", "W_watermark", "同 event_id 重复计入 events_duplicate 且不进 rejects；保留 ingest_time 最早那条（T1036 channel=phone）",
       dq_edge.get("events_duplicate") == 1 and te.get("T1036", {}).get("channel") == "phone"
       and not any(r[4] == "E_DUP" for r in (rej_rows or [])),
       "dup=%s T1036=%s" % (dq_edge.get("events_duplicate"), te.get("T1036")))
    dq_dev = read_json(out_dev, "dq_report.json") or {}
    dq_hid = read_json(out_hid, "dq_report.json") or {}
    ck("W23", "W_watermark", "dev/hidden 去重计数 == 预言机",
       dq_dev.get("events_duplicate") == exp_dev["dq_report"]["events_duplicate"]
       and dq_hid.get("events_duplicate") == exp_hid["dq_report"]["events_duplicate"],
       "dev=%s/%s hid=%s/%s" % (dq_dev.get("events_duplicate"), exp_dev["dq_report"]["events_duplicate"],
                                dq_hid.get("events_duplicate"), exp_hid["dq_report"]["events_duplicate"]))
    hdr, li = read_table(out_edge, "late_impact.csv")
    ck("W24", "W_watermark", "首轮无迟到文件：late_impact.csv 只有表头、late_backfilled=0",
       hdr == LATE_COLS and (li == [] or li == []) and dq_edge.get("late_backfilled") == 0,
       "rows=%s late=%s" % (len(li or []), dq_edge.get("late_backfilled")))

    # --------------------------------------------------------- O 组织时点
    ck("O01", "O_org", "改革前受理：dept_accept=D01（受理时点归属），dept_current=D11（当前归属）",
       te.get("T1001", {}).get("dept_accept") == "D01" and te.get("T1001", {}).get("dept_current") == "D11",
       "T1001=%s/%s" % (te.get("T1001", {}).get("dept_accept"), te.get("T1001", {}).get("dept_current")))
    ck("O02", "O_org", "改革后新代码：T1020 两套口径都等于 D12",
       te.get("T1020", {}).get("dept_accept") == "D12" and te.get("T1020", {}).get("dept_current") == "D12",
       "T1020=%s/%s" % (te.get("T1020", {}).get("dept_accept"), te.get("T1020", {}).get("dept_current")))
    ck("O03", "O_org", "current_id 非空即生效：T1015 D17→D16；T1011 D09→D15",
       te.get("T1015", {}).get("dept_accept") == "D17" and te.get("T1015", {}).get("dept_current") == "D16"
       and te.get("T1011", {}).get("dept_accept") == "D09" and te.get("T1011", {}).get("dept_current") == "D15",
       "T1015=%s/%s T1011=%s/%s" % (te.get("T1015", {}).get("dept_accept"), te.get("T1015", {}).get("dept_current"),
                                    te.get("T1011", {}).get("dept_accept"), te.get("T1011", {}).get("dept_current")))
    ck("O04", "O_org", "valid_from 含端点：dept D15 在 2026-09-01T00:00:00 有效（T1021 在表）",
       te.get("T1021", {}).get("dept_accept") == "D15", "T1021=%s" % te.get("T1021"))
    dept_rej = [r for r in (rej_rows or []) if r[4] == "E_DEPT"]
    ck("O05", "O_org", "valid_to 不含端点 + 改革后旧代码失效：E_DEPT 2 条（T1022@D01、T1023@D02）",
       len(dept_rej) == 2 and set(r[3] for r in dept_rej) == set(["T1022", "T1023"])
       and "T1022" not in te and "T1023" not in te,
       "rej=%s" % [(r[1], r[3], r[4]) for r in dept_rej])
    ck("O06", "O_org", "org_attribution_diff == 预言机（edge 10 / dev / hidden）",
       dq_edge.get("org_attribution_diff") == exp_edge["dq_report"]["org_attribution_diff"] == 10
       and dq_dev.get("org_attribution_diff") == exp_dev["dq_report"]["org_attribution_diff"]
       and dq_hid.get("org_attribution_diff") == exp_hid["dq_report"]["org_attribution_diff"],
       "edge=%s dev=%s hid=%s" % (dq_edge.get("org_attribution_diff"), dq_dev.get("org_attribution_diff"),
                                  dq_hid.get("org_attribution_diff")))
    a = mi.get(("2026-08", "accept", "D01"), {})
    c = mi.get(("2026-08", "current", "D11"), {})
    ck("O07", "O_org", "两套口径各落各的部门：2026-08 有 accept/D01 与 current/D11，且 accept/D11、current/D01 都不存在",
       bool(a) and bool(c) and int(a.get("tickets", "0")) > 0
       and ("2026-08", "accept", "D11") not in mi and ("2026-08", "current", "D01") not in mi,
       "accept/D01=%s current/D11=%s extra=%s" % (a.get("tickets"), c.get("tickets"),
                                                  [k for k in mi if k[0] == "2026-08" and k[1] == "current"])[:3])
    hdr, mrows = read_table(out_edge, "dept_monthly.csv")
    acc = sum(int(r[3]) for r in (mrows or []) if len(r) > 3 and r[1] == "accept")
    cur = sum(int(r[3]) for r in (mrows or []) if len(r) > 3 and r[1] == "current")
    ck("O08", "O_org", "两套口径工单总数都等于 tickets.csv 行数",
       acc == cur == len(te) == exp_edge["dq_report"]["tickets"], "accept=%d current=%d tickets=%d" % (acc, cur, len(te)))

    # ------------------------------------------------------ I 幂等 / 增量
    out_d1 = os.path.join(work, "det_edge_1")
    out_d2 = os.path.join(work, "det_edge_2")
    run_cli(in_edge, out_d1, W_edge)
    run_cli(in_edge, out_d2, W_edge)
    h1, h2 = output_hashes(out_d1), output_hashes(out_d2)
    ck("I01", "I_idem", "同输入连跑两次：edge 全部产物 sha256 一致",
       h1 == h2 and len([k for k in h1 if k.startswith("partitions/")]) >= 3,
       "diff=%s" % [k for k in h1 if h1.get(k) != h2.get(k)])
    out_dd1 = os.path.join(work, "det_dev_1")
    out_dd2 = os.path.join(work, "det_dev_2")
    run_cli(in_dev, out_dd1, W_dev)
    run_cli(in_dev, out_dd2, W_dev)
    ck("I02", "I_idem", "同输入连跑两次：dev 全部产物 sha256 一致",
       output_hashes(out_dd1) == output_hashes(out_dd2),
       "diff=%s" % [k for k in output_hashes(out_dd1) if output_hashes(out_dd1).get(k) != output_hashes(out_dd2).get(k)])

    hashes_after_r2 = output_hashes(out_r)
    r3 = run_cli(in_edge, out_r, W_edge2, extra=["--late-arrival", late_file, "--resume"])
    ck("I03", "I_idem", "--resume 同参数重跑：退出码 0 且全部产物逐字节不变",
       r3["rc"] == 0 and output_hashes(out_r) == hashes_after_r2,
       "diff=%s" % [k for k in hashes_after_r2 if hashes_after_r2.get(k) != output_hashes(out_r).get(k)])

    untouched_ok = False
    detail = ""
    if st10_before is not None and os.path.isfile(part10):
        st10_after = os.stat(part10)
        untouched_ok = (st10_before.st_ino == st10_after.st_ino and st10_before.st_mtime_ns == st10_after.st_mtime_ns)
        detail = "ino %s→%s mtime_ns %s→%s" % (st10_before.st_ino, st10_after.st_ino,
                                               st10_before.st_mtime_ns, st10_after.st_mtime_ns)
    else:
        detail = "missing 2026-10 partition"
    ck("I04", "I_idem", "内容未变的月份分区文件在 --resume 时不被重写（2026-10 mtime/inode 不变）",
       untouched_ok, detail)

    st_r = read_json(out_r, "state.json") or {}
    pdir = os.path.join(out_r, "partitions")
    part_ok, part_detail = True, ""
    for month, sha in (st_r.get("partitions") or {}).items():
        got = sha256_file(os.path.join(pdir, month, "tickets.csv"))
        if got != sha:
            part_ok = False
            part_detail = "%s sha %s != state %s" % (month, got[:12], sha[:12])
            break
    ck("I05", "I_idem", "state.partitions 记录的 sha256 与分区文件一致（迟到回填后）",
       part_ok and bool(st_r.get("partitions")), part_detail)

    tmp_left = []
    if os.path.isdir(pdir):
        for root, _dirs, files in os.walk(pdir):
            tmp_left += [f for f in files if f.endswith(".tmp")]
    ck("I06", "I_idem", "分区目录无 .tmp 残留", not tmp_left, "left=%s" % tmp_left)

    ck("I07", "I_idem", "hidden 规模（约 77k 事件）单次运行 < 120 s",
       r_hid["rc"] == 0 and r_hid["secs"] < 120, "secs=%.2f" % r_hid["secs"])

    stale = os.path.join(out_d1, "partitions", "2020-01", "tickets.csv")
    os.makedirs(os.path.dirname(stale), exist_ok=True)
    with open(stale, "w", encoding="utf-8") as fh:
        fh.write("stale\n")
    run_cli(in_edge, out_d1, W_edge)
    ck("I08", "I_idem", "不带 --resume 时 partitions 先清空（旧月份目录被删）",
       not os.path.isfile(stale) and not os.path.isfile(os.path.join(out_d1, "partitions", "2026-11", "tickets.csv")),
       "stale_exists=%s" % os.path.isfile(stale))

    # ------------------------------------------------- A 守恒 / 可解释
    for cid, dq, label in (("A01", dq_edge, "edge"), ("A02", dq_dev, "dev"), ("A03", dq_hid, "hidden")):
        hdr, rej_rows_ = read_table({"edge": out_edge, "dev": out_dev, "hidden": out_hid}[label], "rejects.csv")
        th = read_table({"edge": out_edge, "dev": out_dev, "hidden": out_hid}[label], "tickets.csv")
        orph_n = sum(1 for r in (rej_rows_ or []) if r[4] == "E_ORPHAN")
        ok = (dq.get("events_total") == dq.get("events_valid", 0) + dq.get("events_duplicate", 0)
              + (dq.get("rejects_total", 0) - orph_n)
              and dq.get("events_valid") == dq.get("events_applied", 0) + dq.get("events_beyond_watermark", 0)
              and dq.get("rejects_total") == len(rej_rows_ or [])
              and dq.get("tickets") == len(th[1] or []))
        ck(cid, "A_audit", "事件总账守恒（%s）" % label, ok,
           "total=%s valid=%s dup=%s applied=%s beyond=%s rej=%s orph=%s tickets=%s rows=%s" % (
               dq.get("events_total"), dq.get("events_valid"), dq.get("events_duplicate"),
               dq.get("events_applied"), dq.get("events_beyond_watermark"), dq.get("rejects_total"),
               orph_n, dq.get("tickets"), len(th[1] or [])))

    for cid, out_dir, exp, label in (("A04", out_edge, exp_edge, "edge"), ("A05", out_dev, exp_dev, "dev"),
                                     ("A06", out_hid, exp_hid, "hidden")):
        dq = read_json(out_dir, "dq_report.json") or {}
        ck(cid, "A_audit", "dq_report.json 整体 == 预言机（%s）" % label, dq == exp["dq_report"],
           "; ".join("%s got=%s want=%s" % (k, dq.get(k), exp["dq_report"].get(k))
                     for k in sorted(set(dq) | set(exp["dq_report"])) if dq.get(k) != exp["dq_report"].get(k))[:280])

    for cid, out_dir, exp, label in (("A07", out_edge, exp_edge, "edge"), ("A08", out_dev, exp_dev, "dev"),
                                     ("A09", out_hid, exp_hid, "hidden")):
        st = read_json(out_dir, "state.json") or {}
        ok = (st.get("watermark") == exp["state"]["watermark"] and st.get("tickets") == exp["state"]["tickets"]
              and st.get("partitions") == exp["state"]["partitions"]
              and st.get("counts") == exp["dq_report"])
        ck(cid, "A_audit", "state.json == 预言机（水位线/主单清单/分区 sha256/counts，%s）" % label, ok,
           "wm=%s ntickets=%s nparts=%s" % (st.get("watermark"), len(st.get("tickets") or []),
                                            len(st.get("partitions") or {})))

    for cid, out_dir, label in (("A10", out_edge, "edge"), ("A11", out_dev, "dev")):
        dq = read_json(out_dir, "dq_report.json") or {}
        th = read_table(out_dir, "tickets.csv")
        rows = [dict(zip(th[0], r)) for r in th[1]] if th[0] is not None else []
        mg = sum(1 for r in rows if "|" in r.get("merged_from", ""))
        sub = sum(1 for r in rows if r.get("parent_ticket_no"))
        diff = sum(1 for r in rows if r.get("dept_accept") != r.get("dept_current"))
        ck(cid, "A_audit", "merged_groups / subtickets / org_attribution_diff 可由工单表复算（%s）" % label,
           mg == dq.get("merged_groups") and sub == dq.get("subtickets") and diff == dq.get("org_attribution_diff"),
           "calc=%s/%s/%s dq=%s/%s/%s" % (mg, sub, diff, dq.get("merged_groups"), dq.get("subtickets"),
                                          dq.get("org_attribution_diff")))

    for cid, out_dir, label in (("A12", out_edge, "edge"), ("A13", out_dev, "dev"), ("A14", out_hid, "hidden")):
        th = read_table(out_dir, "tickets.csv")
        rows = [dict(zip(th[0], r)) for r in th[1]] if th[0] is not None else []
        hm = monthly_index(out_dir)
        acc = sum(int(v["tickets"]) for k, v in hm.items() if k[1] == "accept")
        cur = sum(int(v["tickets"]) for k, v in hm.items() if k[1] == "current")
        calls_acc = sum(int(v["calls"]) for k, v in hm.items() if k[1] == "accept")
        calls_t = sum(int(r["merged_calls"]) for r in rows)
        ck(cid, "A_audit", "月报与工单表交叉对平（工单数/来电数，%s）" % label,
           acc == cur == len(rows) and calls_acc == calls_t and len(rows) > 0,
           "acc=%d cur=%d rows=%d calls=%d/%d" % (acc, cur, len(rows), calls_acc, calls_t))

    hdr, mrows_late = read_table(out_r, "dept_monthly.csv")
    ck("A15", "A_audit", "迟到回填后月报仍与工单表对平且行数 == 预言机",
       hdr == MONTHLY_COLS and len(mrows_late or []) == len(exp_late["dept_monthly"])
       and sum(int(r[3]) for r in (mrows_late or []) if len(r) > 3 and r[1] == "accept") == len(tl),
       "rows=%d want=%d" % (len(mrows_late or []), len(exp_late["dept_monthly"])))

    total = len(_checks)
    passed = sum(1 for _c, _g, ok in _checks if ok)
    failed = total - passed
    sys.stdout.write("SUMMARY|total=%d|passed=%d|failed=%d\n" % (total, passed, failed))
    sys.stdout.flush()
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    try:
        code = main()
    finally:
        for d in _tmp:
            shutil.rmtree(d, ignore_errors=True)
    sys.exit(code)
