"""Validate share_list.json files.

    python3 share_list_tool/validate.py FILE.json ...     # specific unit files
    python3 share_list_tool/validate.py --unit REL ...    # by source path
    python3 share_list_tool/validate.py --all             # every unit
    python3 share_list_tool/validate.py --all --errors    # only report errors

Exit status is 1 when any file has a schema error.  Warnings never fail.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import schema
import units
from racemap import RaceGT

WORK = os.path.join(units.REPO_ROOT, "share_list_tool", "work")
KIND_TEXT = {
    "no_pointee": "解引用了目标未知的指针（经函数返回值或字段得到的指针）",
    "pointer_from_member": "指针取自结构体字段，其指向的对象未追踪",
    "pointer_from_call": "指针来自函数返回值，其指向的对象未追踪",
    "double_deref": "多级指针解引用，未追踪",
    "deref_through_field": "通过结构体里的指针字段访问，未追踪",
    "local_addr_stored": "局部变量的地址被存入其他对象，请确认是否逃逸",
    "deref_passed_as_pointer": "把解引用结果继续按指针传递，未追踪",
    "unknown_start_routine": "线程入口函数不是直接给出的函数名，未绑定其参数",
    "field_decl_unknown": "字段的声明位置无法确定",
}


def _line_numbers(use: dict) -> tuple[str, int]:
    return schema.parse_loc(use["line"])


def check_file(json_path: str, gt: RaceGT | None = None, data=None) -> tuple[list[str], list[str], dict]:
    """Return (errors, warnings, info) for one unit file.

    ``data`` replaces the file content when given (validating a version that is
    about to be written).
    """
    json_rel = os.path.relpath(json_path, units.REPO_ROOT)
    _, members = units.unit_of(json_rel)
    nlines = {m: units.nlines(m) for m in members}
    info = {"json": json_rel, "members": members, "races": 0, "races_covered": 0, "a_uses": 0}
    if data is None:
        try:
            data = schema.load_json(json_path)
        except (OSError, schema.SchemaError) as e:
            return [f"cannot read: {e}"], [], info
    errors = schema.validate(data, nlines)
    warnings: list[str] = []
    sources = {}
    for m in members:
        with open(os.path.join(units.REPO_ROOT, m), encoding="utf-8", errors="replace") as f:
            sources[m] = f.read().split("\n")
    index = {}
    for res in data.get("share_list", []):
        if isinstance(res, dict) and isinstance(res.get("key"), str):
            index.setdefault(res["key"], []).append(res)
    local_names: set[str] = set()  # locals and parameters declared anywhere in the unit (name collisions)
    known: set[str] = set()  # names the analyser found, including those produced by macro expansion
    for m in members:
        packet = os.path.join(WORK, "packets", m + ".json")
        if os.path.exists(packet):
            inv = _load_inventory(packet)
            local_names |= {v["name"] for v in inv if v.get("kind") in ("local", "param")}
            known |= {v["name"] for v in inv}
    unit_text = schema.code_only("\n".join("\n".join(lines) for lines in sources.values()))
    for res in data.get("share_list", []):
        if not isinstance(res, dict) or not isinstance(res.get("key"), str):
            continue
        root = res["key"].split(".")[0]
        if root not in known and not re.search(r"(?<![\w$])" + re.escape(root) + r"(?![\w$])", unit_text):
            warnings.append(f"{res['key']}: no such name in this unit (the resource does not exist in the source)")
        pat = schema.direct_pattern(res["key"])
        for u in res.get("use", []):
            if not isinstance(u, dict) or not isinstance(u.get("line"), str) or not _valid_loc(u["line"]):
                continue
            path, line = schema.parse_loc(u["line"])
            text = sources.get(path, [""])
            text = schema.code_only(text[line - 1]) if line - 1 < len(text) else ""
            if "A" in u.get("op", []):
                info["a_uses"] += 1
            if u.get("type") == "direct" and pat is not None and not pat.search(text):
                warnings.append(f"{res['key']}: line {os.path.basename(path)}:{line} is marked direct but does not spell the key")
            elif u.get("type") == "indirect" and pat is not None and pat.search(text):
                if res["key"].split(".")[0] not in local_names:
                    warnings.append(f"{res['key']}: line {os.path.basename(path)}:{line} is marked indirect but spells the key")
    # inventory from the pre-analysis packet: every global/static must be present
    for m in members:
        packet = os.path.join(WORK, "packets", m + ".json")
        if not os.path.exists(packet):
            continue
        inv = _load_inventory(packet)
        for v in inv:
            if v.get("kind") not in ("global", "static") or v.get("is_tls") or _is_handle(v.get("type")):
                continue
            name = v["name"]
            if not any(r.get("key") == name and _decl_line(r.get("decl")) == v.get("line") for r in index.get(name, [])):
                warnings.append(f"{name}: {v['kind']} variable declared at {os.path.basename(m)}:{v.get('line')} has no resource")
    # race ground truth must be covered
    if gt is not None:
        for m in members:
            for race in gt.mapped(m):
                info["races"] += 1
                ok = True
                for side in ("A", "B"):
                    # a label side lists alternative lines; any one of them counts as covered
                    if not any(_has_use(index, race["key"], m, line) for line in race[side]):
                        ok = False
                        warnings.append(
                            f"race GT not covered: {race['shared_variable']} ({side}) at any of "
                            f"{os.path.basename(m)}:{race[side]}"
                        )
                info["races_covered"] += ok
    return errors, warnings, info


def check_fragment(path: str) -> tuple[list[str], list[str], dict]:
    """Validate an LDV program fragment against the members of the directory unit."""
    _, members = units.unit_of(units.LDV_JSON)
    try:
        data = schema.load_json(path)
    except (OSError, schema.SchemaError) as e:
        return [f"cannot read: {e}"], [], {}
    return schema.validate(data, {m: units.nlines(m) for m in members}), [], {}


def _load_inventory(packet: str) -> list:
    try:
        with open(packet, encoding="utf-8") as f:
            inv = json.load(f).get("inventory", [])
    except (OSError, ValueError):
        return []
    return inv if isinstance(inv, list) else []


def _valid_loc(value) -> bool:
    try:
        schema.parse_loc(value)
        return True
    except schema.SchemaError:
        return False


def _decl_line(value) -> int | None:
    return schema.parse_loc(value)[1] if _valid_loc(value) else None


_HANDLE_TYPE_RE = re.compile(r"^\s*(?:const\s+)?pthread_t\s*(?:\*\s*)*(?:\[[^\]]*\]\s*)*$")


def _is_handle(type_spelling) -> bool:
    """pthread_t, pthread_t * and arrays of them hold thread handles, not shared data."""
    return isinstance(type_spelling, str) and bool(_HANDLE_TYPE_RE.match(type_spelling))


def _label_matches(resource_key: str, label_key: str, roots: set) -> bool:
    """Does ``resource_key`` denote the object a race label names?

    The label may be a field path of the resource (``data.shared.a`` for ``data``) or the resource
    a field path of the label. Race labels also use names that need interpreting: a field name of
    a heap node (``next`` for ``q.head.next``) or a variable that does not exist in the source
    (``ts->data`` for ``t->data``). Those are matched by the field part of the path, but only when
    the label's own root is not a resource of this unit.
    """
    if resource_key == label_key or label_key.startswith(resource_key + ".") or resource_key.startswith(label_key + "."):
        return True
    parts = label_key.split(".")
    if resource_key.split(".")[-len(parts):] == parts:
        return True
    if parts[0] in roots:
        return False
    tail = ".".join(parts[1:])
    field_path = resource_key.split(".")[1:]
    return field_path == parts[1:] or (bool(tail) and resource_key.endswith("." + tail))


def _has_use(index: dict, key: str, member: str, line: int) -> bool:
    roots = {k.split(".")[0] for k in index if isinstance(k, str)}
    return any(
        isinstance(u, dict) and _valid_loc(u.get("line")) and _line_numbers(u) == (member, line)
        for k, resources in index.items() if isinstance(k, str) and _label_matches(k, key, roots)
        for res in resources for u in res.get("use", [])
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="unit json files")
    ap.add_argument("--unit", action="append", default=[], help="source path (repeatable)")
    ap.add_argument("--all", action="store_true", help="validate every unit that has a json file")
    ap.add_argument("--fragment", action="append", default=[], help="LDV program fragment (repeatable)")
    ap.add_argument("--errors", action="store_true", help="only print errors and the summary")
    ap.add_argument("--normalize", action="store_true", help="rewrite valid files in the canonical format")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    targets = list(args.files)
    for rel in args.unit:
        targets.append(os.path.join(units.REPO_ROOT, units.unit_of(rel)[0]))
    if args.all:
        targets += [os.path.join(units.REPO_ROOT, u["json"]) for u in units.all_units()]
    fragments = sorted({os.path.abspath(f) for f in args.fragment})
    targets = sorted({os.path.abspath(t) for t in targets})
    n_err = n_warn = n_files = 0
    for frag in fragments:
        # a fragment covers the directory unit, so validate it with that unit's members
        errors, warnings, info = check_fragment(frag)
        n_files += 1
        n_err += len(errors)
        n_warn += len(warnings)
        print(f"{'ERROR' if errors else 'warning' if warnings else 'OK'} fragment {os.path.relpath(frag, units.REPO_ROOT)}: "
              f"{len(errors)} errors, {len(warnings)} warnings")
        for e in errors[:20]:
            print(f"  ERROR {e}")
        for w in warnings[:20]:
            print(f"  warning {w}")
    targets = [t for t in targets if t not in fragments]
    gt = RaceGT(os.path.join(WORK, "race_gt.json")) if os.path.exists(os.path.join(WORK, "race_gt.json")) else RaceGT()
    report = []
    for t in targets:
        if not os.path.exists(t):
            if args.all:
                continue
            print(f"MISSING  {os.path.relpath(t, units.REPO_ROOT)}")
            n_err += 1
            continue
        errors, warnings, info = check_file(t, gt)
        if args.normalize and not errors:
            data = schema.load_json(t)
            schema.sort_data(data)
            schema.write_json(t, data)
        n_files += 1
        n_err += len(errors)
        n_warn += len(warnings)
        report.append({**info, "errors": errors, "warnings": warnings})
        if not args.json:
            for e in errors:
                print(f"ERROR    {info['json']}: {e}")
            for w in warnings:
                if not args.errors:
                    print(f"warning {info['json']}: {w}")
    races = sum(r["races"] for r in report)
    covered = sum(r["races_covered"] for r in report)
    summary = {
        "files": n_files, "errors": n_err, "warnings": n_warn,
        "races": races, "races_covered": covered,
    }
    if args.json:
        print(json.dumps({"summary": summary, "files": report}, ensure_ascii=False, indent=1))
    else:
        print(f"{'FAILED' if n_err else 'OK'}: {n_files} files, {n_err} errors, {n_warn} warnings; "
              f"race GT covered {covered}/{races}")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
