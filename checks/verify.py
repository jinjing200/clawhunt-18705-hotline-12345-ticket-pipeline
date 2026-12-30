#!/usr/bin/env python3
"""18705 交付自验：oracle / empty / determinism / mutants 四段（纯标准库 python3.9）。

用法：
    python3 checks/verify.py --mode oracle
    python3 checks/verify.py --mode empty
    python3 checks/verify.py --mode determinism
    python3 checks/verify.py --mode mutants
    python3 checks/verify.py --mode all            # 四段全跑，结果写 checks/out/

每段结果同时写 checks/out/<mode>.json；--mode all 另写 checks/out/all.json。
退出码 0 = 本段所有断言成立。
"""
import argparse
import hashlib
import json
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
TEST_SH = os.path.join(TASK, "tests", "test.sh")
ENV_APP = os.path.join(TASK, "environment", "app")
SOL = os.path.join(TASK, "solution", "files", "pipeline")
OUT = os.path.join(ROOT, "checks", "out")

OUTPUT_FILES = ["tickets.csv", "dept_monthly.csv", "late_impact.csv", "rejects.csv",
                "side_output.csv", "dq_report.json", "state.json"]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def out_hashes(out_dir):
    res = {}
    for name in OUTPUT_FILES:
        res[name] = sha256_file(os.path.join(out_dir, name))
    pdir = os.path.join(out_dir, "partitions")
    if os.path.isdir(pdir):
        for root, _dirs, files in os.walk(pdir):
            for f in sorted(files):
                p = os.path.join(root, f)
                res[os.path.relpath(p, out_dir)] = sha256_file(p)
    return res


def watermark_of(dataset):
    path = os.path.join(FIXTURES, dataset, "expected", "meta.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["watermark"]


def stage_app(workdir, with_solution=True):
    """environment/app 的副本；with_solution 时用参考解替换 pipeline/。"""
    app = os.path.join(workdir, "app")
    shutil.copytree(ENV_APP, app)
    if with_solution:
        shutil.rmtree(os.path.join(app, "pipeline"))
        shutil.copytree(SOL, os.path.join(app, "pipeline"))
    return app


def run_verifier(app_dir, workdir):
    """走 tests/test.sh 完整入口，读 reward.json。"""
    logs = os.path.join(workdir, "logs")
    env = dict(os.environ, APP_DIR=app_dir, VERIFIER_LOG_DIR=logs, FIXTURES_DIR=FIXTURES,
               PYTHON=sys.executable)
    t0 = time.time()
    p = subprocess.run(["bash", TEST_SH], env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True)
    secs = round(time.time() - t0, 2)
    rj = os.path.join(logs, "reward.json")
    rt = os.path.join(logs, "reward.txt")
    doc = json.load(open(rj, encoding="utf-8")) if os.path.isfile(rj) else {}
    txt = open(rt, encoding="utf-8").read().strip() if os.path.isfile(rt) else ""
    return {"rc": p.returncode, "seconds": secs, "reward_txt": txt,
            "reward": doc.get("reward"), "checks_total": doc.get("checks_total"),
            "checks_passed": doc.get("checks_passed"), "checks_failed": doc.get("checks_failed"),
            "groups": doc.get("groups"), "failed_first": (doc.get("failed_check_ids") or [])[:10]}


def case_oracle():
    work = tempfile.mkdtemp(prefix="v18705_oracle_")
    try:
        app = stage_app(work, True)
        res = run_verifier(app, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ok = (res["reward"] == 1.0 and res["checks_failed"] == 0
          and res["checks_total"] and res["checks_passed"] == res["checks_total"])
    return {"mode": "oracle", "ok": bool(ok), "expect": "reward 1.0, 94/94", "observed": res}


def case_empty():
    work = tempfile.mkdtemp(prefix="v18705_empty_")
    try:
        app = stage_app(work, False)          # 只有起始工程 legacy
        res = run_verifier(app, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ok = res["reward"] == 0.0 and res["checks_failed"] and res["checks_failed"] > 0
    return {"mode": "empty", "ok": bool(ok), "expect": "reward 0.0, failed>0", "observed": res}


def case_empty_no_app():
    """空提交的第二形态：/app 下连 pipeline 都没有。"""
    work = tempfile.mkdtemp(prefix="v18705_blank_")
    try:
        app = os.path.join(work, "app")
        os.makedirs(app)
        res = run_verifier(app, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ok = res["reward"] == 0.0
    return {"mode": "empty_blank_app", "ok": bool(ok), "expect": "reward 0.0", "observed": res}


def _run_ref(input_dir, out_dir, watermark, extra=()):
    cmd = ([sys.executable, "-m", "pipeline.cli", "run", "--input", input_dir, "--out", out_dir,
            "--watermark", watermark] + list(extra))
    p = subprocess.run(cmd, cwd=os.path.join(TASK, "solution", "files"),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    return p.returncode, p.stdout[-300:]


def case_determinism():
    """同输入连跑两次，7 个产物 + 全部分区文件 sha256 逐个比对（edge / dev / hidden）。"""
    details = {}
    all_ok = True
    work = tempfile.mkdtemp(prefix="v18705_det_")
    try:
        for name in ("edge_case", "dev_case", "hidden_case"):
            src = os.path.join(FIXTURES, name)
            wm = watermark_of(name)
            runs = []
            secs = None
            for i in (1, 2):
                out = os.path.join(work, "%s_r%d" % (name, i))
                t0 = time.time()
                rc, tail = _run_ref(src, out, wm)
                if rc != 0:
                    details[name] = {"ok": False, "rc": rc, "tail": tail}
                    all_ok = False
                    break
                runs.append(out_hashes(out))
                if i == 1:
                    secs = round(time.time() - t0, 2)
            else:
                diff = sorted(k for k in runs[0] if runs[0][k] != runs[1].get(k))
                extra = sorted(k for k in runs[1] if k not in runs[0])
                details[name] = {"ok": not diff and not extra, "seconds_first_run": secs,
                                 "files_compared": len(runs[0]), "differing": diff,
                                 "sha256": runs[0]}
                all_ok = all_ok and not diff and not extra
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"mode": "determinism", "ok": bool(all_ok), "datasets": details}


def case_mutants():
    sys.path.insert(0, os.path.join(ROOT, "checks"))
    import mutation
    res = mutation.run_all()
    single = [r for r in res if r["expected"] == "fail"]
    equiv = [r for r in res if r["expected"] == "pass"]
    caught = [r for r in single if r["verdict"] == "pass"]
    equiv_ok = [r for r in equiv if r["verdict"] == "pass"]
    ok = len(single) >= 8 and len(caught) == len(single) and len(equiv_ok) == len(equiv)
    return {"mode": "mutants", "ok": bool(ok),
            "single_point": {"total": len(single), "caught": len(caught)},
            "equivalent": {"total": len(equiv), "still_passing": len(equiv_ok)},
            "rows": [{"id": r["id"], "file": r["file"], "description": r["description"],
                      "expected": r["expected"], "verdict": r["verdict"],
                      "checks_passed": r["checks_passed"], "checks_failed": r["checks_failed"],
                      "failed_check_ids": r["failed_check_ids"][:8]} for r in res]}


def write(out_dir, name, doc):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="18705 verify")
    ap.add_argument("--mode", default="all",
                    choices=["oracle", "empty", "determinism", "mutants", "all"])
    ap.add_argument("--out-dir", default=OUT)
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)

    todo = ["oracle", "empty", "determinism", "mutants"] if args.mode == "all" else [args.mode]
    results = {}
    for mode in todo:
        t0 = time.time()
        if mode == "oracle":
            doc = case_oracle()
        elif mode == "empty":
            doc = case_empty()
            doc["blank_app"] = case_empty_no_app()
            doc["ok"] = bool(doc["ok"] and doc["blank_app"]["ok"])
        elif mode == "determinism":
            doc = case_determinism()
        else:
            doc = case_mutants()
        doc["wall_seconds"] = round(time.time() - t0, 2)
        results[mode] = doc
        if not args.no_write:
            write(args.out_dir, "%s.json" % mode, doc)
        print("%-12s %s  (%ss)" % (mode, "PASS" if doc["ok"] else "FAIL", doc["wall_seconds"]))
        sys.stdout.flush()

    overall = all(d["ok"] for d in results.values())
    if args.mode == "all":
        summary = {"task": "18705", "mode": "all", "ok": bool(overall),
                   "sections": {m: d["ok"] for m, d in results.items()},
                   "oracle_reward": results["oracle"]["observed"]["reward"],
                   "oracle_checks": "%s/%s" % (results["oracle"]["observed"]["checks_passed"],
                                               results["oracle"]["observed"]["checks_total"]),
                   "empty_reward": results["empty"]["observed"]["reward"],
                   "mutants_caught": "%d/%d" % (results["mutants"]["single_point"]["caught"],
                                                results["mutants"]["single_point"]["total"]),
                   "equivalent_pass": "%d/%d" % (results["mutants"]["equivalent"]["still_passing"],
                                                 results["mutants"]["equivalent"]["total"]),
                   "determinism": {k: v["ok"] for k, v in results["determinism"]["datasets"].items()}}
        if not args.no_write:
            write(args.out_dir, "all.json", summary)
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())
