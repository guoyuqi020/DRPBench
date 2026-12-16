"""Pre-analysis: draft share_list.json, an analysis packet and UI hints for every unit.

    python3 share_list_tool/prepass.py --all                 # every unit
    python3 share_list_tool/prepass.py --suite pthread-ext   # one suite
    python3 share_list_tool/prepass.py --file REL [REL ...]  # specific programs

For each program this runs the libclang analysis (``analyze.py``), optionally
symtool on a single-file copy of the program (shared-resource candidates and
name-level references), collects macro hints and the race ground truth in
original-line coordinates, and writes:

* the draft ``<file>.c.share_list.json`` -- only when the file does not exist
  yet (a reviewed or agent-corrected file is never overwritten; ``--force``
  replaces unreviewed drafts);
* ``share_list_tool/work/packets/<file>.c.json`` for the analysis agents;
* ``share_list_tool/work/hints/<file>.c.json`` for the annotation UI.

The directory unit ``ldv-linux-3.14-races`` is analysed per program; the
per-program fragments are merged into the single unit file by ``--merge-ldv``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze
import schema
import units
from racemap import RaceGT

TOOL = os.path.join(units.REPO_ROOT, "share_list_tool")
WORK = os.path.join(TOOL, "work")
SYMTOOL_BIN = os.environ.get("SYMTOOL_BIN", "/home/czile/symtool/.venv/bin/symtool")
LOCAL_BIN = "/home/czile/.local/opt/symtool-bin"
MACRO_DEF_RE = re.compile(r"^\s*#\s*define\s+([A-Za-z_]\w*)(\([^)]*\))?[ \t]*(.*)$")
IDENT_RE = re.compile(r"[A-Za-z_]\w*")
WRITE_RE = re.compile(r"(\+\+|--|[+\-*/%&|^]|<<|>>|)=(?!=)|(?<![=!<>])=(?!=)")


def rel_of(abs_path: str) -> str:
    return os.path.relpath(abs_path, units.REPO_ROOT)


def include_dirs_for(rel: str) -> list[str]:
    dirs = analyze.gcc_include_dirs()
    if rel.startswith(os.path.join(units.SRC_ROOT, "pthread-driver-races") + os.sep):
        dirs.append(os.path.join(units.REPO_ROOT, units.SRC_ROOT, "pthread-driver-races", "model"))
    return dirs


def local_includes(abs_file: str) -> list[str]:
    """Files in the same directory that the program includes with quotes."""
    out = []
    base = os.path.dirname(abs_file)
    # files under the LDV directory also include "model/..." relative to that directory's root
    roots = [base]
    ldv_root = os.path.join(units.REPO_ROOT, units.LDV_DIR)
    if abs_file.startswith(ldv_root + os.sep) and base != ldv_root:
        roots.append(ldv_root)
    with open(abs_file, encoding="utf-8", errors="replace") as f:
        for m in re.finditer(r'^\s*#\s*include\s*"([^"]+)"', f.read(), re.M):
            for root in roots:
                p = os.path.normpath(os.path.join(root, m.group(1)))
                if os.path.exists(p) and p != abs_file and p not in out:
                    out.append(p)
                    break
    return out


# ------------------------------------------------------------------ symtool

def _symtool_env() -> dict:
    env = dict(os.environ)
    if os.path.isdir(LOCAL_BIN):
        env["PATH"] = os.path.join(LOCAL_BIN, "bin") + os.pathsep + env.get("PATH", "")
        env["LD_LIBRARY_PATH"] = os.path.join(LOCAL_BIN, "usr/lib/x86_64-linux-gnu") + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    env["SYMTOOL_INDEX_ASYNC_AFTER_S"] = "600"
    env.pop("SYMTOOL_DB", None)
    return env


def symtool_available() -> bool:
    return bool(SYMTOOL_BIN) and os.path.exists(SYMTOOL_BIN)


def run_symtool(abs_file: str, symbols: list[str]) -> dict:
    """Index a single-file copy of the program and ask symtool for its view of it."""
    tag = hashlib.sha1(abs_file.encode()).hexdigest()[:16]
    repo = os.path.join(WORK, "symtool", "repos", tag)
    db = os.path.join(WORK, "symtool", "db")
    shutil.rmtree(repo, ignore_errors=True)
    os.makedirs(repo, exist_ok=True)
    copies = [abs_file] + local_includes(abs_file)
    for src in copies:
        dst = os.path.join(repo, os.path.basename(src))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    env = _symtool_env()

    def call(*args):
        try:
            r = subprocess.run([SYMTOOL_BIN, "--repo", repo, "--db", db, *args], capture_output=True, text=True, env=env,
                               cwd="/tmp", timeout=180)
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "message": str(e)[:200]}
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {"ok": False, "message": (r.stderr or r.stdout)[:200]}

    out = {"available": True}
    idx = call("index")
    if not idx.get("ok"):
        return {"available": True, "error": idx.get("message", "index failed")}
    share = call("get_share_list", os.path.basename(abs_file), "--detail", "1")
    out["share_list"] = [
        {k: e[k] for k in ("symbol", "key", "kind", "line", "sync", "writers", "involvement") if k in e}
        for e in share.get("results", [])
    ]
    refs = {}
    for sym in symbols[:12]:
        res = call("refs", sym)
        if res.get("ok"):
            refs[sym] = sorted({e["line"] for e in res.get("results", []) if isinstance(e.get("line"), int)})
    out["refs"] = refs
    return out


# -------------------------------------------------------------------- macros

def macro_hints(text: str, names: set[str]) -> list[dict]:
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        m = MACRO_DEF_RE.match(lines[i])
        if not m:
            i += 1
            continue
        start = i
        body = m.group(3)
        while body.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            body = body.rstrip()[:-1] + " " + lines[i]
        mentions = sorted({t for t in IDENT_RE.findall(body) if t in names and t != m.group(1)})
        if mentions or (m.group(2) and WRITE_RE.search(body)):
            out.append({
                "name": m.group(1), "line": start + 1, "function_like": bool(m.group(2)),
                "body": " ".join(body.split())[:300], "mentions": mentions,
            })
        i += 1
    for mac in out:
        pat = re.compile(r"(?<![\w.])" + re.escape(mac["name"]) + r"\b")
        mac["invoke_lines"] = [
            n + 1 for n, ln in enumerate(lines)
            if n + 1 != mac["line"] and not ln.lstrip().startswith("#") and pat.search(_strip_comments(ln))
        ]
    return out


def _strip_comments(line: str) -> str:
    return re.sub(r"//.*$", "", line)


# -------------------------------------------------------------------- draft

def draft_data(resources: list[dict], rel: str, escaped: dict, flags: list[dict]) -> tuple[dict, dict]:
    """Convert analyzer output into schema format for a single-file unit."""
    data = schema.new_data()
    meta = {"escaped": dict(escaped)}
    for r in resources:
        res = schema.new_resource(r["key"], r["type"], schema.loc(rel, r["decl"][1]) if r["decl"] else None,
                                  schema.loc(rel, r["impl"][1]) if r["impl"] else None)
        for u in r["use"]:
            schema.add_use(res, schema.loc(rel, u["pos"][1]), u["op"], "direct" if u["direct"] else "indirect", u["level"])
        data["share_list"].append(res)
    schema.sort_data(data)
    return data, meta


def seed_race_gt(data: dict, races: list[dict], rel: str) -> list[dict]:
    """Make sure every labelled race access has a use on its resource; report what was added."""
    added = []
    index = {}
    for res in data["share_list"]:
        index.setdefault(res["key"], []).append(res)

    def covered(key, line):
        loc_ = schema.loc(rel, line)
        return any(u["line"] == loc_ and u["level"] == schema.key_level(k)
                   for k in _prefixes(key) for res in index.get(k, []) for u in res["use"])

    root = os.path.join(units.REPO_ROOT, rel)
    with open(root, encoding="utf-8", errors="replace") as f:
        lines = f.read().split("\n")
    for race in races:
        for side in ("A", "B"):
            # the label lists alternative lines; only seed when none of them has a use
            if not race[side] or any(covered(race["key"], ln) for ln in race[side]):
                continue
            name = race["key"].split(".")[0]
            spelled = [ln for ln in race[side] if ln - 1 < len(lines) and re.search(r"\b" + re.escape(name) + r"\b", lines[ln - 1])]
            line = (spelled or race[side])[-1]
            key = next((k for k in _prefixes(race["key"]) if k in index), None)
            if key is None:
                added.append({"side": side, "lines": race[side], "key": race["key"], "status": "resource_missing"})
                continue
            for res in index[key]:
                schema.add_use(res, schema.loc(rel, line), ("R", "W"), "indirect", schema.key_level(key))
            added.append({"side": side, "line": line, "key": key, "status": "use_added"})
    schema.sort_data(data)
    return added


def _prefixes(key: str) -> list[str]:
    parts = key.split(".")
    return [key] + [".".join(parts[:i]) for i in range(len(parts) - 1, 0, -1)]


def inventory_of(analysis: analyze.Analysis) -> list[dict]:
    return sorted(analysis.vars.values(), key=lambda v: (v.file, v.line, v.name))


def hints_of(analysis: analyze.Analysis, rel: str, flags: list[dict]) -> dict:
    names = {}
    for v in analysis.vars.values():
        names.setdefault(v.name, []).append({
            "kind": v.kind, "line": v.line, "function": None if v.scope == "file" else v.scope,
            "type": v.type, "ptr": v.is_ptr, "array": v.is_array, "sync": v.is_sync,
        })
    access = {}
    for (obj, fields, f, line), ops in analysis.raw.items():
        vid = obj[1]
        v = analysis.vars[vid]
        key = ".".join([v.name] + [x[0] for x in fields])
        entry = access.setdefault(str(line), {}).setdefault(key, {"op": set(), "direct": False})
        entry["op"] |= set(ops)
        if (obj, fields, f, line) in analysis.raw_direct:
            entry["direct"] = True
    return {
        "names": names,
        "access": {ln: {k: {"op": sorted(e["op"]), "direct": e["direct"]} for k, e in d.items()} for ln, d in access.items()},
        "flags": [{"line": x["line"], "kind": x["kind"], "detail": x["detail"]} for x in flags],
    }


def _load(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def analyse_program(main_abs: str, member_abs: list[str]) -> analyze.Analysis:
    dirs = include_dirs_for(rel_of(main_abs))
    ldv_root = os.path.join(units.REPO_ROOT, units.LDV_DIR)
    if main_abs.startswith(ldv_root + os.sep):
        dirs.append(ldv_root)
    a = analyze.Analysis(main_abs, member_abs, dirs)
    a.run()
    return a


def process_single(rel: str, gt: RaceGT, use_symtool: bool, force: bool) -> dict:
    abs_file = os.path.join(units.REPO_ROOT, rel)
    a = analyse_program(abs_file, [abs_file])
    resources = a.share_list()
    data, meta = draft_data(resources, rel, a.escaped, a.flags)
    races = gt.mapped(rel)
    seeds = seed_race_gt(data, races, rel)
    with open(abs_file, encoding="utf-8", errors="replace") as f:
        text = f.read()
    names = {v.name for v in a.vars.values()}
    macros = macro_hints(text, names)
    sym = {}
    if use_symtool and symtool_available():
        race_names = sorted({r["key"].split(".")[0] for r in races})
        sym = run_symtool(abs_file, race_names)
    else:
        # keep the symtool evidence of an earlier run
        prev = os.path.join(WORK, "packets", rel + ".json")
        if os.path.exists(prev):
            sym = _load(prev).get("symtool", {})
    packet = {
        "file": rel, "nlines": len(text.split("\n")), "parse_errors": a.errors[:20],
        "inventory": [v.info() for v in inventory_of(a)],
        "escaped": meta["escaped"], "flags": a.flags, "macros": macros,
        "race_gt": races, "race_seeds": seeds, "symtool": sym,
        "draft_resources": len(data["share_list"]), "draft_uses": sum(len(r["use"]) for r in data["share_list"]),
    }
    write_json(os.path.join(WORK, "packets", rel + ".json"), packet)
    write_json(os.path.join(WORK, "hints", rel + ".json"), hints_of(a, rel, a.flags))
    json_path = os.path.join(units.REPO_ROOT, units.unit_of(rel)[0])
    written = False
    if not os.path.exists(json_path) or force:
        try:
            existing = schema.load_json(json_path) if os.path.exists(json_path) else None
        except (OSError, schema.SchemaError):
            existing = None
        if existing is None or not existing.get("reviewed"):
            schema.write_json(json_path, data)
            written = True
    return {"file": rel, "resources": len(data["share_list"]), "uses": packet["draft_uses"], "flags": len(a.flags),
            "races": len(races), "seeds": len(seeds), "draft_written": written}


# ---------------------------------------------------------------------- ldv

def ldv_programs() -> list[tuple[str, list[str]]]:
    """(main file, member files reachable through quoted includes) for each LDV program."""
    base = os.path.join(units.REPO_ROOT, units.LDV_DIR)
    out = []
    for root, _, files in os.walk(base):
        for name in files:
            if not name.endswith(".c") or os.path.basename(root) == "model":
                continue
            main = os.path.join(root, name)
            members, stack = [main], [main]
            while stack:
                for inc in local_includes(stack.pop()):
                    if inc not in members:
                        members.append(inc)
                        stack.append(inc)
            out.append((main, [m for m in members if m.endswith(".c")]))
    return sorted(out)


def process_ldv(gt: RaceGT, force: bool) -> list[dict]:
    results = []
    frags = []
    for main_abs, members in ldv_programs():
        rel = rel_of(main_abs)
        a = analyse_program(main_abs, members)
        resources = a.share_list()
        frag = schema.new_data()
        rel_map = {m: rel_of(m) for m in members}
        for r in resources:
            res = schema.new_resource(r["key"], r["type"],
                                      schema.loc(rel_map[r["decl"][0]], r["decl"][1]) if r["decl"] else None,
                                      schema.loc(rel_map[r["impl"][0]], r["impl"][1]) if r["impl"] else None)
            for u in r["use"]:
                schema.add_use(res, schema.loc(rel_map[u["pos"][0]], u["pos"][1]), u["op"],
                               "direct" if u["direct"] else "indirect", u["level"])
            frag["share_list"].append(res)
        frag["share_list"].sort(key=lambda r: (r["decl"] or "", r["key"]))
        frags.append(frag)
        by_file = {}
        for v in inventory_of(a):
            by_file.setdefault(v.file, []).append(v.info())
        flags_by_file = {}
        for x in a.flags:
            flags_by_file.setdefault(x["file"], []).append(x)
        for m in members:
            mrel = rel_of(m)
            with open(m, encoding="utf-8", errors="replace") as f:
                text = f.read()
            packet = {
                "file": mrel, "program": rel, "nlines": len(text.split("\n")), "parse_errors": a.errors[:20],
                "inventory": by_file.get(m, []), "escaped": {k: v for k, v in a.escaped.items() if k.startswith(m + ":")},
                "flags": flags_by_file.get(m, []), "macros": macro_hints(text, {v.name for v in a.vars.values()}),
                "race_gt": [], "race_seeds": [], "symtool": {}, "draft_resources": len(resources),
            }
            write_json(os.path.join(WORK, "packets", mrel + ".json"), packet)
        write_json(os.path.join(WORK, "ldv", os.path.basename(main_abs) + ".fragment.json"), frag)
        results.append({"file": rel, "resources": len(resources), "flags": len(a.flags), "parse_errors": len(a.errors)})
    merged = merge_fragments(frags)
    json_path = os.path.join(units.REPO_ROOT, units.LDV_JSON)
    if not os.path.exists(json_path) or force:
        existing = None
        if os.path.exists(json_path):
            try:
                existing = schema.load_json(json_path)
            except (OSError, schema.SchemaError):
                existing = None
        if existing is None or not existing.get("reviewed"):
            schema.write_json(json_path, merged)
    return results


def merge_fragments(frags: list[dict]) -> dict:
    merged = schema.new_data(dir_unit=True)
    index = {}
    for frag in frags:
        for res in frag["share_list"]:
            key = (res["key"], res["decl"])
            if key not in index:
                clone = schema.new_resource(res["key"], res["type"], res["decl"], res["impl"])
                merged["share_list"].append(clone)
                index[key] = clone
            target = index[key]
            for u in res["use"]:
                schema.add_use(target, u["line"], u["op"], u["type"], u["level"])
    schema.sort_data(merged)
    return merged


def merge_ldv_cli() -> None:
    frag_dir = os.path.join(WORK, "ldv")
    frags = []
    for name in sorted(os.listdir(frag_dir)):
        if name.endswith(".fragment.json"):
            frags.append(schema.load_json(os.path.join(frag_dir, name)))
    schema.write_json(os.path.join(units.REPO_ROOT, units.LDV_JSON), merge_fragments(frags))
    print(f"merged {len(frags)} fragments into {units.LDV_JSON}")


# ---------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--suite", action="append", default=[])
    ap.add_argument("--file", action="append", default=[])
    ap.add_argument("--force", action="store_true", help="overwrite existing unreviewed drafts")
    ap.add_argument("--no-symtool", action="store_true")
    ap.add_argument("--symtool-workers", type=int, default=6)
    ap.add_argument("--merge-ldv", action="store_true", help="only merge the LDV fragments into the unit file")
    ap.add_argument("--skip-ldv", action="store_true", help="do not re-analyse the LDV directory unit (slow)")
    ap.add_argument("--exclude-from", help="JSON list of source paths to leave untouched (already corrected by hand or by agents)")
    args = ap.parse_args(argv)
    os.makedirs(WORK, exist_ok=True)
    if args.merge_ldv:
        merge_ldv_cli()
        return 0
    gt = RaceGT(os.path.join(WORK, "race_gt.json"))
    if not os.path.exists(os.path.join(WORK, "race_gt.json")):
        gt.save_cache()
    files = []
    if args.all:
        files = [m for u in units.all_units() for m in u["members"] if not units.is_dir_unit(u["json"])]
    files += [f for f in args.file]
    for s in args.suite:
        files += [m for m in units.all_c_files() if os.path.relpath(m, units.SRC_ROOT).split(os.sep)[0] == s
                  and not m.startswith(units.LDV_DIR + os.sep)]
    if args.exclude_from:
        with open(args.exclude_from, encoding="utf-8") as f:
            skip = {os.path.normpath(x) for x in json.load(f)}
        files = [x for x in files if x not in skip]
    files = sorted({os.path.normpath(f) for f in files})
    if not symtool_available():
        print("note: symtool not found (set SYMTOOL_BIN); proceeding without it", file=sys.stderr)
    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.symtool_workers)) as pool:
        for res in pool.map(lambda rel: process_single(rel, gt, not args.no_symtool, args.force), files):
            results.append(res)
            if len(results) % 50 == 0:
                print(f"  ... {len(results)}/{len(files)}", file=sys.stderr)
    touched = sorted({os.path.relpath(f, units.SRC_ROOT).split(os.sep)[0] for f in files})
    if (args.all or "ldv-linux-3.14-races" in args.suite) and not args.skip_ldv:
        results += process_ldv(gt, args.force)
    n_err = sum(1 for r in results if r.get("parse_errors"))
    print(f"prepass: {len(results)} files, {n_err} with parse errors, drafts written for "
          f"{sum(1 for r in results if r.get('draft_written'))} files")
    for r in results:
        if r.get("parse_errors"):
            print(f"  parse errors: {r['file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
