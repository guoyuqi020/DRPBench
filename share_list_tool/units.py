"""Units of annotation.

A *unit* owns exactly one share_list.json.  For every benchmark program the
unit is the single ``.c`` file.  The one multi-file project in the tree,
``sv-benchmarks/c/ldv-linux-3.14-races`` (driver programs that ``#include``
shared model files), is a single directory-level unit.

The source tree does not change while the tools run, so the unit list is built
once and indexed by source path and by JSON path.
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

_INDEX: dict | None = None


def _read_nlines(path: str) -> int:
    with open(path, encoding="utf-8", errors="replace") as f:
        return sum(1 for _ in f)


def all_c_files() -> list[str]:
    """Every ``.c`` under sv-benchmarks/c as a repo-relative path, sorted."""
    pattern = os.path.join(REPO_ROOT, SRC_ROOT, "**", "*.c")
    return sorted(
        os.path.relpath(p, REPO_ROOT) for p in glob.glob(pattern, recursive=True)
    )


def _build_index() -> dict:
    ldv_prefix = LDV_DIR + os.sep
    by_json: dict[str, list[str]] = {}
    for rel in all_c_files():
        json_path = LDV_JSON if rel.startswith(ldv_prefix) else rel + SUFFIX
        by_json.setdefault(json_path, []).append(rel)
    by_src = {rel: (json_path, members) for json_path, members in by_json.items() for rel in members}
    return {"json": by_json, "src": by_src, "units": None}


def _index() -> dict:
    global _INDEX
    if _INDEX is None:
        _INDEX = _build_index()
    return _INDEX


def invalidate() -> None:
    """Forget the unit index (only needed after source files are added or removed)."""
    global _INDEX
    _INDEX = None


def unit_of(rel: str) -> tuple[str, list[str]]:
    """Return ``(json_path, members)`` for a source path or a unit json path.

    An unknown JSON path yields itself with no members.
    """
    rel = os.path.normpath(rel)
    idx = _index()
    if rel.endswith(SUFFIX):
        return rel, list(idx["json"].get(rel, []))
    hit = idx["src"].get(rel)
    if hit is not None:
        return hit[0], list(hit[1])
    return rel + SUFFIX, [rel]


def all_units() -> list[dict]:
    """All units: ``{json, members, suite}``, ordered by json path."""
    idx = _index()
    if idx["units"] is None:
        out = []
        for json_path, members in sorted(idx["json"].items()):
            out.append(
                {
                    "json": json_path,
                    "members": list(members),
                    "suite": os.path.relpath(members[0], SRC_ROOT).split(os.sep)[0],
                }
            )
        idx["units"] = out
    return [dict(u, members=list(u["members"])) for u in idx["units"]]


def all_unit_jsons() -> dict[str, list[str]]:
    """json path -> members, for the unit files (as opposed to LDV fragments)."""
    return {u["json"]: list(u["members"]) for u in all_units()}


def nlines(rel: str) -> int:
    return _read_nlines(os.path.join(REPO_ROOT, rel))


def is_dir_unit(json_path: str) -> bool:
    return json_path == LDV_JSON
