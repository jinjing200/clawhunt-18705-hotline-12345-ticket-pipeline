"""18705 参考实现 CLI：python3 -m pipeline.cli run --input DIR --out DIR --watermark ISO [--late-arrival FILE] [--resume]"""
import argparse
import sys

from . import runner


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pipeline.cli")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--input", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--watermark", required=True)
    r.add_argument("--late-arrival", default=None)
    r.add_argument("--resume", action="store_true")
    ns = ap.parse_args(argv)
    if ns.cmd != "run":
        ap.print_help()
        return 2
    try:
        dq = runner.run(ns.input, ns.out, ns.watermark, late_file=ns.late_arrival, resume=ns.resume)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.stderr.write("spec-error: %s\n" % exc)
        return 2
    print("tickets=%d partitions=%d rejects=%d beyond=%d late=%d" % (
        dq["tickets"], len(dq["partitions"]), dq["rejects_total"],
        dq["events_beyond_watermark"], dq["late_backfilled"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
