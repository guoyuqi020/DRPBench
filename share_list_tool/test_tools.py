"""Tests for the share_list tooling.  Run with:  python3 -m pytest share_list_tool"""

from __future__ import annotations

import importlib
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import analyze
import prepass
import racemap
import schema
import units

MEMBER = "sv-benchmarks/c/pthread/bigshot_p.c"


def _loc(line):
    return f"DRPBench/{MEMBER}:{line}"


def _members():
    return {MEMBER: 47}


# ------------------------------------------------------------------ schema

def test_canonical_text_roundtrip():
    data = schema.new_data()
    res = schema.new_resource("v", ["heap", "global"], _loc(19), _loc(19))
    schema.add_use(res, _loc(29), ["W", "R"], "indirect")
    schema.add_use(res, _loc(29), ["R"], "direct")
    schema.add_use(res, _loc(23), ["W"], "direct")
    data["share_list"].append(res)
    schema.sort_data(data)
    text = schema.canonical_text(data)
    assert schema.parse_text(text)["share_list"][0]["use"] == [
        {"line": _loc(23), "op": ["W"], "type": "direct", "level": 1},
        {"line": _loc(29), "op": ["R", "W"], "type": "direct", "level": 1},
    ]
    assert "\n\n" not in text  # every use stays on one line, no stray blank lines


def test_validate_rejects_inconsistent_entries():
    data = schema.new_data()
    res = schema.new_resource("a", ["global"], _loc(10), _loc(10))
    schema.add_use(res, _loc(11), ["W"], "direct")
    field = schema.new_resource("a.b", ["global"], _loc(5), _loc(10))
    schema.add_use(field, _loc(11), ["W"], "direct")
    data["share_list"] += [res, field]
    assert schema.validate(data, _members()) == []
    field["use"][0]["level"] = 1
    assert any("level must be 2" in e for e in schema.validate(data, _members()))
    field["use"][0]["level"] = 2
    data["share_list"].remove(res)
    assert any("needs its parent resource" in e for e in schema.validate(data, _members()))
    data["share_list"].append(res)
    res["type"] = ["global", "static"]
    assert any("exactly one of" in e for e in schema.validate(data, _members()))
    res["type"] = ["heap"]
    assert any("exactly one of" in e for e in schema.validate(data, _members()))
    res["type"] = ["global"]
    res["use"][0]["op"] = ["W", "R"]
    assert any("op must be unique and ordered" in e for e in schema.validate(data, _members()))
    res["use"][0]["op"] = ["W"]
    field["decl"] = None  # a field whose type lives in a system header
    assert schema.validate(data, _members()) == []
    field["decl"] = "DRPBench/sv-benchmarks/c/nope.h:3"
    assert any("does not exist" in e for e in schema.validate(data, _members()))


def test_direct_pattern_matches_arrow_and_index_spellings():
    pat = schema.direct_pattern("a.b.c")
    assert pat.search("a->b.c = 1;") and pat.search("a [ i ] . b -> c ;") and pat.search("(*a).b.c")
    assert not pat.search("x->b.c") and not pat.search("ab.c") and not pat.search("a.bc")
    assert schema.canonical_key("data->shared.a") == "data.shared.a"
    assert schema.canonical_key("pc[port].x") == "pc.x"
    assert [schema.key_level(k) for k in ("a", "a.b", "a.b.c")] == [1, 2, 3]


# ------------------------------------------------------------------- units

def test_units_cover_every_source_file():
    us = units.all_units()
    assert len(us) == 1038
    assert sum(len(u["members"]) for u in us) == 1050
    dirs = [u for u in us if units.is_dir_unit(u["json"])]
    assert len(dirs) == 1 and len(dirs[0]["members"]) == 13
    assert units.unit_of(dirs[0]["members"][3]) == (units.LDV_JSON, dirs[0]["members"])
    assert units.unit_of(MEMBER) == (MEMBER + ".share_list.json", [MEMBER])


# ----------------------------------------------------------------- racemap

def test_line_map_handles_reordered_includes_and_split_statements():
    orig = '#include <stdlib.h>\n#include <pthread.h>\nint v;\nvoid f(void) { if (v) v = 1; }\n// comment\n'
    fmt = '#include <pthread.h>\n#include <stdlib.h>\nint v;\nvoid f(void)\n{\n    if (v)\n        v = 1;\n}\n'
    m = racemap.line_map(orig, fmt)
    assert m[3] == 3 and m[5] == 4 and m[6] == 4


def test_race_gt_is_mapped_to_original_lines():
    gt = racemap.RaceGT()
    if not gt.items:
        pytest.skip("dataset_cache.pkl not available")
    races = gt.mapped(MEMBER)
    assert [(r["A"], r["B"]) for r in races] == [([23], [29]), ([23], [29])]
    assert races[0]["fmt"] == {"A": [24], "B": [29]}
    assert gt.is_racing(MEMBER) and not gt.is_racing("sv-benchmarks/c/pthread/bigshot_s.c")


# ----------------------------------------------------------------- analyze

PROGRAM = r"""
#include <stdlib.h>
#include <pthread.h>
struct point { int x; int y; };
struct box { struct point p; int *data; pthread_mutex_t lock; };
struct box g;
int counter;
int *heap;
pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
void bump(int *v) { *v = *v + 1; }
void *worker(void *arg) {
  struct box *b = arg;
  b->p.x = 3;
  pthread_mutex_lock(&b->lock);
  return NULL;
}
int main(void) {
  pthread_t tid;
  struct box local;
  int shared;
  heap = malloc(4 * sizeof(int));
  *heap = 7;
  bump(&counter);
  g.p.y = counter;
  pthread_create(&tid, NULL, worker, &local);
  pthread_create(&tid, NULL, worker, &shared);
  pthread_mutex_lock(&m);
  return 0;
}
"""


def _analyse(tmp_path, text=PROGRAM):
    path = tmp_path / "t.c"
    path.write_text(text)
    a = analyze.Analysis(str(path), [str(path)])
    a.run()
    return {r["key"]: r for r in a.share_list()}


def _uses(res):
    level = schema.key_level(res["key"])
    return {u["pos"][1]: ("".join(sorted(u["op"])), "direct" if u["direct"] else "indirect")
            for u in res["use"] if u["level"] == level}


def test_analyzer_expands_struct_fields(tmp_path):
    res = _analyse(tmp_path)
    lines = PROGRAM.split("\n")
    g_py = next(i + 1 for i, l in enumerate(lines) if "g.p.y = counter;" in l)
    assert set(res) >= {"g", "g.p", "g.p.y", "counter", "heap", "m", "local", "local.p", "local.p.x", "local.lock"}
    assert "g.lock" not in res  # a field nobody accesses gets no resource
    assert _uses(res["g"]) == {g_py: ("W", "direct")}
    assert _uses(res["g.p"]) == {g_py: ("W", "direct")}
    assert _uses(res["g.p.y"]) == {g_py: ("W", "direct")}
    bump_body = next(i + 1 for i, l in enumerate(lines) if "void bump" in l)
    assert _uses(res["counter"]) == {g_py: ("R", "direct"), g_py - 1: ("A", "direct"), bump_body: ("RW", "indirect")}
    assert res["g.p.y"]["decl"][1] == next(i + 1 for i, l in enumerate(lines) if "struct point {" in l)
    assert res["g.p.y"]["impl"][1] == next(i + 1 for i, l in enumerate(lines) if "struct box {" in l)
    assert res["g.p"]["decl"][1] == next(i + 1 for i, l in enumerate(lines) if "struct box {" in l)
    assert res["g.p"]["impl"][1] == next(i + 1 for i, l in enumerate(lines) if "struct box g;" in l)


def test_analyzer_heap_pointer_and_library_effects(tmp_path):
    res = _analyse(tmp_path)
    lines = PROGRAM.split("\n")
    malloc_line = next(i + 1 for i, l in enumerate(lines) if "heap = malloc" in l)
    assert res["heap"]["type"] == ["global", "heap"]
    # `*heap = 7` is a pure write through the pointer: the pointer records W (loading it is not a read)
    assert _uses(res["heap"]) == {malloc_line: ("W", "direct"), malloc_line + 1: ("W", "direct")}


def test_analyzer_escaped_locals_and_thread_aliases(tmp_path):
    res = _analyse(tmp_path)
    lines = PROGRAM.split("\n")
    create_local = next(i + 1 for i, l in enumerate(lines) if "worker, &local" in l)
    create_shared = create_local + 1
    write = next(i + 1 for i, l in enumerate(lines) if "b->p.x = 3;" in l)
    lock = write + 1
    assert res["local"]["type"] == ["escape_local"]
    # line 12 copies arg into b: that hands on the address of what arg points to (A, indirect)
    assert _uses(res["local"]) == {12: ("A", "indirect"), create_local: ("A", "direct"), write: ("W", "indirect"), lock: ("RW", "indirect")}
    assert _uses(res["local.p.x"]) == {write: ("W", "indirect")}
    assert _uses(res["local.lock"]) == {lock: ("RW", "indirect")}
    assert res["shared"]["type"] == ["escape_local"]
    assert _uses(res["shared"]) == {12: ("A", "indirect"), create_shared: ("A", "direct")}
    assert "tid" not in res  # thread handles are not resources


# ----------------------------------------------------------------- prepass

def test_race_seeding_only_fills_uncovered_sides():
    data = schema.new_data()
    res = schema.new_resource("v", ["global"], _loc(19), _loc(19))
    schema.add_use(res, _loc(29), ["W"], "direct")
    data["share_list"].append(res)
    races = [{"shared_variable": "v", "key": "v", "A": [29, 23], "B": [29, 30]}]
    assert prepass.seed_race_gt(data, races, MEMBER) == []  # both sides have a covered alternative
    races = [{"shared_variable": "v", "key": "v", "A": [23], "B": [43]}]
    added = prepass.seed_race_gt(data, races, MEMBER)
    assert [a["line"] for a in added] == [23, 43] and all(a["status"] == "use_added" for a in added)
    races = [{"shared_variable": "nope", "key": "nope", "A": [23], "B": [43]}]
    assert prepass.seed_race_gt(data, races, MEMBER)[0]["status"] == "resource_missing"


# ------------------------------------------------------------------ server

def test_server_save_owns_review_state_and_validates(monkeypatch):
    server = importlib.import_module("server")
    app = server.App(dry_run=True)
    written = {}
    monkeypatch.setattr(server.schema, "write_json", lambda path, data: written.update({path: data}))
    unit = MEMBER + ".share_list.json"
    target = os.path.join(units.REPO_ROOT, unit)
    data = schema.new_data()
    data["reviewed"] = True  # the client cannot set this by itself
    body = {"unit": unit, "data": data}
    status, payload = app.save_unit(body)
    assert status == 200 and written[target]["reviewed"] is False and payload["job"]["state"] in ("queued", "done")
    status, payload = app.save_unit({**body, "mark_reviewed": [MEMBER]})
    assert status == 200 and written[target]["reviewed"] is True and written[target]["reviewed_at"]
    status, payload = app.save_unit({**body, "unmark_reviewed": [MEMBER]})
    assert status == 200 and written[target]["reviewed"] is False and written[target]["reviewed_at"] is None
    bad = schema.new_data()
    bad["share_list"].append({"key": "v", "type": ["global"], "decl": _loc(19), "impl": _loc(19),
                              "use": [{"line": _loc(9999), "op": ["W"], "type": "direct", "level": 1}]})
    status, payload = app.save_unit({"unit": unit, "data": bad})
    assert status == 400 and any("out of range" in e for e in payload["errors"])
    assert app.save_unit({"unit": "sv-benchmarks/c/nope.c", "data": data})[0] == 404


def test_server_highlights_each_line_separately():
    server = importlib.import_module("server")
    lines = server.highlight('int v; /* c\n still comment */ v = 1; "s"\n')
    assert len(lines) == 3 and "<span" in lines[0] and lines[1].endswith("</span>") and lines[2] == ""


NODES = r"""
#include <stdlib.h>
#include <pthread.h>
struct node { int *read; struct node *next; };
struct box { struct node *head; };
struct box q;
struct node *slots[4];
void init(void) {
  q.head = malloc(sizeof(struct node));
  slots[0] = malloc(sizeof(struct node));
}
void *worker(void *arg) {
  q.head->next = 0;
  slots[0]->next = q.head;
  return NULL;
}
int main(void) {
  pthread_t tid;
  init();
  pthread_create(&tid, NULL, worker, NULL);
  pthread_join(tid, NULL);
  return 0;
}
"""


def test_analyzer_follows_pointers_kept_in_fields_and_pointer_arrays(tmp_path):
    res = _analyse(tmp_path, NODES)
    lines = NODES.split("\n")
    init = next(i + 1 for i, l in enumerate(lines) if "q.head = malloc" in l)
    work = init + 4  # `q.head->next = 0;`: a pure write through the pointer field q.head
    assert res["q.head"]["type"] == ["global", "heap"]
    assert res["q.head.next"]["type"] == ["global", "heap"]
    assert res["slots"]["type"] == ["global", "heap"]
    assert res["slots.next"]["type"] == ["global", "heap"]
    assert _uses(res["q.head"]) == {init: ("W", "direct"), work: ("W", "direct"), work + 1: ("R", "direct")}
    assert _uses(res["q.head.next"]) == {work: ("W", "direct")}
    assert _uses(res["slots"]) == {init + 1: ("W", "direct"), work + 1: ("W", "direct")}  # `slots[0]->next = …`: pure write
    assert _uses(res["slots.next"]) == {work + 1: ("W", "direct")}
    assert res["q.head"]["decl"][1] == next(i + 1 for i, l in enumerate(lines) if "struct box {" in l)


def test_validator_flags_a_resource_that_does_not_exist(monkeypatch):
    validate = importlib.import_module("validate")
    path = os.path.join(units.REPO_ROOT, MEMBER + ".share_list.json")
    if not os.path.exists(path):
        pytest.skip("draft not generated")
    real = schema.load_json(path)
    fake = schema.new_data()
    fake["share_list"] = list(real["share_list"]) + [
        schema.new_resource("no_such_variable_anywhere", ["global"], _loc(19), _loc(19))
    ]
    monkeypatch.setattr(validate.schema, "load_json", lambda _p: fake)
    _errors, warnings, _info = validate.check_file(path, None)
    assert any("no such name in this unit" in w and "no_such_variable_anywhere" in w for w in warnings)
    assert not any("no such name" in w and " no_such" not in w and "no_such_variable" not in w for w in warnings)


def test_confirmed_list_is_validated():
    data = schema.new_data()
    data["confirmed"] = ["a", "a"]
    assert any("confirmed must be unique and sorted" in e for e in schema.validate(data, _members()))
    data["confirmed"] = ["b", "a"]
    assert any("confirmed must be unique and sorted" in e for e in schema.validate(data, _members()))
    data["confirmed"] = ["a", 1]
    assert any("confirmed must be a list of strings" in e for e in schema.validate(data, _members()))
    data["confirmed"] = ["A:v@DRPBench/x.c:3"]
    assert schema.validate(data, _members()) == []
    assert schema.parse_text(schema.canonical_text(data))["confirmed"] == ["A:v@DRPBench/x.c:3"]


def test_server_confirms_pending_items_when_a_file_is_marked_reviewed(monkeypatch):
    server = importlib.import_module("server")
    app = server.App(dry_run=True)
    written = {}
    monkeypatch.setattr(server.schema, "write_json", lambda path, data: written.update({path: data}))
    unit = MEMBER + ".share_list.json"
    data = schema.new_data()
    res = schema.new_resource("v", ["global"], _loc(19), _loc(19))
    schema.add_use(res, _loc(38), ["A"], "direct")
    data["share_list"].append(res)
    status, payload = app.save_unit({"unit": unit, "data": data})
    assert status == 200 and not payload["data"].get("confirmed")
    assert payload["todo"]["counts"]["a_uses"] == 1 and payload["todo"]["a_uses"][0]["id"] == "A:v@" + _loc(38)
    status, payload = app.save_unit({"unit": unit, "data": data, "mark_reviewed": [MEMBER]})
    assert status == 200 and payload["data"]["reviewed"] is True
    assert "A:v@" + _loc(38) in payload["data"]["confirmed"] and payload["todo"]["counts"]["a_uses"] == 0
    # confirmations the client sends are kept, sorted and deduplicated
    status, payload = app.save_unit({"unit": unit, "data": {**data, "confirmed": ["W:zzz", "W:aaa", "W:aaa"]}})
    assert payload["data"]["confirmed"] == ["W:aaa", "W:zzz"]
    # the list summary counts only what is still to confirm
    summary = app._unit_summary(units.all_units()[5], os.path.join(units.REPO_ROOT, unit))
    assert summary["a_uses"] == 0 and "_confirmed" in summary


def test_unit_summaries_are_json_serializable_before_and_after_the_warning_pass(monkeypatch):
    server = importlib.import_module("server")
    import json as _json
    app = server.App(dry_run=True)
    app._warn_stop.set()  # keep the background pass out of the test
    monkeypatch.setattr(app, "warnings_of", lambda _u: None)
    rows = [app.unit_summary(u) for u in units.all_units()]
    _json.loads(_json.dumps(rows))  # warnings not computed yet
    assert all(r["todo"] is None and r["warnings"] is None for r in rows)
    monkeypatch.setattr(app, "warnings_of", lambda _u: [])
    rows = [app.unit_summary(u) for u in units.all_units()]  # served from the summary cache
    _json.loads(_json.dumps(rows))
    assert all(r["todo"] == r["a_uses"] + r["uncertain"] + r["warnings"] for r in rows)


def test_analyzer_pointer_root_records_the_access_made_through_it(tmp_path):
    """The pointer variable that is a resource records the op of the access made through it."""
    res = _analyse(tmp_path, POINTER_ROOT)  # the raw string starts with a newline: `int g;` is line 2
    assert _uses(res["p"]) == {7: ("W", "direct"), 8: ("RW", "direct"), 9: ("R", "direct"), 10: ("AR", "direct")}
    assert _uses(res["q"]) == {10: ("W", "direct")}
    # g is reached through p: same ops, indirect; `q = p` hands on its address (A, indirect); `p = &g` is A
    assert _uses(res["g"]) == {3: ("A", "direct"), 7: ("W", "indirect"), 8: ("RW", "indirect"),
                               9: ("R", "indirect"), 10: ("A", "indirect")}
    assert _uses(res["a"]) == {11: ("W", "direct"), 12: ("W", "direct")}
    assert _uses(res["b"]) == {11: ("RW", "direct"), 12: ("R", "direct")}  # `a = b = 2`: b is written and handed on

POINTER_ROOT = r"""
int g;
int *p = &g;
int *q;
int a, b;
void f(void) {
  *p = 1;
  (*p)++;
  (void) *p;
  q = p;
  a = b = 2;
  a = b;
}
"""


def _git_repo(tmp_path):
    """An empty repository with one unit file not yet committed."""
    import subprocess
    root = tmp_path / "repo"
    os.makedirs(root / "sv-benchmarks" / "c" / "s")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return str(root), "sv-benchmarks/c/s/a.c.share_list.json"


def _commit(root, path, data):
    import subprocess
    with open(os.path.join(root, path), "w", encoding="utf-8") as f:
        json.dump(data, f)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "add", path], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "c"], cwd=root, check=True, env=env)


def _reviewed_data(reviewed=True, use_op="R", confirmed=None):
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    data = {"reviewed": reviewed, "reviewed_at": now if reviewed else None, "share_list": [
        {"key": "x", "type": ["global"], "decl": "DRPBench/sv-benchmarks/c/s/a.c:1", "impl": "DRPBench/sv-benchmarks/c/s/a.c:1",
         "use": [{"line": "DRPBench/sv-benchmarks/c/s/a.c:2", "op": [use_op], "type": "direct", "level": 1}]}]}
    if confirmed is not None:
        data["confirmed"] = confirmed
    return data


def _write(root, path, data):
    with open(os.path.join(root, path), "w", encoding="utf-8") as f:
        json.dump(data, f)


def test_review_state_follows_what_the_latest_commit_changed(tmp_path):
    """Reviewed while the latest commit that touched the annotations is the review itself."""
    import reviewstate
    root, path = _git_repo(tmp_path)
    cache = str(tmp_path / "cache.json")
    member = ["sv-benchmarks/c/s/a.c"]

    generated = _reviewed_data(reviewed=False)
    _commit(root, path, generated)
    reviewed = _reviewed_data()
    _commit(root, path, reviewed)  # the review: reviewed_at changes
    rs = reviewstate.ReviewState(root, cache_path=cache)
    assert rs.of(path, reviewed, member)["reviewed"] is True
    assert rs.of(path, generated, member)["reviewed"] is False  # the flag is what the file records

    # a commit that only records confirmations is bookkeeping, not a change of the annotations
    confirmed = _reviewed_data(confirmed=["W:abc"])
    _commit(root, path, confirmed)
    rs.refresh(max_age=0)  # incremental: only the new commit is looked at
    st = rs.of(path, confirmed, member)
    assert st["reviewed"] is True and st["stale"] is False

    # a commit that changes a use afterwards makes the unit stale: it counts as not reviewed
    changed = _reviewed_data(use_op="W", confirmed=["W:abc"])
    _commit(root, path, changed)
    rs.refresh(max_age=0)
    st = rs.of(path, changed, member)
    assert st["reviewed"] is False and st["flag"] is True and st["stale"] is True and st["changed_at"]

    # a fresh instance continues from the cached commit instead of rescanning the history
    rs2 = reviewstate.ReviewState(root, cache_path=cache)
    assert rs2._head == rs._head and rs2.of(path, changed, member)["stale"] is True
    assert reviewstate.ReviewState(root, cache_path=cache + ".missing").of(path, changed, member)["stale"] is True

    # marking again after the change makes it reviewed again
    again = _reviewed_data(use_op="W", confirmed=["W:abc"])
    again["reviewed_at"] = datetime.now().astimezone().isoformat(timespec="microseconds")  # a new review time
    _commit(root, path, again)
    rs.refresh(max_age=0)
    assert rs.of(path, again, member)["reviewed"] is True

    # uncommitted edits: a changed use counts, a new confirmation does not
    confirm_only = dict(again, confirmed=["W:abc", "A:x@DRPBench/sv-benchmarks/c/s/a.c:2"])
    _write(root, path, confirm_only)
    rs.refresh(max_age=0)
    st = rs.of(path, confirm_only, member)
    assert st["reviewed"] is True and st["uncommitted"] is True  # a new confirmation alone is not a change
    use_edit = dict(confirm_only, share_list=[dict(confirm_only["share_list"][0], use=[
        dict(confirm_only["share_list"][0]["use"][0], op=["RW"])])])
    _write(root, path, use_edit)
    st = rs.of(path, use_edit, member)
    assert st["reviewed"] is False and st["uncommitted"] is True and st["stale"] is True


def test_review_state_judges_each_member_of_a_directory_unit(tmp_path):
    import reviewstate
    root, path = _git_repo(tmp_path)
    a, b = "sv-benchmarks/c/s/a.c", "sv-benchmarks/c/s/b.c"
    def res(key, member, op):
        return {"key": key, "type": ["global"], "decl": f"DRPBench/{member}:1", "impl": f"DRPBench/{member}:1",
                "use": [{"line": f"DRPBench/{member}:2", "op": [op], "type": "direct", "level": 1}]}
    data = {"reviewed": True, "reviewed_at": None, "reviewed_members": {a: None, b: None},
            "share_list": [res("p", a, "R"), res("q", b, "R")]}
    _commit(root, path, data)
    time_of = datetime.now().astimezone()
    reviewed = json.loads(json.dumps(data))
    reviewed["reviewed_members"] = {a: time_of.isoformat(timespec="seconds"), b: time_of.isoformat(timespec="seconds")}
    _commit(root, path, reviewed)
    rs = reviewstate.ReviewState(root)
    assert rs.of(path, reviewed, [a, b])["reviewed"] is True
    edited = json.loads(json.dumps(reviewed))
    edited["share_list"][1]["use"][0]["op"] = ["W"]  # a change to member b only
    _commit(root, path, edited)
    rs.refresh(max_age=0)
    st = rs.of(path, edited, [a, b])
    assert st["members"][a]["reviewed"] is True and st["members"][b]["stale"] is True
    assert st["reviewed"] is False and st["stale"] is True
