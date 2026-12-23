"""python -m fabricgym_docs build|check — run through `just docs::site` and `just docs::check`."""

import argparse
import sys
from pathlib import Path

from . import check
from .assemble import DEFAULT_OUT, DEFAULT_SHELL, BuildOptions, build


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fabricgym-docs")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build the site")
    b.add_argument(
        "--public",
        action="store_true",
        help="a public build: refuse non-public packages, scan for leaks",
    )
    b.add_argument("--shell", type=Path, default=DEFAULT_SHELL)
    b.add_argument("-o", dest="out", type=Path, default=DEFAULT_OUT)
    b.add_argument("--only", help="build only this distribution's pages")
    sub.add_parser("check", help="run the documentation gates")
    args = parser.parse_args(argv)
    if args.command == "build":
        return build(
            BuildOptions(public=args.public, shell=args.shell, out=args.out, only=args.only)
        )
    if args.command == "check":
        return check.run()
    return 2


if __name__ == "__main__":
    sys.exit(main())
