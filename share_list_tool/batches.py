"""Group programs into batches for the analysis agents.

    python3 share_list_tool/batches.py --suite pthread-ext [--max-files 10] [--max-lines 1600] [--names A B ...]

Prints a JSON list of batches; each batch lists repo-relative source paths.
A batch never mixes suites, has at most ``--max-files`` files and at most
``--max-lines`` source lines (a single big file is always alone).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import units


def batches_for(files: list[str], max_files: int, max_lines: int) -> list[list[str]]:
    out = []
    for suite in sorted({os.path.relpath(f, units.SRC_ROOT).split(os.sep)[0] for f in files}):
        items = sorted((units.nlines(f), f) for f in files
                       if os.path.relpath(f, units.SRC_ROOT).split(os.sep)[0] == suite)
        cur, n = [], 0
        for size, f in items:
            if cur and (len(cur) >= max_files or n + size > max_lines):
                out.append(cur)
                cur, n = [], 0
            cur.append(f)
            n += size
        if cur:
            out.append(cur)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", action="append", default=[])
    ap.add_argument("--names", nargs="*", default=[], help="explicit source paths instead of whole suites")
    ap.add_argument("--max-files", type=int, default=10)
    ap.add_argument("--max-lines", type=int, default=1600)
    args = ap.parse_args(argv)
    files = [f for f in args.names] if args.names else [
        f for f in units.all_c_files() if os.path.relpath(f, units.SRC_ROOT).split(os.sep)[0] in args.suite
        and not f.startswith(units.LDV_DIR + os.sep)
    ]
    print(json.dumps(batches_for(files, args.max_files, args.max_lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
