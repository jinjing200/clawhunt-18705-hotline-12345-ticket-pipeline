#!/usr/bin/env python3
"""18705 夹具生成器：dev_case / edge_case / hidden_case + 独立预言机期望值。

用法：
    python3 gen_fixtures.py            # 生成三套数据并写 expected/summary.json
    python3 gen_fixtures.py --only edge_case

纯标准库（python3.9+），无随机来源以外的外部依赖；随机数种子写死，可逐字节复现。
"""
import argparse
import csv
import json
import os
import random
import shutil
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import reference  # noqa: E402

TS = "%Y-%m-%dT%H:%M:%S"

WORKHOURS = {"start": "08:30", "lunch_start": "12:00", "lunch_end": "13:30", "end": "17:30",
             "merge_window_hours": 24}

# 合成节假日历（示意用，非官方发布）：2026-05-01..05 劳动节、2026-06-19..21 端午、
# 2026-09-25..27 中秋、2026-10-01..07 国庆；调休上班 2026-05-09、2026-09-27? 不, 这里用 2026-10-10。
CAL_OVERRIDE = {
    "2026-05-01": 0, "2026-05-02": 0, "2026-05-03": 0, "2026-05-04": 0, "2026-05-05": 0,
    "2026-05-09": 1,
    "2026-06-19": 0, "2026-06-20": 0, "2026-06-21": 0,
    "2026-09-25": 0, "2026-09-26": 0, "2026-09-27": 0,
    "2026-10-01": 0, "2026-10-02": 0, "2026-10-03": 0, "2026-10-04": 0,
    "2026-10-05": 0, "2026-10-06": 0, "2026-10-07": 0,
    "2026-10-10": 1,
}

SRC_TO_STD = [
    ("s_market", "市容环境"), ("s_waste", "市容环境"),
    ("t_road", "交通出行"), ("t_bus", "交通出行"),
    ("h_rent", "住房保障"), ("h_quality", "住房保障"),
    ("e_med", "教育医疗"), ("e_school", "教育医疗"),
    ("l_wage", "劳动就业"), ("l_social", "劳动就业"),
    ("m_price", "市场监管"), ("m_food", "市场监管"),
]
SLA = {"市容环境": 480, "交通出行": 720, "住房保障": 1440, "教育医疗": 2880,
       "劳动就业": 4320, "市场监管": 960}

# 组织沿革：2026-09-01 机构改革。有效区间左闭右开 [valid_from, valid_to)。
ORG_ROWS = [
    ("D01", "城管市容科", "D11", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D02", "环卫科", "D11", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D03", "交通运输科", "D12", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D04", "公交管理处", "D12", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D05", "住建租赁科", "D13", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D06", "房屋质量科", "D13", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D07", "医保服务科", "D14", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D08", "教育招生科", "D14", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D09", "劳动监察科", "D15", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D10", "社保咨询科", "D15", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D16", "价格监管科", "D16", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D17", "食品安全科", "D17", "2024-01-01T00:00:00", "2026-09-01T00:00:00"),
    ("D18", "值班主任专席", "D18", "2024-01-01T00:00:00", ""),
    ("D11", "城市管理综合服务中心", "", "2026-09-01T00:00:00", ""),
    ("D12", "交通出行服务中心", "", "2026-09-01T00:00:00", ""),
    ("D13", "住房保障服务中心", "", "2026-09-01T00:00:00", ""),
    ("D14", "教育医保服务中心", "", "2026-09-01T00:00:00", ""),
    ("D15", "劳动就业服务中心", "", "2026-09-01T00:00:00", ""),
    ("D16", "价格监管科", "D16", "2026-09-01T00:00:00", ""),
    ("D17", "食品安全监管组", "D16", "2026-09-01T00:00:00", ""),
]
STD_TO_SRC = {}
for _src, _std in SRC_TO_STD:
    STD_TO_SRC.setdefault(_std, []).append(_src)


def dt(text):
    if len(text) == 16:
        text = text + ":00"
    return datetime.strptime(text, TS)


def fmt(d):
    return d.strftime(TS)


# ------------------------------------------------------------------ spec files
def write_spec(root):
    spec = os.path.join(root, "spec")
    os.makedirs(spec, exist_ok=True)
    with open(os.path.join(spec, "workhours.json"), "w", encoding="utf-8") as fh:
        json.dump(WORKHOURS, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    with open(os.path.join(spec, "calendar.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["date", "is_workday", "note"])
        for day in sorted(CAL_OVERRIDE):
            note = "holiday" if CAL_OVERRIDE[day] == 0 else "makeup_workday"
            w.writerow([day, CAL_OVERRIDE[day], note])
    with open(os.path.join(spec, "category_map.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["src_category", "std_category"])
        for src, std in SRC_TO_STD:
            w.writerow([src, std])
    with open(os.path.join(spec, "sla.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["std_category", "sla_work_minutes"])
        for std in sorted(SLA):
            w.writerow([std, SLA[std]])
    with open(os.path.join(spec, "org.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["dept_id", "dept_name", "current_id", "valid_from", "valid_to"])
        for row in ORG_ROWS:
            w.writerow(row)


# -------------------------------------------------------------- edge dataset
def ev(eid, tno, etype, etime, ing=None, **kw):
    d = {"event_id": eid, "ticket_no": tno, "type": etype, "event_time": etime,
         "ingest_time": ing or fmt(dt(etime) + timedelta(minutes=7))}
    d.update(kw)
    return d


def call(eid, tno, etime, caller, src, dept, channel="phone", ing=None):
    return ev(eid, tno, "call", etime, ing, caller_key=caller, channel=channel,
              src_category=src, dept_id=dept)


def finish(eid, tno, etime, dept, result="RESOLVED", ing=None):
    return ev(eid, tno, "finish", etime, ing, dept_id=dept, result_code=result)


def handle(eid, tno, etime, dept, operator="OP1", ing=None):
    return ev(eid, tno, "handle", etime, ing, dept_id=dept, operator=operator)


def transfer(eid, tno, etime, dept, frm, ing=None):
    return ev(eid, tno, "transfer", etime, ing, dept_id=dept, from_dept=frm)


def callback(eid, tno, etime, sat, ing=None):
    return ev(eid, tno, "callback", etime, ing, satisfaction=sat)


EDGE_WATERMARK = "2026-10-31T23:59:59"
EDGE_W2 = "2026-11-30T23:59:59"

EDGE_LATE_FILE = "late_round2.jsonl"

EDGE_EVENTS_A = [
    # --- R1 合并（24h 内、主单未办结）：T1001 + T1002，办结取较晚者
    call("E0001", "T1001", "2026-08-03T09:00:00", "K1", "s_market", "D01"),
    handle("E0002", "T1001", "2026-08-03T09:20:00", "D01"),
    call("E0003", "T1002", "2026-08-03T15:00:00", "K1", "s_waste", "D01", channel="app"),
    call("E0004", "T1002", "2026-08-03T15:10:00", "K1", "s_waste", "D01", channel="app"),
    callback("E0005", "T1001", "2026-08-04T09:00:00", 2),
    finish("E0006", "T1001", "2026-08-04T10:00:00", "D01"),
    finish("E0007", "T1002", "2026-08-04T11:00:00", "D01"),
    callback("E0008", "T1002", "2026-08-05T09:00:00", 4),
    # --- R2 合并窗口边界：恰好 24h 合并；多 1 秒不合并且无父单
    call("E0011", "T1003", "2026-08-05T09:00:00", "K2", "s_market", "D01"),
    call("E0012", "T1004", "2026-08-06T09:00:00", "K2", "s_market", "D01"),
    call("E0013", "T1005", "2026-08-06T09:00:01", "K2", "s_market", "D01"),
    # --- R3 办结后再来电 → 子单
    call("E0021", "T1006", "2026-08-10T09:00:00", "K3", "s_market", "D01"),
    finish("E0022", "T1006", "2026-08-10T12:00:00", "D01"),
    call("E0023", "T1007", "2026-08-10T13:00:00", "K3", "s_market", "D01"),
    handle("E0024", "T1007", "2026-08-11T09:00:00", "D01"),
    # --- R4 同呼叫者不同标准类目 / 不同呼叫者同类目 → 不合并
    call("E0031", "T1008", "2026-08-11T09:00:00", "K4", "s_waste", "D02"),
    call("E0032", "T1009", "2026-08-11T10:00:00", "K4", "t_road", "D03"),
    call("E0033", "T1010", "2026-08-12T09:00:00", "K5", "s_market", "D01"),
    call("E0034", "T1010", "2026-08-12T09:15:00", "K5", "s_market", "D01"),
    call("E0035", "T1010", "2026-08-12T10:00:00", "K5", "s_market", "D01"),
    callback("E0036", "T1010", "2026-08-13T10:00:00", 3),
    callback("E0037", "T1010", "2026-08-14T10:00:00", 5),
    # --- R7 多次办结取最早
    call("E0041", "T1011", "2026-08-13T09:00:00", "K6", "l_wage", "D09"),
    finish("E0042", "T1011", "2026-08-14T09:00:00", "D09"),
    finish("E0043", "T1011", "2026-08-13T17:00:00", "D09"),
    # --- R8 午休扣减：11:00→14:30 = 60 + 60 = 120
    call("E0051", "T1012", "2026-08-17T11:00:00", "K8", "m_price", "D16"),
    finish("E0052", "T1012", "2026-08-17T14:30:00", "D16"),
    # --- R9 跨周末：周五 17:00 → 周一 09:30 = 30 + 60 = 90
    call("E0053", "T1013", "2026-08-21T17:00:00", "K9", "m_price", "D16"),
    finish("E0054", "T1013", "2026-08-24T09:30:00", "D16"),
    # --- R10 国庆假期：09-30 17:00 → 10-08 09:00 = 30 + 30 = 60
    call("E0055", "T1014", "2026-09-30T17:00:00", "K10", "m_price", "D16"),
    finish("E0056", "T1014", "2026-10-08T09:00:00", "D16"),
    # --- R11 调休上班（周六 10-10 是工作日）：120
    call("E0057", "T1015", "2026-10-09T17:00:00", "K11", "m_food", "D17"),
    finish("E0058", "T1015", "2026-10-10T10:00:00", "D17"),
    # --- R12 恰好用满 SLA（960）→ FINISHED_OK；R13 多 1 分钟 → FINISHED_OVERDUE
    call("E0061", "T1016", "2026-08-25T09:00:00", "K12", "m_price", "D16"),
    finish("E0062", "T1016", "2026-08-27T10:00:00", "D16"),
    call("E0063", "T1017", "2026-08-25T09:00:00", "K13", "m_price", "D16"),
    finish("E0064", "T1017", "2026-08-27T10:01:00", "D16"),
    # --- R14 未办结：10-30 16:00 受理，水位线时只过了 90 工作分钟 → OPEN
    call("E0065", "T1018", "2026-10-30T16:00:00", "K14", "m_price", "D16"),
    # --- R17/R18 拆分后新部门；边界 2026-09-01T00:00:00 起有效
    call("E0071", "T1020", "2026-09-02T09:00:00", "K15", "t_bus", "D12"),
    call("E0072", "T1021", "2026-09-01T00:00:00", "K16", "l_wage", "D15"),
    # --- R19/R20 旧部门在拆分时点之后 → E_DEPT
    call("E0073", "T1022", "2026-09-01T00:00:00", "K17", "s_market", "D01"),
    call("E0074", "T1023", "2026-09-15T10:00:00", "K18", "s_waste", "D02"),
    # --- 其它正常单：住房保障、教育医疗、就业、市容（新部门）
    call("E0081", "T1024", "2026-09-03T10:00:00", "K19", "h_rent", "D13"),
    finish("E0082", "T1024", "2026-09-04T15:30:00", "D13"),
    call("E0083", "T1025", "2026-09-07T09:10:00", "K20", "e_med", "D14", channel="web"),
    callback("E0084", "T1025", "2026-09-08T10:00:00", 1),
    call("E0085", "T1026", "2026-09-08T11:00:00", "K21", "l_social", "D15", channel="visit"),
    finish("E0086", "T1026", "2026-09-09T09:00:00", "D15", result="TRANSFERRED"),
    call("E0087", "T1027", "2026-09-09T09:00:00", "K22", "s_market", "D11"),
    transfer("E0088", "T1027", "2026-09-09T10:00:00", "D11", "D18"),
    handle("E0089", "T1027", "2026-09-09T11:00:00", "D11", operator="OP7"),
    # --- R15 舍入：D18 专席 4 单办结，used = 1, 0, 0, 0 → 0.25 → 0.3（half-up）
    call("E0101", "T1030", "2026-10-12T09:00:00", "K30", "s_market", "D18"),
    finish("E0102", "T1030", "2026-10-12T09:01:00", "D18"),
    call("E0103", "T1031", "2026-10-12T12:10:00", "K31", "s_market", "D18"),
    finish("E0104", "T1031", "2026-10-12T12:50:00", "D18"),
    call("E0105", "T1032", "2026-10-13T12:10:00", "K32", "s_market", "D18"),
    finish("E0106", "T1032", "2026-10-13T12:55:00", "D18"),
    call("E0107", "T1033", "2026-10-14T12:10:00", "K33", "s_market", "D18"),
    finish("E0108", "T1033", "2026-10-14T12:40:00", "D18"),
    callback("E0109", "T1030", "2026-10-13T09:00:00", 5),
    callback("E0110", "T1031", "2026-10-13T09:00:00", 4),
    # --- 某月某部门全为未办结：sla_avg 空串（D18 在 2026-08 无单，改在 2026-11 放一单）
    call("E0111", "T1034", "2026-11-02T09:00:00", "K34", "s_market", "D11"),
    # --- R33 既有未办结单的办结事件越过水位线 → 进 side_output，工单仍 OPEN
    finish("E0112", "T1018", "2026-11-02T09:00:00", "D16"),
    # --- 超过水位线的新工单
    call("E0113", "T1035", "2026-11-03T09:00:00", "K35", "m_price", "D16"),
    finish("E0114", "T1035", "2026-11-03T10:00:00", "D16"),
    # --- R31 重复 event_id：先写晚到的那份，再写早到的那份（保留 ingest_time 更早的）
    call("E0120", "T1036", "2026-09-10T09:00:00", "K36", "s_market", "D11", channel="web", ing="2026-09-12T09:00:00"),
    call("E0120", "T1036", "2026-09-10T09:00:00", "K36", "s_market", "D11", ing="2026-09-10T09:05:00"),
    handle("E0121", "T1036", "2026-09-10T10:00:00", "D11"),
    # --- R26/R27/R28/R29/R24/R25 字段与时间类拒绝
    ev("E0131", "T1037", "callback", "2026-09-11T09:00:00", satisfaction=6),
    ev("E0132", "T1037", "callback", "2026-09-11T09:30:00", satisfaction="abc"),
    ev("E0133", "T1037", "transfer", "2026-09-11T10:00:00", dept_id="D11"),
    ev("E0134", "T1037", "handle", "2026-09-11 11:00:00", "2026-09-11T11:07:00", dept_id="D11", operator="OP1"),
    ev("E0135", "T1037", "handle", "2026-09-11T12:00:00", "2026-09-11T11:00:00", dept_id="D11", operator="OP1"),
    {"event_id": "E0136", "ticket_no": "T1037", "type": "call", "event_time": "2026-09-11T12:00:00",
     "ingest_time": "2026-09-11T12:05:00", "caller_key": "K9", "channel": "phone", "dept_id": "D11"},
    call("E0137", "T1037", "2026-09-11T13:00:00", "K9", "zz_unknown", "D11"),
    {"event_id": "E0138", "type": "handle", "event_time": "2026-09-11T13:00:00",
     "ingest_time": "2026-09-11T13:05:00", "dept_id": "D11", "operator": "OP1"},
    ev("E0139", "T1037", "dispatch", "2026-09-11T13:30:00"),
    # --- R30 孤儿事件
    handle("E0141", "TO1", "2026-09-12T09:00:00", "D11"),
    transfer("E0142", "TO1", "2026-09-12T10:00:00", "D12", "D11"),
    call("E0149", "T1037", "2026-09-12T09:00:00", "K9", "s_market", "D11"),
    handle("E0150", "T1037", "2026-09-12T09:30:00", "D11"),
]
EDGE_RAW_BAD_LINES = [
    '{"event_id": "E0190", "ticket_no": "T1099", "type": "call",',
    '[1, 2, 3]',
]

EDGE_LATE_EVENTS = [
    # L1 迟到的新工单（不在上一轮）→ new_ticket
    call("E2001", "T2001", "2026-09-10T09:00:00", "K7", "s_market", "D11", ing="2026-11-05T09:00:00"),
    # L2 已存在工单多一通迟到来电 → call_count_changed
    call("E2002", "T1001", "2026-08-03T21:00:00", "K1", "s_market", "D01", ing="2026-11-05T09:05:00"),
    # L3 迟到来电并入既有主单 → merged_call
    call("E2003", "T2002", "2026-08-03T22:00:00", "K1", "s_market", "D01", ing="2026-11-05T09:10:00"),
    # L4 迟到办结 → updated_finish（T1007 由 OPEN_OVERDUE 变 FINISHED_OVERDUE）
    finish("E2004", "T1007", "2026-08-12T09:00:00", "D01", ing="2026-11-05T09:15:00"),
    # L5 迟到回访 → updated_callback
    callback("E2005", "T1007", "2026-08-13T09:00:00", 5, ing="2026-11-05T09:20:00"),
    # L6 迟到承办 → no_change
    handle("E2006", "T1007", "2026-08-11T10:00:00", "D01", ing="2026-11-05T09:25:00"),
    # L7 迟到文件里 event_time 已超过上一轮水位线的正常事件（不进 late_impact）
    call("E2007", "T2003", "2026-11-05T09:00:00", "K37", "t_road", "D12", ing="2026-11-05T09:30:00"),
]


def write_jsonl(path, records, raw_lines=()):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in raw_lines:
            fh.write(r + "\n")
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def build_edge(root):
    os.makedirs(os.path.join(root, "events"), exist_ok=True)
    write_spec(root)
    half = len(EDGE_EVENTS_A) // 2
    write_jsonl(os.path.join(root, "events", "hotline_a.jsonl"), EDGE_EVENTS_A[:half] + EDGE_EVENTS_A[half:],
                EDGE_RAW_BAD_LINES)
    write_jsonl(os.path.join(root, "late", EDGE_LATE_FILE), EDGE_LATE_EVENTS)
    meta = {
        "dataset": "edge_case",
        "watermark": EDGE_WATERMARK,
        "second_watermark": EDGE_W2,
        "late_file": "late/" + EDGE_LATE_FILE,
        "late_expected": "expected/summary_late.json",
        "events": len(EDGE_EVENTS_A),
        "late_events": len(EDGE_LATE_EVENTS),
    }
    write_meta(root, meta)


def write_meta(root, meta):
    exp = os.path.join(root, "expected")
    os.makedirs(exp, exist_ok=True)
    with open(os.path.join(exp, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")


# ------------------------------------------------------------- synthetic data
def pick_dept(rng, when):
    if when < dt("2026-09-01T00:00:00"):
        pool = ["D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08", "D09", "D10", "D16", "D17"]
    else:
        pool = ["D11", "D12", "D13", "D14", "D15", "D16", "D17"]
    return rng.choice(pool)


def build_synth(root, seed, n_tickets, start, span_days, dirty_scale=1.0):
    rng = random.Random(seed)
    os.makedirs(os.path.join(root, "events"), exist_ok=True)
    write_spec(root)
    start_dt = dt(start)
    wm_dt = start_dt + timedelta(days=span_days - 3)     # 水位线：留 3 天越线数据
    watermark = fmt(wm_dt.replace(hour=23, minute=59, second=59))
    n_callers = max(20, int(n_tickets * 0.22))
    callers = ["KC%05d" % i for i in range(1, n_callers + 1)]
    channels = ["phone", "app", "web", "letter", "visit"]
    results = ["RESOLVED", "TRANSFERRED", "REJECTED_LAW", "CLOSED_NO_CONTACT"]
    events = []
    seq = [0]

    def nid():
        seq[0] += 1
        return "S%08d" % seq[0]

    for i in range(n_tickets):
        tno = "TS%07d" % (i + 1)
        accept = start_dt + timedelta(seconds=rng.randrange(0, (span_days - 3) * 86400))
        caller = rng.choice(callers)
        src = rng.choice([s for s, _ in SRC_TO_STD])
        channel = rng.choice(channels)
        dept = pick_dept(rng, accept)
        lag = lambda s: fmt(accept + timedelta(seconds=s))  # noqa: E731
        ingest = fmt(accept + timedelta(minutes=rng.randrange(1, 240)))
        events.append(call(nid(), tno, fmt(accept), caller, src, dept, channel=channel, ing=ingest))
        if rng.random() < 0.18:
            events.append(call(nid(), tno, lag(rng.randrange(300, 3600)), caller, src, dept,
                               channel=channel, ing=fmt(accept + timedelta(hours=2))))
        if rng.random() < 0.45:
            events.append(transfer(nid(), tno, lag(rng.randrange(600, 5400)), dept,
                                   pick_dept(rng, accept), ing=fmt(accept + timedelta(hours=3))))
        if rng.random() < 0.70:
            events.append(handle(nid(), tno, lag(rng.randrange(900, 7200)), dept,
                                 operator="OP%02d" % rng.randrange(1, 30),
                                 ing=fmt(accept + timedelta(hours=4))))
        if rng.random() < 0.78:
            f_dt = accept + timedelta(minutes=rng.randrange(180, 9000))
            # 办结时部门按办结时点重新取，避免拆分后旧代码失效
            events.append(finish(nid(), tno, fmt(f_dt), pick_dept(rng, f_dt), result=rng.choice(results),
                                 ing=fmt(f_dt + timedelta(minutes=rng.randrange(1, 120)))))
            if rng.random() < 0.55:
                for _ in range(rng.choice([1, 1, 2])):
                    c_dt = f_dt + timedelta(minutes=rng.randrange(30, 4000))
                    events.append(callback(nid(), tno, fmt(c_dt), rng.randrange(1, 6),
                                           ing=fmt(c_dt + timedelta(minutes=rng.randrange(1, 90)))))
    # 重复 event_id：复制若干事件并给更晚的 ingest_time
    n_dup = max(1, int(n_tickets * 0.03 * dirty_scale))
    for e in rng.sample(events, min(n_dup, len(events))):
        dup = dict(e)
        dup["ingest_time"] = fmt(dt(e["ingest_time"]) + timedelta(minutes=rng.randrange(1, 600)))
        events.append(dup)
    # 脏记录
    dirty = []
    rng_d = random.Random(seed * 31 + 7)
    for k in range(max(2, int(n_tickets * 0.02 * dirty_scale))):
        base = start_dt + timedelta(seconds=rng_d.randrange(0, (span_days - 3) * 86400))
        t = fmt(base)
        kind = k % 9
        if kind == 0:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "dispatch",
                          "event_time": t, "ingest_time": t})
        elif kind == 1:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "call",
                          "event_time": t, "ingest_time": t, "caller_key": "KX", "channel": "phone",
                          "src_category": "s_market"})
        elif kind == 2:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "call",
                          "event_time": t, "ingest_time": t, "caller_key": "KX", "channel": "phone",
                          "src_category": "nope_cat", "dept_id": "D16"})
        elif kind == 3:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "handle",
                          "event_time": t, "ingest_time": fmt(base - timedelta(hours=1)),
                          "dept_id": "D16", "operator": "OP1"})
        elif kind == 4:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "handle",
                          "event_time": "2026-13-45T99:00:00", "ingest_time": t,
                          "dept_id": "D16", "operator": "OP1"})
        elif kind == 5:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "callback",
                          "event_time": t, "ingest_time": t, "satisfaction": rng_d.choice([0, 6, -1, "x"])})
        elif kind == 6:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "call",
                          "event_time": t, "ingest_time": t, "caller_key": "KX", "channel": "phone",
                          "src_category": "s_market", "dept_id": "D99"})
        elif kind == 7:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "handle",
                          "event_time": t, "ingest_time": t, "operator": "OP1"})
        else:
            dirty.append({"event_id": "B%06d" % k, "ticket_no": "TB%06d" % k, "type": "finish",
                          "event_time": t, "ingest_time": t, "operator": "OP1"})
    # 孤儿事件
    for k in range(max(1, int(n_tickets * 0.01 * dirty_scale))):
        t = fmt(start_dt + timedelta(seconds=rng_d.randrange(0, (span_days - 3) * 86400)))
        dirty.append({"event_id": "O%06d" % k, "ticket_no": "TO%06d" % k, "type": "handle",
                      "event_time": t, "ingest_time": t, "dept_id": pick_dept(rng_d, dt(t)), "operator": "OP1"})
    bad_lines = ['{"event_id": "BADLINE1", "ticket_no": "TBX", "type": "call"',
                 'not json at all',
                 '"just a string"']
    rng.shuffle(events)
    rng_d.shuffle(dirty)
    # 拆成多个事件文件
    files = 4
    per = (len(events) + files - 1) // files
    dper = (len(dirty) + files - 1) // files
    for fi in range(files):
        chunk = events[fi * per:(fi + 1) * per]
        chunk = dirty[fi * dper:(fi + 1) * dper] + chunk
        raw = bad_lines[:1] if fi == 0 else (bad_lines[1:2] if fi == 1 else (bad_lines[2:3] if fi == 2 else []))
        write_jsonl(os.path.join(root, "events", "hotline_%02d.jsonl" % (fi + 1)), chunk, raw)
    meta = {"dataset": os.path.basename(root), "watermark": watermark,
            "events_in": len(events) + len(dirty), "tickets_seeded": n_tickets}
    write_meta(root, meta)
    return meta


# ------------------------------------------------------------------ expected
def write_expected(dataset_root, watermark, late_file=None, prev_state=None, out_name="summary.json"):
    doc = reference.compute(dataset_root, watermark, late_file, prev_state)
    exp = os.path.join(dataset_root, "expected")
    os.makedirs(exp, exist_ok=True)
    with open(os.path.join(exp, out_name), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None)
    ns = ap.parse_args(argv)
    root = os.path.dirname(HERE)
    todo = [ns.only] if ns.only else ["edge_case", "dev_case", "hidden_case"]
    for name in todo:
        d = os.path.join(HERE, name)
        if os.path.isdir(d):
            shutil.rmtree(d)
        if name == "edge_case":
            build_edge(d)
            meta = json.load(open(os.path.join(d, "expected", "meta.json"), encoding="utf-8"))
            doc1 = write_expected(d, meta["watermark"], out_name="summary.json")
            prev = {"watermark": doc1["state"]["watermark"], "tickets": doc1["state"]["tickets"]}
            write_expected(d, meta["second_watermark"], os.path.join(d, meta["late_file"]), prev,
                           out_name="summary_late.json")
        elif name == "dev_case":
            meta = build_synth(d, seed=20261230, n_tickets=620, start="2026-05-02T00:00:00", span_days=112)
            write_expected(d, meta["watermark"])
        elif name == "hidden_case":
            meta = build_synth(d, seed=770913, n_tickets=20500, start="2026-05-02T00:00:00", span_days=120,
                               dirty_scale=1.5)
            write_expected(d, meta["watermark"])
        print("built %s" % name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
