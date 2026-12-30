"""CLI 入口（与契约同名同参数）。"""
import argparse
import sys

from . import core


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
        ap.print_usage(sys.stderr)
        return 2
    try:
        summary = core.run_pipeline(ns.input, ns.out, ns.watermark,
                                    late_file=ns.late_arrival, resume=ns.resume)
    except (core.SpecError, core.BadWatermark) as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    sys.stdout.write("tickets=%d partitions=%d rejects=%d beyond=%d late=%d\n" % (
        summary["tickets"], summary["partitions"], summary["rejects"],
        summary["beyond"], summary["late"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
