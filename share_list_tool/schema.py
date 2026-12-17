"""Schema of share_list.json: location format, validation, canonical formatting.

A resource is a named storage object (``a``) or an expanded struct field of one
(``a.b``, ``a.b.c``).  Every use carries the ``level`` of its key (``a`` is 1,
``a.b`` is 2, ...), so consumers can filter by expansion depth.
"""

from __future__ import annotations

import json
import os
import re
from hashlib import sha1

from units import PATH_PREFIX, REPO_ROOT

STORAGE_TYPES = ("global", "static", "escape_local")
EXTRA_TYPES = ("heap",)
ALL_TYPES = STORAGE_TYPES + EXTRA_TYPES
OPS = ("R", "W", "A")
USE_TYPES = ("direct", "indirect")
RESOURCE_KEYS = ("key", "type", "decl", "impl", "use")
USE_KEYS = ("line", "op", "type", "level")
TOP_KEYS = ("reviewed", "reviewed_at", "share_list", "reviewed_members", "confirmed")
_LOC_RE = re.compile(r"^DRPBench/(.+):(\d+)$")
# C identifiers as GCC accepts them ($ is allowed), joined with '.' for expanded struct fields
_KEY_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*(\.[A-Za-z_$][A-Za-z0-9_$]*)*$")
_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


class SchemaError(ValueError):
    pass


def _count_lines(path: str) -> int:
    with open(path, encoding="utf-8", errors="replace") as f:
        return sum(1 for _ in f)


# ----------------------------------------------------------------- locations

def loc(rel: str, line: int | None) -> str | None:
    """``DRPBench/<repo-relative path>:<line>`` (None stays None)."""
    if line is None:
        return None
    return f"{PATH_PREFIX}{rel}:{line}"


def parse_loc(value) -> tuple[str, int]:
    m = _LOC_RE.match(value) if isinstance(value, str) else None
    if not m:
        raise SchemaError(f"bad location format: {value!r}")
    return m.group(1), int(m.group(2))


# --------------------------------------------------------------------- keys

def key_level(key: str) -> int:
    """``a`` is level 1, ``a.b`` level 2, ``a.b.c`` level 3."""
    return key.count(".") + 1


def split_key(key: str) -> list[str]:
    """``a.b`` -> ``['a', 'b']``; an invalid key yields ``[]``."""
    return key.split(".") if isinstance(key, str) and _KEY_RE.match(key) else []


def canonical_key(expr: str) -> str:
    """Turn an access spelling into a key: ``a->b[i].c`` -> ``a.b.c``."""
    s = re.sub(r"\[[^\]]*\]", "", expr)
    s = re.sub(r"\s*->\s*", ".", s)
    s = re.sub(r"\s*\.\s*", ".", s)
    return s.strip()


_STRING_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\'')


def code_only(line: str) -> str:
    """The line without string and character literals (``"%d"`` must not count as the name ``d``)."""
    return _STRING_RE.sub('""', line)


def direct_pattern(key: str) -> re.Pattern | None:
    """Regex matching a source line that spells the key path itself.

    ``a.b`` matches ``a.b``, ``a->b``, ``a[i].b`` and ``(*p).b``-style spellings.
    """
    parts = split_key(key)
    if not parts:
        return None
    pat = r"(?<![\w.$])" + re.escape(parts[0]) + r"(?![\w$])"
    for f in parts[1:]:
        pat += r"(?:\s*(?:\[[^\]]*\]|\(|\)|\*))*\s*(?:\.|->)\s*" + re.escape(f) + r"(?![\w$])"
    return re.compile(pat)


# ------------------------------------------------------------------- helpers

def normalize_types(types) -> list[str]:
    """Storage tag first, then ``heap``; drop duplicates and unknown values."""
    out = [t for t in STORAGE_TYPES if t in types]
    if "heap" in types:
        out.append("heap")
    return out


def normalize_ops(ops) -> list[str]:
    return [o for o in OPS if o in ops]


def new_data(dir_unit: bool = False) -> dict:
    data = {"reviewed": False, "reviewed_at": None}
    if dir_unit:
        data["reviewed_members"] = {}
    data["share_list"] = []
    return data


def todo_id(kind: str, text: str) -> str:
    """Stable id of a to-confirm item (a validation warning or an analysis note)."""
    return f"{kind}:" + sha1(text.encode("utf-8")).hexdigest()[:12]


def confirmed_of(data: dict) -> set:
    """Ids of to-confirm items the reviewer has confirmed (stored in the file)."""
    c = data.get("confirmed")
    return set(c) if isinstance(c, list) else set()


def new_resource(key: str, types, decl: str | None, impl: str | None) -> dict:
    return {"key": key, "type": normalize_types(types), "decl": decl, "impl": impl, "use": []}


def add_use(res: dict, line_loc: str, ops, use_type: str, level: int | None = None) -> None:
    """Merge ``ops`` into the use at ``line_loc`` (direct wins over indirect).

    ``level`` defaults to the level of the resource key.
    """
    ops = normalize_ops(ops)
    if not ops:
        return
    if level is None:
        level = key_level(res["key"])
    for u in res["use"]:
        if u["line"] == line_loc and u.get("level", 1) == level:
            u["op"] = normalize_ops(u["op"] + ops)
            if use_type == "direct":
                u["type"] = "direct"
            return
    res["use"].append({"line": line_loc, "op": ops, "type": use_type, "level": level})


def remove_use(res: dict, line_loc: str) -> bool:
    before = len(res["use"])
    res["use"] = [u for u in res["use"] if u["line"] != line_loc]
    return len(res["use"]) != before


def sort_data(data: dict) -> dict:
    """Stable order: resources by (decl, key); uses by (path, line)."""
    for res in data["share_list"]:
        res["use"].sort(key=lambda u: parse_loc(u["line"]))
    data["share_list"].sort(key=lambda r: (r["decl"] or "", r["key"]))
    return data


# ---------------------------------------------------------------- validation

def validate(data, members: dict[str, int]) -> list[str]:
    """Return a list of error strings (empty when valid).

    ``members`` maps each member source path of the unit to its line count.
    """
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["top level must be an object"]
    for k in data:
        if k not in TOP_KEYS:
            errs.append(f"unknown top-level key: {k}")
    for k in ("reviewed", "reviewed_at", "share_list"):
        if k not in data:
            errs.append(f"missing top-level key: {k}")
    if not isinstance(data.get("reviewed"), bool):
        errs.append("reviewed must be true or false")
    ra = data.get("reviewed_at")
    if ra is not None and not (isinstance(ra, str) and _TIME_RE.match(ra)):
        errs.append("reviewed_at must be null or an ISO 8601 timestamp")
    conf = data.get("confirmed")
    if conf is not None:
        if not isinstance(conf, list) or not all(isinstance(c, str) for c in conf):
            errs.append("confirmed must be a list of strings")
        elif len(set(conf)) != len(conf) or conf != sorted(conf):
            errs.append("confirmed must be unique and sorted")
    rm = data.get("reviewed_members")
    if rm is not None:
        if not isinstance(rm, dict):
            errs.append("reviewed_members must be an object")
        else:
            for m, t in rm.items():
                if m not in members:
                    errs.append(f"reviewed_members: {m} is not a member of this unit")
                if not (isinstance(t, str) and _TIME_RE.match(t)):
                    errs.append(f"reviewed_members[{m}] must be an ISO 8601 timestamp")

    def check_line(value, what, tag) -> None:
        try:
            path, line = parse_loc(value)
        except SchemaError as e:
            errs.append(f"{tag}: {what}: {e}")
            return
        if path not in members:
            errs.append(f"{tag}: {what}: {path} is not a member of this unit")
        elif not 1 <= line <= members[path]:
            errs.append(f"{tag}: {what}: line {line} out of range in {path}")

    share_list = data.get("share_list")
    if not isinstance(share_list, list):
        errs.append("share_list must be a list")
        return errs
    keys = {r.get("key") for r in share_list if isinstance(r, dict)}
    seen = set()
    for i, res in enumerate(share_list):
        tag = f"share_list[{i}]"
        if not isinstance(res, dict):
            errs.append(f"{tag}: must be an object")
            continue
        for k in RESOURCE_KEYS:
            if k not in res:
                errs.append(f"{tag}: missing key {k}")
        for k in res:
            if k not in RESOURCE_KEYS:
                errs.append(f"{tag}: unknown key {k}")
        key = res.get("key")
        if not (isinstance(key, str) and key.strip()):
            errs.append(f"{tag}: key must be a non-empty string")
            continue
        if not _KEY_RE.match(key):
            errs.append(f"{tag}: key must look like name or name.field (use '.' for '->')")
            continue
        tag = f"resource {key!r}"
        types = res.get("type")
        if not (isinstance(types, list) and types and all(t in ALL_TYPES for t in types)):
            errs.append(f"{tag}: type must be a non-empty list from {ALL_TYPES}")
            continue
        if len([t for t in types if t in STORAGE_TYPES]) != 1:
            errs.append(f"{tag}: type needs exactly one of {STORAGE_TYPES}")
        if types != normalize_types(types):
            errs.append(f"{tag}: type must be ordered as {normalize_types(types)}")
        if "." in key and key.rsplit(".", 1)[0] not in keys:
            errs.append(f"{tag}: expanded field needs its parent resource {key.rsplit('.', 1)[0]!r}")
        ident = (key, res.get("decl"))
        if ident in seen:
            errs.append(f"{tag}: duplicate resource (same key and decl)")
        seen.add(ident)
        decl = res.get("decl")
        if decl is None:
            pass  # unknown: e.g. a field whose struct type is declared outside the repository
        elif not isinstance(decl, str):
            errs.append(f"{tag}: decl must be a location string or null")
        else:
            try:
                path, line = parse_loc(decl)
            except SchemaError as e:
                errs.append(f"{tag}: decl: {e}")
            else:
                # decl may point into a header of the repository; impl and use lines must be in the unit
                full = os.path.join(REPO_ROOT, path)
                if not os.path.exists(full):
                    errs.append(f"{tag}: decl: {path} does not exist")
                elif not 1 <= line <= _count_lines(full):
                    errs.append(f"{tag}: decl: line {line} out of range in {path}")
        impl = res.get("impl")
        if impl is not None:
            if not isinstance(impl, str):
                errs.append(f"{tag}: impl must be a location string or null")
            else:
                check_line(impl, "impl", tag)
        uses = res.get("use")
        if not isinstance(uses, list):
            errs.append(f"{tag}: use must be a list")
            continue
        level = key_level(key)
        lines = set()
        for j, u in enumerate(uses):
            utag = f"{tag} use[{j}]"
            if not isinstance(u, dict):
                errs.append(f"{utag}: must be an object")
                continue
            for k in USE_KEYS:
                if k not in u:
                    errs.append(f"{utag}: missing key {k}")
            for k in u:
                if k not in USE_KEYS:
                    errs.append(f"{utag}: unknown key {k}")
            if not isinstance(u.get("line"), str):
                errs.append(f"{utag}: line must be a location string")
            else:
                check_line(u["line"], "line", tag)
                if u["line"] in lines:
                    errs.append(f"{utag}: duplicate use line {u['line']}")
                lines.add(u["line"])
            ops = u.get("op")
            if not (isinstance(ops, list) and ops and all(o in OPS for o in ops)):
                errs.append(f"{utag}: op must be a non-empty list from {OPS}")
            elif len(set(ops)) != len(ops) or ops != normalize_ops(ops):
                errs.append(f"{utag}: op must be unique and ordered as {normalize_ops(ops)}")
            if u.get("type") not in USE_TYPES:
                errs.append(f"{utag}: type must be one of {USE_TYPES}")
            lv = u.get("level")
            if not (isinstance(lv, int) and not isinstance(lv, bool) and lv >= 1):
                errs.append(f"{utag}: level must be a positive integer")
            elif lv != level:
                errs.append(f"{utag}: level must be {level} for key {key!r}")
    return errs


# ------------------------------------------------------------- serialization

def _s(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _use_text(u: dict) -> str:
    return "{" + ", ".join(f'"{k}": {_s(u[k])}' for k in USE_KEYS) + "}"


def canonical_text(data: dict) -> str:
    """Pretty text with one use per line (keeps git diffs small)."""
    out = ["{\n"]
    head = [f'  "reviewed": {_s(data["reviewed"])}', f'  "reviewed_at": {_s(data["reviewed_at"])}']
    if "reviewed_members" in data:
        items = ", ".join(f"{_s(k)}: {_s(v)}" for k, v in sorted(data["reviewed_members"].items()))
        head.append("  \"reviewed_members\": {" + items + "}")
    if "confirmed" in data:
        head.append("  \"confirmed\": [" + ", ".join(_s(c) for c in data["confirmed"]) + "]")
    out.append(",\n".join(head))
    if not data["share_list"]:
        out.append(',\n  "share_list": []\n}')
        return "".join(out)
    out.append(',\n  "share_list": [\n')
    blocks = []
    for res in data["share_list"]:
        lines = ["    {"]
        for k in ("key", "type", "decl", "impl"):
            lines.append(f'      {_s(k)}: {_s(res[k])},')
        lines.append('      "use": [')
        if res["use"]:
            lines.append(",\n".join("        " + _use_text(u) for u in res["use"]))
        lines.append("      ]")
        lines.append("    }")
        blocks.append("\n".join(lines))
    out.append(",\n".join(blocks))
    out.append("\n  ]\n}")
    return "".join(out)


def parse_text(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise SchemaError(f"invalid JSON: {e}") from None


def load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return parse_text(f.read())


def write_json(path: str, data: dict) -> None:
    """Canonical text, written atomically."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(canonical_text(data) + "\n")
    os.replace(tmp, path)
