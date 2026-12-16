"""Deterministic fix-ups applied to existing share_list.json files.

    python3 share_list_tool/fixups.py --all [--write]
    python3 share_list_tool/fixups.py --unit REL [REL ...] [--write]
    python3 share_list_tool/fixups.py --fragment PATH [--write]

Analysing agents decide many things by reading the source, so their output can
drift on points that are mechanical.  This tool recomputes those points from
the source and aligns the files with them:

* ``decl`` and ``impl`` of every resource the analyser also finds:
  ``decl`` is the first declaration (for an expanded field: the start line of
  the struct type that declares it), ``impl`` the definition (for a field: the
  declaration of the instance that contains it).  A resource the analyser does
  not find, for example one an agent added by hand, is left alone; when several
  same-named resources exist only an exact ``impl`` match is aligned.

With ``--restore-direct`` uses the analyser records as *direct* are put back when
they are missing from a resource that exists in the file: a direct access is a
static fact, so an agent must not drop it because the code looks unreachable.
Resources the file does not have are never resurrected.

Without ``--write`` nothing is modified; the differences are printed.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import prepass
import schema
import units
from racemap import RaceGT


def analysed_locations() -> dict[str, dict[str, list[dict]]]:
    """Per program: source path -> {key: [{decl, impl, direct, uses}]} for what the analyser finds.

    The index is per program on purpose: a bare key such as ``p.datum`` exists in many files.
    """
    index: dict[str, dict[str, list[dict]]] = {}

    def add(resources, rel_of, unit):
        for r in resources:
            rel = rel_of(r["decl"][0]) if r["decl"] else None
            index.setdefault(unit, {}).setdefault(r["key"], []).append({
                "decl": schema.loc(rel, r["decl"][1]) if r["decl"] else None,
                "impl": schema.loc(rel_of(r["impl"][0]), r["impl"][1]) if r["impl"] else None,
                "kind": r["type"][0],
                "direct": {schema.loc(rel_of(u["pos"][0]), u["pos"][1]): sorted(u["op"])
                           for u in r["use"] if u["direct"]},
                "uses": {schema.loc(rel_of(u["pos"][0]), u["pos"][1]): sorted(u["op"]) for u in r["use"]},
            })

    for u in units.all_units():
        if units.is_dir_unit(u["json"]):
            continue
        m = u["members"][0]
        a = prepass.analyse_program(os.path.join(units.REPO_ROOT, m), [os.path.join(units.REPO_ROOT, m)])
        add(a.share_list(), lambda _f, m=m: m, m)
    for main_abs, members in prepass.ldv_programs():
        a = prepass.analyse_program(main_abs, members)
        rels = {m: prepass.rel_of(m) for m in members}
        add(a.share_list(), lambda f, rels=rels: rels[f], prepass.rel_of(main_abs))
    return index


def program_of(path: str) -> str | None:
    """The source path whose analysis applies to ``path`` (a unit file or an LDV fragment)."""
    rel = os.path.normpath(path)
    if not os.path.isabs(rel):
        rel = os.path.normpath(os.path.join(units.REPO_ROOT, path))
    rel = os.path.relpath(rel, units.REPO_ROOT)
    if rel in units.all_unit_jsons():
        return units.unit_of(rel)[1][0]
    base = os.path.basename(path).replace(".fragment.json", "")
    for main_abs, _members in prepass.ldv_programs():
        if os.path.basename(main_abs) == base:
            return prepass.rel_of(main_abs)
    return None


def align_fields(data: dict, index: dict[str, list[dict]], unit: str) -> list[str]:
    """Align decl/impl of field resources in place; returns the changes made."""
    changes = []
    for res in data.get("share_list", []):
        cands = index.get(unit, {}).get(res["key"])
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


def _match(res: dict, cands: list):
    """The analyser's entry for ``res``; same-named locals need an exact impl match."""
    if len(cands) == 1:
        return cands[0]
    same = [c for c in cands if c["impl"] == res.get("impl")]
    return same[0] if len(same) == 1 else None


def restore_direct(data: dict, index: dict[str, list[dict]], unit: str) -> list[str]:
    """Put back direct uses the analyser found on resources that the file still has."""
    changes = []
    for res in data.get("share_list", []):
        cands = index.get(unit, {}).get(res["key"])
        if not cands:
            continue
        want = _match(res, cands)
        if not want:
            continue
        have = {u["line"] for u in res.get("use", []) if u.get("level") == schema.key_level(res["key"])}
        for line_loc, ops in sorted(want["direct"].items(), key=lambda kv: schema.parse_loc(kv[0])):
            if line_loc not in have:
                res.setdefault("use", []).append(
                    {"line": line_loc, "op": list(ops), "type": "direct", "level": schema.key_level(res["key"])}
                )
                changes.append(f"{res['key']}: + direct use {line_loc} {ops}")
    return changes


ATTR_TYPE_RE = re.compile(r"\bpthread_(?:mutex|cond|barrier|rwlock|spinlock)attr_t\b")


def align_ops(data: dict, index: dict[str, list[dict]], rel: str, unit: str) -> list[str]:
    """Align ``op`` with the analyser on the points where the rule is mechanical, for uses both find.

    * synchronisation attribute objects: the rule changed after some groups were processed;
    * a stray ``A`` next to a known effect (``scanf`` writes, it does not just take the address);
    * an ``R`` added to a store made through a parameter alias: reading the alias is not a
      read of the resource (skipped on lines the analyser itself flagged as unresolved).
    """
    changes = []
    hints = os.path.join(prepass.WORK, "hints", rel + ".json")
    try:
        with open(hints, encoding="utf-8") as f:
            names = json.load(f).get("names", {})
    except (OSError, ValueError):
        names = {}
    attr_roots = {n for n, entries in names.items()
                  if any(ATTR_TYPE_RE.search(str(e.get("type"))) for e in entries)}
    packet = os.path.join(prepass.WORK, "packets", rel + ".json")
    try:
        with open(packet, encoding="utf-8") as f:
            flagged = {fl.get("line") for fl in json.load(f).get("flags", [])}
    except (OSError, ValueError):
        flagged = set()
    for res in data.get("share_list", []):
        cands = index.get(unit, {}).get(res["key"])
        want = _match(res, cands) if cands else None
        if not want:
            continue
        root = res["key"].split(".")[0]
        for u in res.get("use", []):
            ops = want["uses"].get(u["line"])
            if ops is None or set(u["op"]) == set(ops):
                continue
            final, exact = set(u["op"]), set(ops)
            if root in attr_roots:
                u["op"] = list(ops)
            elif "A" in final and "A" not in exact and final - {"A"} == exact:
                u["op"] = list(ops)
            elif final == {"R", "W"} and exact == {"W"} and u.get("type") == "indirect" \
                    and schema.parse_loc(u["line"])[1] not in flagged:
                u["op"] = list(ops)
            else:
                continue
            changes.append(f"{res['key']}: {u['line'].rsplit(':', 1)[1]} op {sorted(final)} -> {ops}")
    return changes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--unit", action="append", default=[], help="source path (repeatable)")
    ap.add_argument("--fragment", action="append", default=[], help="LDV fragment file (repeatable)")
    ap.add_argument("--ops", action="store_true",
                    help="also align op with the analyser for synchronisation attribute objects, stray A, and stores through aliases")
    ap.add_argument("--restore-direct", action="store_true",
                    help="also put back direct uses the analyser found that are missing from the file")
    ap.add_argument("--write", action="store_true", help="apply the changes (default: only report)")
    args = ap.parse_args(argv)
    index = analysed_locations()
    targets = []
    if args.all:  # the LDV unit file is merged from its fragments and fixed through them
        targets = [os.path.join(units.REPO_ROOT, u["json"]) for u in units.all_units() if not units.is_dir_unit(u["json"])]
    targets += [os.path.join(units.REPO_ROOT, units.unit_of(rel)[0]) for rel in args.unit]
    targets += args.fragment
    total = files = 0
    for path in sorted(set(targets)):
        if not os.path.exists(path):
            continue
        data = schema.load_json(path)
        unit = program_of(path)
        if unit is None:
            print(f"skipped (no analysis for it): {os.path.relpath(path, units.REPO_ROOT)}")
            continue
        changes = align_fields(data, index, unit)
        if args.restore_direct:
            changes += restore_direct(data, index, unit)
        if args.ops:  # needs the hints and packet of one program
            changes += align_ops(data, index, unit, unit)
        if not changes:
            continue
        files += 1
        total += len(changes)
        name = os.path.relpath(path, units.REPO_ROOT)
        if args.write:
            members = units.unit_of(unit)[1]  # a fragment is validated against the whole directory unit
            errs = schema.validate(data, {m: units.nlines(m) for m in members})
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
