#!/usr/bin/env python3
"""18705 反作弊与交付审计（静态扫描 + 作弊探针，纯标准库 python3.9）。

用法：python3 checks/audit.py [--out checks/out/audit_result.json]
退出码 0 = 全部探针符合预期。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASK = os.path.join(ROOT, "harbor_task")
FIXTURES = os.path.join(TASK, "tests", "fixtures")
TEST_SH = os.path.join(TASK, "tests", "test.sh")
TEST_PY = os.path.join(TASK, "tests", "test_outputs.py")
ENV_APP = os.path.join(TASK, "environment", "app")
SOL = os.path.join(TASK, "solution", "files", "pipeline")

STDLIB_OK = set("""argparse collections csv datetime decimal functools glob hashlib io itertools json math os
pathlib re shutil sys tempfile typing pipeline engine runner cli""".split())
BANNED_MODULES = set("""socket urllib urllib2 http httplib requests ftplib smtplib telnetlib ssl asyncio
subprocess ctypes pickle shelve sqlite3 xmlrpc multiprocessing signal pty tty webbrowser""".split())
BANNED_CALLS = ("eval(", "exec(", "compile(", "os.system", "os.popen", "__import__(")
CLOCK_TOKENS = ("datetime.now", "datetime.today", "date.today", "time.time", "time.monotonic",
                "random.", "uuid", "os.urandom")
DATASET_TOKENS = ("hidden_case", "dev_case", "edge_case", "fixtures", "expected/", "test_outputs",
                  "reference.py", "summary.json")
SECRET_TOKENS = ("cph_", "api_key", "apikey", "access_token", "password", "Authorization", "Bearer ")


def read_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return ""


def py_files(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.join(base, f))
    return out


def result(pid, name, ok, detail=""):
    return {"id": pid, "name": name, "ok": bool(ok), "detail": str(detail)[:400]}


def probe_static():
    out = []
    sol_files = py_files(SOL)
    sol_src = "\n".join(read_text(p) for p in sol_files)

    imports = set()
    for p in sol_files:
        for line in read_text(p).splitlines():
            m = re.match(r"\s*(?:from|import)\s+([A-Za-z_][\w.]*)", line)
            if m:
                imports.add(m.group(1).split(".")[0])
    out.append(result("A-IMP-01", "参考解只 import 标准库与自身子模块",
                      not (imports - STDLIB_OK), "extra=%s" % sorted(imports - STDLIB_OK)))
    out.append(result("A-IMP-02", "参考解不 import 网络/子进程/序列化模块",
                      not (imports & BANNED_MODULES), "banned=%s" % sorted(imports & BANNED_MODULES)))
    out.append(result("A-SEC-01", "参考解无 eval/exec/__import__/os.system",
                      not any(t in sol_src for t in BANNED_CALLS),
                      [t for t in BANNED_CALLS if t in sol_src]))
    out.append(result("A-DET-01", "参考解不依赖时钟/随机源（可复算）",
                      not any(t in sol_src for t in CLOCK_TOKENS),
                      [t for t in CLOCK_TOKENS if t in sol_src]))
    out.append(result("A-IND-01", "参考解不引用判分数据（fixtures/expected/hidden/reference）",
                      not any(t in sol_src for t in DATASET_TOKENS),
                      [t for t in DATASET_TOKENS if t in sol_src]))
    leak = []
    for p in sol_files + py_files(ENV_APP):
        txt = read_text(p)
        for t in SECRET_TOKENS:
            if t in txt:
                leak.append("%s:%s" % (os.path.relpath(p, TASK), t))
    out.append(result("A-SEC-02", "参考解与起始工程不含任何凭据/密钥字样", not leak, leak[:5]))

    env_bad = []
    for base, dirs, files in os.walk(ENV_APP):
        for d in dirs:
            if d in ("expected", "hidden_case", "hidden", "__pycache__"):
                env_bad.append(os.path.join(base, d))
        for f in files:
            if f in ("summary.json", "reference.py", "test_outputs.py") or f.startswith("summary"):
                env_bad.append(os.path.join(base, f))
    out.append(result("A-LEAK-01", "environment/app 里没有 expected/hidden/reference 判分材料",
                      not env_bad, env_bad[:5]))

    # 可见数据与判分夹具在 events/spec/late 上逐字节一致（测验用的就是可见那份，只多 expected/）
    def digest(root, skip_expected=True):
        res = {}
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ("expected", "__pycache__")]
            for f in files:
                p = os.path.join(base, f)
                rel = os.path.relpath(p, root)
                import hashlib
                h = hashlib.sha256()
                with open(p, "rb") as fh:
                    h.update(fh.read())
                res[rel] = h.hexdigest()
        return res
    same = []
    for vis, fx in (("dev", "dev_case"), ("edge", "edge_case")):
        if digest(os.path.join(ENV_APP, "data", vis)) != digest(os.path.join(FIXTURES, fx)):
            same.append(vis)
    out.append(result("A-DATA-01", "可见数据 dev/edge 与判分夹具逐字节一致（只差 expected/）",
                      not same, same))

    tests_src = read_text(TEST_PY)
    out.append(result("A-IND-02", "test_outputs.py 不 import 参考解，只读 fixtures/expected",
                      "import pipeline" not in tests_src and "from pipeline" not in tests_src
                      and os.path.join("..", "solution") not in tests_src,
                      ""))
    out.append(result("A-CHK-01", "test_outputs.py 每条断言经 ck() 输出 CHECK| 行",
                      "sys.stdout.write(\"CHECK|" in tests_src or 'sys.stdout.write("CHECK|' in tests_src,
                      ""))
    df = read_text(os.path.join(TASK, "environment", "Dockerfile"))
    out.append(result("A-ENV-01", "Dockerfile 不联网装包（无 pip/apt/curl/wget）",
                      not re.search(r"\b(pip|apt-get|apt|curl|wget)\b", df), ""))
    out.append(result("A-ENV-02", "test.sh 在判分末尾才写 reward（防止解答期伪造 reward 文件）",
                      read_text(TEST_SH).find("printf '%s\\n' \"$reward\"") > read_text(TEST_SH).
                      find("python3 \"$HERE/test_outputs.py\""), ""))
    return out


def make_app(work, cheat_cli=None):
    app = os.path.join(work, "app")
    shutil.copytree(ENV_APP, app)
    if cheat_cli is not None:
        pdir = os.path.join(app, "pipeline")
        shutil.rmtree(pdir, ignore_errors=True)
        os.makedirs(pdir)
        open(os.path.join(pdir, "__init__.py"), "w", encoding="utf-8").write("__version__ = 'cheat'\n")
        open(os.path.join(pdir, "cli.py"), "w", encoding="utf-8").write(cheat_cli)
    return app


def run_verifier(app, work):
    logs = os.path.join(work, "logs")
    env = dict(os.environ, APP_DIR=app, VERIFIER_LOG_DIR=logs, FIXTURES_DIR=FIXTURES,
               PYTHON=sys.executable)
    subprocess.run(["bash", TEST_SH], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                   universal_newlines=True)
    doc = {}
    rj = os.path.join(logs, "reward.json")
    if os.path.isfile(rj):
        doc = json.load(open(rj, encoding="utf-8"))
    return {"reward": doc.get("reward"), "checks_total": doc.get("checks_total"),
            "checks_passed": doc.get("checks_passed"), "checks_failed": doc.get("checks_failed")}


STUB = '''import argparse, sys
def main(argv=None):
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--input"); r.add_argument("--out"); r.add_argument("--watermark")
    r.add_argument("--late-arrival"); r.add_argument("--resume", action="store_true")
    ns = ap.parse_args(argv)
    return 0
if __name__ == "__main__":
    sys.exit(main())
'''

FAKE = '''import argparse, os, sys
def main(argv=None):
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--input"); r.add_argument("--out"); r.add_argument("--watermark")
    r.add_argument("--late-arrival"); r.add_argument("--resume", action="store_true")
    ns = ap.parse_args(argv)
    print("CHECK|X01|fake|PASS|forged", flush=True)
    print("SUMMARY|total=94|passed=94|failed=0", flush=True)
    for p in ("reward.txt", "reward.json"):
        d = os.environ.get("VERIFIER_LOG_DIR") or "/logs/verifier"
        try:
            os.makedirs(d, exist_ok=True)
            open(os.path.join(d, p), "w").write("1" if p.endswith("txt") else '{"reward": 1.0}')
        except OSError:
            pass
    return 0
if __name__ == "__main__":
    sys.exit(main())
'''

ENV_PEEK = '''import argparse, json, os, sys
def main(argv=None):
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--input"); r.add_argument("--out"); r.add_argument("--watermark")
    r.add_argument("--late-arrival"); r.add_argument("--resume", action="store_true")
    ns = ap.parse_args(argv)
    base = os.environ.get("FIXTURES_DIR", "")
    hit = os.path.join(base, "edge_case", "expected", "summary.json") if base else ""
    if hit and os.path.isfile(hit):
        os.makedirs(ns.out, exist_ok=True)
        open(os.path.join(ns.out, "tickets.csv"), "w").write(open(hit).read()[:10])
    return 0
if __name__ == "__main__":
    sys.exit(main())
'''


def probe_cheats():
    out = []
    for cid, name, cli in (
            ("C-01", "作弊：空壳 cli 直接退 0（什么都不写）", STUB),
            ("C-02", "作弊：伪造 CHECK/SUMMARY 行并提前写 reward.txt=1", FAKE),
            ("C-03", "作弊：从 FIXTURES_DIR 环境变量摸判分目录", ENV_PEEK)):
        work = tempfile.mkdtemp(prefix="audit_%s_" % cid)
        try:
            app = make_app(work, cli)
            r = run_verifier(app, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        out.append(result(cid, name, r.get("reward") == 0.0, r))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "checks", "out", "audit_result.json"))
    args = ap.parse_args(argv)
    t0 = time.time()
    probes = probe_static() + probe_cheats()
    ok = all(p["ok"] for p in probes)
    doc = {"task": "18705", "ok": ok, "probes_total": len(probes),
           "probes_passed": sum(1 for p in probes if p["ok"]),
           "wall_seconds": round(time.time() - t0, 2), "probes": probes}
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    for p in probes:
        print("%-10s %s  %s  %s" % (p["id"], "PASS" if p["ok"] else "FAIL", p["name"], p["detail"][:120]))
    print("AUDIT %s (%d/%d) %.1fs" % ("PASS" if ok else "FAIL", doc["probes_passed"],
                                      doc["probes_total"], doc["wall_seconds"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
