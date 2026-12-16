"""Deterministic fix-ups applied to existing share_list.json files.

    python3 share_list_tool/fixups.py --all [--write]
    python3 share_list_tool/fixups.py --unit REL [REL ...] [--write]
    python3 share_list_tool/fixups.py --fragment PATH [--write]

Analysing agents decide many things by reading the source, so their output can
drift on points that are mechanical.  This tool recomputes those points from
the source and aligns the files with them:

* ``decl`` and ``impl`` of expanded field resources (level 2 and deeper):
  ``decl`` is the start line of the struct type that declares the field,
  ``impl`` the declaration of the instance that contains it.  Only resources
  the analyser also found are touched, so a resource an agent added by hand
  for a construct the analyser does not model is left alone.

Without ``--write`` nothing is modified; the differences are printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import prepass
import schema
import units
from racemap import RaceGT


def analysed_locations() -> dict[str, list[dict]]:
    """key -> [{decl, impl, owner}] for every resource the analyser finds, over all units."""
    gt = RaceGT(os.path.join(prepass.WORK, "race_gt.json"))
    index: dict[str, list[dict]] = {}

    def add(resources, rel_of):
        for r in resources:
            rel = rel_of(r["decl"][0]) if r["decl"] else None
            index.setdefault(r["key"], []).append({
                "decl": schema.loc(rel, r["decl"][1]) if r["decl"] else None,
                "impl": schema.loc(rel_of(r["impl"][0]), r["impl"][1]) if r["impl"] else None,
                "kind": r["type"][0],
            })

    seen = set()
    for u in units.all_units():
        for m in u["members"]:
            if m in seen:
                continue
            seen.add(m)
            if units.is_dir_unit(u["json"]):
                continue
            a = prepass.analyse_program(os.path.join(units.REPO_ROOT, m), [os.path.join(units.REPO_ROOT, m)])
            add(a.share_list(), lambda _f, m=m: m)
    for main_abs, members in prepass.ldv_programs():
        a = prepass.analyse_program(main_abs, members)
        rels = {m: prepass.rel_of(m) for m in members}
        add(a.share_list(), lambda f, rels=rels: rels[f])
    return index


def align_fields(data: dict, index: dict[str, list[dict]]) -> list[str]:
    """Align decl/impl of field resources in place; returns the changes made."""
    changes = []
    for res in data.get("share_list", []):
        if schema.key_level(res["key"]) < 2:
            continue
        cands = index.get(res["key"])
        if not cands:
            continue
        if len(cands) > 1:  # same-named locals: only an exact impl match is safe
            cands = [c for c in cands if c["impl"] == res.get("impl")] or None
            if not cands:
                continue
        want = cands[0]
        for field in ("decl", "impl"):
            if want[field] is not None and res.get(field) != want[field]:
                changes.append(f"{res['key']}: {field} {res.get(field)} -> {want[field]}")
                res[field] = want[field]
    return changes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--unit", action="append", default=[], help="source path (repeatable)")
    ap.add_argument("--fragment", action="append", default=[], help="LDV fragment file (repeatable)")
    ap.add_argument("--write", action="store_true", help="apply the changes (default: only report)")
    args = ap.parse_args(argv)
    index = analysed_locations()
    targets = []
    if args.all:
        targets = [os.path.join(units.REPO_ROOT, u["json"]) for u in units.all_units()]
    targets += [os.path.join(units.REPO_ROOT, units.unit_of(rel)[0]) for rel in args.unit]
    targets += args.fragment
    total = files = 0
    for path in sorted(set(targets)):
        if not os.path.exists(path):
            continue
        data = schema.load_json(path)
        changes = align_fields(data, index)
        if not changes:
            continue
        files += 1
        total += len(changes)
        name = os.path.relpath(path, units.REPO_ROOT)
        if args.write:
            errs = schema.validate(data, {m: units.nlines(m) for m in units.unit_of(path)[1]}) if path in args.fragment \
                else schema.validate(data, {m: units.nlines(m) for m in units.unit_of(os.path.relpath(path, units.REPO_ROOT))[1]})
            if errs:
                print(f"NOT written, validation failed: {name}: {errs[:2]}")
                continue
            schema.sort_data(data)
            schema.write_json(path, data)
            print(f"fixed {name}: {len(changes)} decl/impl")
        else:
            print(f"would fix {name}: {len(changes)} decl/impl")
            for c in changes[:4]:
                print("    ", c)
    print(f"{'fixed' if args.write else 'would fix'} {total} decl/impl in {files} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
