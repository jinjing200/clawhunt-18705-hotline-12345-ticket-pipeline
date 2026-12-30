"""CLI 入口（与契约同名同参数；起始工程转调 legacy.run）。"""
import argparse
import sys

from . import legacy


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
    legacy.run(ns.input, ns.out, ns.watermark)
    return 0


if __name__ == "__main__":
    sys.exit(main())
