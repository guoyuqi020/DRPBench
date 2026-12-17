"""Audit share_list.json files against the confirmed annotation rules, as the analyser encodes them.

    python3 share_list_tool/audit_rules.py                 # report on the unreviewed units
    python3 share_list_tool/audit_rules.py --write         # apply what can be fixed mechanically
    python3 share_list_tool/audit_rules.py --all --json     # every unit, machine-readable

For every use that both the file and the analyser have on the same line, the ops are compared.
A difference is *fixed* only when it is one of the rule transitions below; anything else, and
every line the analyser itself could not resolve, is reported for review by reading the program.
Nothing else in the file is touched: resources, decl/impl, direct/indirect and uses the analyser
does not know about are left alone, and so are the review flags.

Fixed transitions (file -> analyser):
    pure_write        R+W or R  -> W      a pure write through a resource pointer
    add_write         R         -> R+W    read-modify-write or a synchronisation call through it
    addr_arg          R         -> A      the address is merely handed over (attribute objects)
    attr_write        A         -> W      pthread_*attr_init / set* write the attribute object
    alias_copy        R         -> R+A    the pointer's value is copied to another pointer
    chained           W         -> R+W     the middle of a chained assignment
    alias_copy_new    (absent)  -> R+A / A   an alias-creation line the file has no use for
    sync_via_pointer  (absent)  -> R+W     the synchronisation object reached through a resource pointer

Per-program reports for the review agents are written to share_list_tool/work/audit/.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import prepass
import schema
import units

WORK = prepass.WORK
UNRESOLVED = {"no_pointee", "pointer_from_call", "pointer_from_member", "double_deref", "deref_through_field"}
AUTO_NEW = {"alias_copy_new", "sync_via_pointer"}
RULE_TEXT = {
    "pure_write": "经资源指针的纯写：指针变量只记 W",
    "add_write": "读改写或同步操作：需要加上 W",
    "addr_arg": "地址只是交给函数：记 A",
    "attr_write": "属性对象被 *_attr_init/set* 写入：记 W",
    "alias_copy": "别名建立行：源指针是资源时记 R+A",
    "chained": "链式赋值的中间变量：记 R+W",
    "alias_copy_new": "别名建立行：被指向的资源缺一条 A（indirect）",
    "sync_via_pointer": "经资源指针调用同步接口：所指的同步对象缺一条 R+W（indirect）",
}


def _match(res, cands):
    if len(cands) == 1:
        return cands[0]
    same = [c for c in cands if c["impl"] == res.get("impl")]
    return same[0] if len(same) == 1 else None


def audit_unit(rel: str, data: dict) -> dict:
    """Findings of one single-file unit (the JSON ``data`` is modified in place by ``apply``)."""
    absf = os.path.join(units.REPO_ROOT, rel)
    a = prepass.analyse_program(absf, [absf])
    draft = a.share_list()
    flagged = {(x.get("file"), x.get("line")) for x in a.flags if x.get("kind") in UNRESOLVED}
    sync_names = {v.name for v in a.vars.values() if v.is_sync}
    by_key = collections.defaultdict(list)
    for r in draft:
        by_key[r["key"]].append(r)
    findings = []
    for res in data.get("share_list", []):
        cands = by_key.get(res["key"])
        if not cands:
            continue
        d = _match(res, cands)
        if not d:
            continue
        du = {(u["pos"][1], u["level"]): u for u in d["use"]}
        ju = {}
        for u in res.get("use", []):
            try:
                ju.setdefault((schema.parse_loc(u["line"])[1], u.get("level", 1)), u)
            except schema.SchemaError:
                continue
        for k in ju.keys() & du.keys():
            jops, aops = set(ju[k]["op"]), set(du[k]["op"])
            if jops == aops:
                continue
            f = {"key": res["key"], "line": k[0], "level": k[1], "file_ops": sorted(jops), "analyzer_ops": sorted(aops)}
            if (absf, k[0]) in flagged:
                f["rule"] = "unresolved_line"
            elif aops == {"W"} and jops in ({"R", "W"}, {"R"}):
                f["rule"] = "pure_write"
            elif aops == {"R", "W"} and jops == {"R"}:
                f["rule"] = "add_write"
            elif aops == {"A"} and jops == {"R"}:
                f["rule"] = "addr_arg"
            elif aops == {"W"} and jops == {"A"}:
                f["rule"] = "attr_write"
            elif aops == {"R", "A"} and jops == {"R"}:
                f["rule"] = "alias_copy"
            elif aops == {"R", "W"} and jops == {"W"}:
                f["rule"] = "chained"
            else:
                f["rule"] = "other"
            findings.append(f)
        for k in du.keys() - ju.keys():
            aops, direct = set(du[k]["op"]), du[k]["direct"]
            f = {"key": res["key"], "line": k[0], "level": k[1], "file_ops": [], "analyzer_ops": sorted(aops)}
            if (absf, k[0]) in flagged:
                f["rule"] = "unresolved_line"
            elif "A" in aops and aops <= {"R", "A"}:
                f["rule"] = "alias_copy_new"
            elif aops == {"R", "W"} and res["key"] in sync_names and not direct:
                f["rule"] = "sync_via_pointer"
            else:
                f["rule"] = "analyzer_only"
            f["direct"] = bool(direct)
            findings.append(f)
    return {
        "file": rel,
        "unresolved_lines": sorted({ln for (_f, ln) in flagged if ln is not None}),
        "macros": [m["name"] for m in _macros(absf, {v.name for v in a.vars.values()})],
        "escaped": sorted(a.escaped),
        "findings": findings,
    }


def _macros(absf: str, names: set) -> list:
    with open(absf, encoding="utf-8", errors="replace") as f:
        return prepass.macro_hints(f.read(), names)


def apply_findings(data: dict, report: dict) -> list[str]:
    """Apply the fixable findings to ``data``; returns what was changed."""
    fixes = [f for f in report["findings"] if f["rule"] in RULE_TEXT]
    if not fixes:
        return []
    index = collections.defaultdict(list)
    for res in data["share_list"]:
        index[res["key"]].append(res)
    rel = report["file"]
    changed = []
    for f in fixes:
        res = index.get(f["key"]) or []
        res = res[0] if len(res) == 1 else next((r for r in res if _uses_line(r, f["line"])), None)
        if res is None:
            continue
        loc = schema.loc(rel, f["line"])
        ops = schema.normalize_ops(f["analyzer_ops"])  # the file keeps the fixed order R, W, A
        if f["file_ops"]:
            for u in res["use"]:
                if u["line"] == loc and u.get("level", 1) == f["level"]:
                    u["op"] = list(ops)
            changed.append(f"{f['key']} L{f['line']}: {''.join(f['file_ops'])} -> {''.join(ops)} ({f['rule']})")
        else:
            schema.add_use(res, loc, ops, "direct" if f.get("direct") else "indirect", f["level"])
            changed.append(f"{f['key']} L{f['line']}: + {''.join(ops)} {'direct' if f.get('direct') else 'indirect'} ({f['rule']})")
    schema.sort_data(data)
    return changed


def _uses_line(res, line_no):
    loc_end = f":{line_no}"
    return any(isinstance(u.get("line"), str) and u["line"].endswith(loc_end) for u in res.get("use", []))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="every unit (default: those not reviewed)")
    ap.add_argument("--unit", action="append", default=[], help="source path (repeatable)")
    ap.add_argument("--write", action="store_true", help="apply the fixable transitions")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    targets = [os.path.relpath(u, units.REPO_ROOT) for u in args.unit]
    if args.all or not targets:
        for u in units.all_units():
            if units.is_dir_unit(u["json"]):
                continue  # analysed per program; handled in the review pass
            if not args.all and args.unit:
                continue
            p = os.path.join(units.REPO_ROOT, u["json"])
            if not os.path.exists(p):
                continue
            if not args.all and schema.load_json(p).get("reviewed"):
                continue
            targets.append(u["members"][0])
    os.makedirs(os.path.join(WORK, "audit"), exist_ok=True)
    rules = collections.Counter()
    per_file = collections.Counter()
    reports = []
    for rel in sorted(set(targets)):
        p = os.path.join(units.REPO_ROOT, units.unit_of(rel)[0])
        data = schema.load_json(p)
        report = audit_unit(rel, data)
        for f in report["findings"]:
            rules[f["rule"]] += 1
        if args.write:
            changed = apply_findings(data, report)
            if changed:
                errs = schema.validate(data, {rel: units.nlines(rel)})
                if errs:
                    report["apply_errors"] = errs[:5]
                else:
                    schema.write_json(p, data)
                    report["applied"] = changed
        out = os.path.join(WORK, "audit", rel + ".json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        reports.append(report)
    fixable = sum(v for k, v in rules.items() if k in RULE_TEXT)
    need_reading = sum(rules[k] for k in ("other", "analyzer_only", "unresolved_line"))
    summary = {
        "units": len(reports),
        "findings": dict(rules),
        "fixable": fixable,
        "need_reading": need_reading,
        "units_with_fixable": sum(1 for r in reports if any(f["rule"] in RULE_TEXT for f in r["findings"])),
        "units_with_unresolved_lines": sum(1 for r in reports if r["unresolved_lines"]),
        "units_with_macros": sum(1 for r in reports if r["macros"]),
        "units_with_escaped": sum(1 for r in reports if r["escaped"]),
        "units_clean": sum(1 for r in reports if not r["findings"] and not r["unresolved_lines"] and not r["macros"] and not r["escaped"]),
        "applied": sum(len(r.get("applied", [])) for r in reports),
        "apply_errors": sum(len(r.get("apply_errors", [])) for r in reports),
    }
    if args.json:
        print(json.dumps({"summary": summary, "reports": reports}, ensure_ascii=False, indent=1))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
