#!/usr/bin/env python3
"""Single-point mutation suite for the 18705 reference solution.

Each mutant patches exactly one line/expression in solution/files/pipeline/*.py,
re-installs it over a copy of environment/app and re-runs tests/test_outputs.py.
A mutant is "caught" when at least one check fails (reward 0).
The equivalence mutant must still pass 94/94.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASK = os.path.join(ROOT, "harbor_task")
FIXTURES = os.path.join(TASK, "tests", "fixtures")
TEST = os.path.join(TASK, "tests", "test_outputs.py")
ENV_APP = os.path.join(TASK, "environment", "app")
SOL = os.path.join(TASK, "solution", "files", "pipeline")

# (id, file, old, new, expect, description)
MUTANTS = [
    ("MUT-01", "engine.py",
     'gap_ok = (t["accept_time"] - cur["first"]) <= window',
     'gap_ok = (t["accept_time"] - cur["first"]) < window',
     "fail", "合并窗口边界：恰好 24h 不再合并"),
    ("MUT-02", "engine.py",
     'finished_before = cur["finish"] is not None and t["accept_time"] > cur["finish"]',
     'finished_before = False',
     "fail", "办结后再来电不再挂子单（parent_ticket_no 全空）"),
    ("MUT-03", "engine.py",
     '(cur["finish"] is None or t["finish_time"] > cur["finish"])',
     '(cur["finish"] is None or t["finish_time"] < cur["finish"])',
     "fail", "合并组办结时间取最早而不是最晚"),
    ("MUT-04", "engine.py",
     'sat = cbs[-1]["satisfaction"] if cbs else ""',
     'sat = cbs[0]["satisfaction"] if cbs else ""',
     "fail", "回访取最早一条而不是最晚一条"),
    ("MUT-05", "engine.py",
     'finish_t = finishes[0]["_event_time"] if finishes else None',
     'finish_t = finishes[-1]["_event_time"] if finishes else None',
     "fail", "办结取最晚一条而不是最早一条"),
    ("MUT-06", "engine.py",
     '    if k in cal:\n        return cal[k]\n    return day.weekday() < 5',
     '    return day.weekday() < 5',
     "fail", "忽略 calendar.csv 的节假日与调休上班"),
    ("MUT-07", "engine.py",
     'wins = [(wh["_start"], wh["_lunch_start"]), (wh["_lunch_end"], wh["_end"])]',
     'wins = [(wh["_start"], wh["_end"])]',
     "fail", "工作时段不扣午休（午休也算工作分钟）"),
    ("MUT-08", "runner.py",
     '"FINISHED_OVERDUE" if used > sla else "FINISHED_OK"',
     '"FINISHED_OVERDUE" if used >= sla else "FINISHED_OK"',
     "fail", "SLA 边界改成 >=，恰好用满被判超期"),
    ("MUT-09", "engine.py",
     '(r["_to"] == "" or key < r["_to"])',
     '(r["_to"] == "" or key <= r["_to"])',
     "fail", "org 沿革区间改成闭区间：改革时点之后旧部门仍被判有效"),
    ("MUT-10", "engine.py",
     'valid.sort(key=lambda e: (e["_ingest_time"], e["_src"], e["_line"]))',
     'valid.sort(key=lambda e: (e["_ingest_time"], e["_src"], e["_line"]), reverse=True)',
     "fail", "同 event_id 重复时保留 ingest_time 最晚那条"),
    ("MUT-11", "engine.py",
     '.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)',
     '.quantize(Decimal("0.1"))',
     "fail", "均值舍入改成默认的银行家舍入（0.25 → 0.2）"),
    ("MUT-12", "engine.py",
     'merged_from = "|".join(sorted(x["ticket_no"] for x in members))',
     'merged_from = ",".join(sorted(x["ticket_no"] for x in members))',
     "fail", "merged_from 分隔符改成逗号"),
    ("MUT-13", "runner.py",
     'if resume and prev_parts.get(month) == h and os.path.isfile(p):',
     'if False and resume and prev_parts.get(month) == h and os.path.isfile(p):',
     "fail", "--resume 时仍重写内容未变的分区文件"),
    ("MUT-14", "runner.py",
     'if pwm and pwm < watermark:',
     'if pwm and pwm <= watermark:',
     "fail", "同一水位线 --resume 重跑不再沿用 prev_watermark（幂等被破坏）"),
    ("MUT-15", "runner.py",
     '"events_total": len(valid) + dups + n_invalid,',
     '"events_total": len(valid) + dups + len(rejects),',
     "fail", "events_total 把孤儿拒绝重复计入，总账不守恒"),
    ("EQ-01", "engine.py",
     'return day.weekday() < 5',
     'return day.weekday() not in (5, 6)',
     "pass", "等价变异：工作日判断等价写法，产物必须逐字节不变"),
]


def run_suite(app_dir):
    env = dict(os.environ, APP_DIR=app_dir, FIXTURES_DIR=FIXTURES, PYTHON=sys.executable)
    t0 = time.time()
    p = subprocess.run([sys.executable, TEST], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True)
    total = passed = failed = None
    failed_ids = []
    for line in p.stdout.splitlines():
        if line.startswith("SUMMARY|"):
            fields = dict(kv.split("=", 1) for kv in line.split("|")[1:])
            total, passed, failed = int(fields["total"]), int(fields["passed"]), int(fields["failed"])
        elif line.startswith("CHECK|"):
            parts = line.split("|")
            if len(parts) > 3 and parts[3] != "PASS":
                failed_ids.append(parts[1])
    return {"rc": p.returncode, "total": total, "passed": passed, "failed": failed,
            "failed_ids": failed_ids, "secs": round(time.time() - t0, 2),
            "tail": "\n".join(p.stdout.splitlines()[-3:])}


def make_app(workdir, mutate=None):
    app = os.path.join(workdir, "app")
    shutil.copytree(ENV_APP, app)
    shutil.rmtree(os.path.join(app, "pipeline"))
    shutil.copytree(SOL, os.path.join(app, "pipeline"))
    if mutate is not None:
        mid, fname, old, new, expect, desc = mutate
        path = os.path.join(app, "pipeline", fname)
        src = open(path, encoding="utf-8").read()
        n = src.count(old)
        if n != 1:
            raise SystemExit("mutant %s: pattern occurs %d times in %s" % (mid, n, fname))
        open(path, "w", encoding="utf-8").write(src.replace(old, new))
    return app


def run_all():
    results = []
    for mut in MUTANTS:
        work = tempfile.mkdtemp(prefix="mut_%s_" % mut[0])
        try:
            app = make_app(work, mut)
            res = run_suite(app)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if mut[4] == "fail":
            caught = res["rc"] != 0 and (res["failed"] is None or res["failed"] > 0)
        else:
            caught = res["rc"] == 0 and res["failed"] == 0
        results.append({
            "id": mut[0], "file": mut[1], "description": mut[5], "expected": mut[4],
            "verdict": "pass" if caught else "fail",
            "rc": res["rc"], "checks_total": res["total"], "checks_passed": res["passed"],
            "checks_failed": res["failed"], "failed_check_ids": res["failed_ids"][:8],
            "seconds": res["secs"],
        })
    return results


if __name__ == "__main__":
    import json
    res = run_all()
    for r in res:
        print("%s %s %s failing=%s" % (r["id"], r["verdict"], r["checks_passed"], r["checks_failed"]))
    print(json.dumps(res, ensure_ascii=False, indent=1))
