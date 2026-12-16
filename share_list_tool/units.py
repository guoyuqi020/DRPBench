"""Units of annotation.

A *unit* owns exactly one share_list.json.  For every benchmark program the
unit is the single ``.c`` file.  The one multi-file project in the tree,
``sv-benchmarks/c/ldv-linux-3.14-races`` (driver programs that ``#include``
shared model files), is a single directory-level unit.
"""

from __future__ import annotations

import glob
import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
SRC_ROOT = os.path.join("sv-benchmarks", "c")
LDV_DIR = os.path.join(SRC_ROOT, "ldv-linux-3.14-races")
LDV_JSON = LDV_DIR + ".share_list.json"
SUFFIX = ".share_list.json"
PATH_PREFIX = "DRPBench/"


def _read_nlines(path: str) -> int:
    with open(path, encoding="utf-8", errors="replace") as f:
        return sum(1 for _ in f)


def all_c_files() -> list[str]:
    """Every ``.c`` under sv-benchmarks/c as a repo-relative path, sorted."""
    pattern = os.path.join(REPO_ROOT, SRC_ROOT, "**", "*.c")
    return sorted(
        os.path.relpath(p, REPO_ROOT) for p in glob.glob(pattern, recursive=True)
    )


def unit_of(rel: str) -> tuple[str, list[str]]:
    """Return ``(json_path, members)`` for a source path or a unit json path."""
    rel = os.path.normpath(rel)
    if rel.endswith(SUFFIX):
        members = sorted(m for m in all_c_files() if unit_of(m)[0] == rel)
        return rel, members
    if rel.startswith(LDV_DIR + os.sep):
        members = sorted(m for m in all_c_files() if m.startswith(LDV_DIR + os.sep))
        return LDV_JSON, members
    return rel + SUFFIX, [rel]


def all_units() -> list[dict]:
    """All units: ``{json, members, suite}``, ordered by json path."""
    units: dict[str, list[str]] = {}
    for rel in all_c_files():
        json_path, _ = unit_of(rel)
        units.setdefault(json_path, []).append(rel)
    out = []
    for json_path, members in sorted(units.items()):
        out.append(
            {
                "json": json_path,
                "members": members,
                "suite": os.path.relpath(members[0], SRC_ROOT).split(os.sep)[0],
            }
        )
    return out


def nlines(rel: str) -> int:
    return _read_nlines(os.path.join(REPO_ROOT, rel))


def all_unit_jsons() -> dict[str, list[str]]:
    """json path -> members, for the unit files (as opposed to LDV fragments)."""
    return {u["json"]: u["members"] for u in all_units()}


def is_dir_unit(json_path: str) -> bool:
    return json_path == LDV_JSON
