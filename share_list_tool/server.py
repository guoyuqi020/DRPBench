"""HTTP server for the share_list annotation UI.

    python3 share_list_tool/server.py [--host 127.0.0.1] [--port 8765] [--dry-run]

Serves the static UI from ``share_list_tool/web`` and a small JSON API (see
``API.md``).  Saving a unit validates it, writes the file atomically and queues
a single-file commit + push through ``gitpub.py``.  Only the Python standard
library and pygments are needed.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import schema
import units
import validate
from gitpub import Publisher
from racemap import RaceGT
from reviewstate import ReviewState

TOOL_DIR = os.path.join(units.REPO_ROOT, "share_list_tool")
WEB_DIR = os.path.join(TOOL_DIR, "web")
WORK = os.path.join(TOOL_DIR, "work")
BRANCH = "share-list-gt"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class App:
    """State shared by all request handlers."""

    def __init__(self, dry_run: bool):
        self.publisher = Publisher(units.REPO_ROOT, branch=BRANCH, dry_run=dry_run)
        self.gt = RaceGT(os.path.join(WORK, "race_gt.json"))
        self._source_cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()
        self._warn_cache: dict[str, tuple[float, int]] = {}
        self._summary_cache: dict[str, tuple[tuple, dict]] = {}
        self.reviews = ReviewState(units.REPO_ROOT)
        self._warn_thread: threading.Thread | None = None
        self._warn_stop = threading.Event()

    # ------------------------------------------------------------- data

    def races_for(self, members: list[str]) -> list[dict]:
        out = []
        for m in members:
            for race in self.gt.mapped(m):
                out.append({**race, "file": m})
        return out

    def notes_for(self, members: list[str]) -> list[dict]:
        out = []
        for m in members:
            notes = _read_json(os.path.join(WORK, "notes", m + ".json"))
            if isinstance(notes, dict):
                for item in notes.get("uncertain", []) or []:
                    if isinstance(item, dict):
                        out.append({"file": m, **item})
        return out

    def hints_for(self, members: list[str]) -> dict:
        return {m: _read_json(os.path.join(WORK, "hints", m + ".json")) for m in members}

    def flags_for(self, members: list[str]) -> list[dict]:
        """Places the pre-analysis could not resolve."""
        out = []
        for m in members:
            for fl in (_read_json(os.path.join(WORK, "hints", m + ".json")) or {}).get("flags", []) or []:
                if isinstance(fl, dict):
                    out.append({"file": m, "line": fl.get("line"), "kind": fl.get("kind"), "detail": fl.get("detail")})
        return out

    def todo_items(self, data, notes, warnings, flags) -> dict:
        """The to-confirm items of a unit.

        Every item carries a stable ``id`` and ``confirmed``.  Confirmations are stored in the
        unit file (``confirmed``), so an item stays confirmed once the reviewer dealt with it.
        """
        confirmed = schema.confirmed_of(data or {})
        items = {"a_uses": [], "notes": [], "warnings": [], "flags": []}
        for res in (data or {}).get("share_list", []):
            for u in res.get("use", []):
                if "A" in u.get("op", []):
                    items["a_uses"].append({"id": f"A:{res['key']}@{u['line']}", "key": res["key"],
                                            "line": u["line"], "op": u["op"], "level": u["level"]})
        for n in notes:
            core = {k: n[k] for k in ("key", "line", "issue") if k in n}
            items["notes"].append({**n, "id": schema.todo_id("N", json.dumps(core, ensure_ascii=False, sort_keys=True))})
        items["warnings"] = [{"id": schema.todo_id("W", w), "text": w} for w in warnings]
        for fl in flags:
            items["flags"].append({**fl, "id": f"F:{fl.get('kind')}@{fl.get('file')}:{fl.get('line')}"})
        for group in items.values():
            for it in group:
                it["confirmed"] = it["id"] in confirmed
        items["counts"] = {k: sum(1 for it in v if not it["confirmed"]) for k, v in items.items()}
        return items

    def warnings_of(self, unit: dict):
        """Validation warnings of a unit, or None while they are still being computed."""
        json_abs = os.path.join(units.REPO_ROOT, unit["json"])
        try:
            mtime = os.path.getmtime(json_abs)
        except OSError:
            return []
        hit = self._warn_cache.get(unit["json"])
        if hit and hit[0] == mtime:
            return hit[1]
        self._start_warn_thread()
        return None

    def _start_warn_thread(self) -> None:
        """One background thread keeps the warning counts of all units up to date."""
        with self._lock:
            if self._warn_thread is not None and self._warn_thread.is_alive():
                return
            self._warn_thread = threading.Thread(target=self._warn_loop, name="warnings", daemon=True)
            self._warn_thread.start()

    def _warn_loop(self) -> None:
        while not self._warn_stop.is_set():
            for unit in units.all_units():
                json_abs = os.path.join(units.REPO_ROOT, unit["json"])
                try:
                    mtime = os.path.getmtime(json_abs)
                except OSError:
                    continue
                if self._warn_stop.is_set():
                    return
                if unit["json"] in self._warn_cache and self._warn_cache[unit["json"]][0] == mtime:
                    continue
                _, warnings, _ = validate.check_file(json_abs, self.gt)
                self._warn_cache[unit["json"]] = (mtime, warnings)
                time.sleep(0.01)  # let request threads run: this is background work
            self._warn_stop.wait(5.0)

    def unit_summary(self, unit: dict) -> dict:
        """List-row data of a unit, cached until its JSON or notes files change."""
        json_abs = os.path.join(units.REPO_ROOT, unit["json"])
        try:
            stamp = (os.path.getmtime(json_abs),)
        except OSError:
            stamp = (None,)
        stamp += tuple(self._mtime(os.path.join(WORK, "notes", m + ".json")) for m in unit["members"])
        hit = self._summary_cache.get(unit["json"])
        if hit and hit[0] == stamp:
            summary, confirmed = dict(hit[1]), hit[2]
        else:
            summary = self._unit_summary(unit, json_abs)
            confirmed = summary.pop("_confirmed", set())  # not serialised: kept beside the cached summary
            self._summary_cache[unit["json"]] = (stamp, dict(summary), confirmed)
        pending_warn = None
        warnings = self.warnings_of(unit)
        if warnings is not None:
            pending_warn = sum(1 for w in warnings if schema.todo_id("W", w) not in confirmed)
        summary["warnings"] = pending_warn
        summary["todo"] = None if pending_warn is None else summary["a_uses"] + summary["uncertain"] + pending_warn
        # reviewed only while nothing changed the file since the review (commits made after it, or
        # uncommitted edits): such a unit is reported as not reviewed, with reviewed_stale set
        rs = self.reviews.of(unit["json"], _read_json(json_abs) or {}, unit["members"])
        summary["reviewed"] = bool(rs["reviewed"])
        summary["reviewed_stale"] = bool(rs["stale"])
        summary["changed_at"] = rs.get("changed_at")
        if rs.get("members"):
            summary["reviewed_members"] = [m for m, st in rs["members"].items() if st["reviewed"]]
        return summary

    @staticmethod
    def _mtime(path: str):
        try:
            return os.path.getmtime(path)
        except OSError:
            return None

    def _unit_summary(self, unit: dict, json_abs: str) -> dict:
        data = _read_json(json_abs)
        races = self.races_for(unit["members"])
        covered = 0
        if data is not None:
            index = {}
            for res in data.get("share_list", []):
                if isinstance(res, dict):
                    index.setdefault(res.get("key"), []).append(res)
            for race in races:
                ok = all(any(validate._has_use(index, race["key"], race["file"], ln) for ln in race[side]) for side in ("A", "B"))
                covered += ok
        # list badges count what is still to confirm: confirmed items (stored in the file) do not count
        todo = self.todo_items(data, self.notes_for(unit["members"]), [], [])
        return {
            "json": unit["json"],
            "members": unit["members"],
            "suite": unit["suite"],
            "dir_unit": units.is_dir_unit(unit["json"]),
            "exists": data is not None,
            "reviewed": bool(data and data.get("reviewed")),
            "reviewed_at": data.get("reviewed_at") if data else None,
            "reviewed_members": sorted((data or {}).get("reviewed_members", {})),
            "races": len(races),
            "races_covered": covered,
            "a_uses": todo["counts"]["a_uses"],
            "uncertain": todo["counts"]["notes"],
            "lines": sum(units.nlines(m) for m in unit["members"]),
            "_confirmed": schema.confirmed_of(data or {}),
        }

    def source(self, rel: str) -> dict:
        path = os.path.join(units.REPO_ROOT, rel)
        mtime = os.path.getmtime(path)
        with self._lock:
            hit = self._source_cache.get(rel)
        if hit and hit[0] == mtime:
            return hit[1]
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        html = highlight(text)
        payload = {"path": rel, "lines": html, "nlines": len(html)}
        with self._lock:
            self._source_cache[rel] = (mtime, payload)
            for old in list(self._source_cache)[:-40]:
                if old != rel:
                    del self._source_cache[old]
        return payload

    # ------------------------------------------------------------ saving

    def save_unit(self, body: dict) -> tuple[int, dict]:
        unit_path = body.get("unit")
        if not isinstance(unit_path, str):
            return 400, {"ok": False, "error": "missing unit"}
        json_rel, members = units.unit_of(unit_path)
        if json_rel not in {u["json"] for u in units.all_units()}:
            return 404, {"ok": False, "error": f"unknown unit {unit_path}"}
        data = body.get("data")
        if not isinstance(data, dict):
            return 400, {"ok": False, "error": "missing data"}
        data.setdefault("reviewed", False)
        data.setdefault("reviewed_at", None)
        # confirmations are kept when the client does not send them (an older client must not wipe them)
        existing = _read_json(os.path.join(units.REPO_ROOT, json_rel)) or {}
        if "confirmed" not in data and isinstance(existing.get("confirmed"), list):
            data["confirmed"] = list(existing["confirmed"])
        if isinstance(data.get("confirmed"), list):
            data["confirmed"] = sorted(set(data["confirmed"]))
        errors = schema.validate(data, {m: units.nlines(m) for m in members})
        if errors:
            return 400, {"ok": False, "error": "validation failed", "errors": errors}
        # review state is owned by the server, never by the edited JSON text
        data["reviewed"] = bool(existing.get("reviewed"))
        data["reviewed_at"] = existing.get("reviewed_at")
        if units.is_dir_unit(json_rel):
            rm = dict(existing.get("reviewed_members") or {})
            for m in body.get("mark_reviewed", []) or []:
                if m in members:
                    rm[m] = now_iso()
            for m in body.get("unmark_reviewed", []) or []:
                rm.pop(m, None)
            data["reviewed_members"] = rm
            data["reviewed"] = bool(members) and all(m in rm for m in members)
            times = sorted(rm.values())
            data["reviewed_at"] = times[-1] if data["reviewed"] else None
        else:
            if body.get("mark_reviewed"):
                data["reviewed"] = True
                data["reviewed_at"] = now_iso()
            elif body.get("unmark_reviewed"):
                data["reviewed"] = False
                data["reviewed_at"] = None
            # a reviewed file that is merely edited keeps its review time: the commit that follows
            # is newer than it, so the unit counts as changed since review (see reviewstate.py)
        if "reviewed_members" in data and not units.is_dir_unit(json_rel):
            del data["reviewed_members"]
        marking = bool(body.get("mark_reviewed"))
        if marking:
            # a reviewed file has nothing left to confirm: whatever is listed now counts as confirmed
            json_abs = os.path.join(units.REPO_ROOT, json_rel)
            _, warnings, _ = validate.check_file(json_abs, self.gt, data=data)
            todo = self.todo_items(data, self.notes_for(members), warnings, self.flags_for(members))
            pending = {it["id"] for k in ("a_uses", "notes", "warnings", "flags") for it in todo[k] if not it["confirmed"]}
            if pending:
                data["confirmed"] = sorted(set(data.get("confirmed") or []) | pending)
        if "confirmed" in data:
            data["confirmed"] = sorted(set(data["confirmed"]))
        schema.sort_data(data)
        schema.write_json(os.path.join(units.REPO_ROOT, json_rel), data)
        label = ""
        if body.get("mark_reviewed"):
            label = "reviewed" if not units.is_dir_unit(json_rel) else "reviewed " + ", ".join(body["mark_reviewed"])
        job = self.publisher.enqueue(json_rel, label)
        json_abs = os.path.join(units.REPO_ROOT, json_rel)
        _, warnings, _ = validate.check_file(json_abs, self.gt)
        todo = self.todo_items(data, self.notes_for(members), warnings, self.flags_for(members))
        self.reviews.refresh(max_age=0)  # the file just changed on disk: do not echo a verdict from before the write
        return 200, {"ok": True, "unit": json_rel, "data": data, "job": job, "todo": todo,
                     "review_state": self.reviews.of(json_rel, data, members)}


def highlight(text: str) -> list[str]:
    """One HTML fragment per source line (pygments, C lexer, no wrapping markup)."""
    try:
        from pygments import highlight as _hl
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import CLexer
    except ImportError:
        return [escape(l) for l in text.split("\n")]
    html = _hl(text, CLexer(stripnl=False, ensurenl=False), HtmlFormatter(nowrap=True))
    return html.split("\n")


def escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Handler(BaseHTTPRequestHandler):
    app: App = None  # set by serve()

    def log_message(self, fmt, *args):  # keep the console quiet
        if args and str(args[1]) not in ("200", "304"):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, payload, content_type="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _query(self) -> dict:
        q = parse_qs(urlparse(self.path).query)
        return {k: v[0] for k, v in q.items()}

    # ---------------------------------------------------------------- GET

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/units":
            return self._send(200, {"ok": True, "branch": self.app.publisher.current_branch(),
                                    "units": [self.app.unit_summary(u) for u in units.all_units()]})
        if url.path == "/api/unit":
            return self._get_unit(self._query().get("path", ""))
        if url.path == "/api/source":
            return self._get_source(self._query().get("path", ""))
        if url.path == "/api/jobs":
            return self._send(200, {"ok": True, "jobs": self.app.publisher.status()})
        return self._static(url.path)

    def _get_unit(self, path: str):
        try:
            json_rel, members = units.unit_of(path)
        except Exception:
            return self._send(400, {"ok": False, "error": f"bad path {path!r}"})
        if json_rel not in {u["json"] for u in units.all_units()}:
            return self._send(404, {"ok": False, "error": f"unknown file {path!r}"})
        json_abs = os.path.join(units.REPO_ROOT, json_rel)
        exists = os.path.exists(json_abs)
        errors, warnings, info = validate.check_file(json_abs, self.app.gt) if exists else ([], [], {"a_uses": 0})
        member = path if path in members else members[0]
        data = _read_json(json_abs) if exists else schema.new_data(units.is_dir_unit(json_rel))
        notes = self.app.notes_for(members)
        payload = {
            "ok": True, "unit": json_rel, "members": members, "member": member, "dir_unit": units.is_dir_unit(json_rel),
            "exists": exists, "data": data,
            "nlines": {m: units.nlines(m) for m in members},
            "races": self.app.races_for(members), "hints": self.app.hints_for(members),
            "notes": notes, "errors": errors, "warnings": warnings,
            "a_uses": info.get("a_uses", 0),
            # to-confirm items with stable ids and their confirmed state (kept in data.confirmed)
            "todo": self.app.todo_items(data, notes, warnings, self.app.flags_for(members)),
            # effective review state: reviewed only while the file was not changed since the review
            "review_state": self.app.reviews.of(json_rel, data, members),
        }
        return self._send(200, payload)

    def _get_source(self, path: str):
        if not os.path.isfile(os.path.join(units.REPO_ROOT, path or "")) or not path.endswith(".c"):
            return self._send(404, {"ok": False, "error": f"unknown source {path!r}"})
        return self._send(200, self.app.source(path))

    def _static(self, path: str):
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        full = os.path.normpath(os.path.join(WEB_DIR, name))
        if not full.startswith(WEB_DIR) or not os.path.isfile(full):
            return self._send(404, {"ok": False, "error": "not found"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            return self._send(200, f.read(), ctype)

    def do_POST(self):
        if urlparse(self.path).path != "/api/retry-push":
            return self._send(404, {"ok": False, "error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            job_id = int(body.get("job"))
        except (ValueError, UnicodeDecodeError, TypeError):
            return self._send(400, {"ok": False, "error": "body must be {\"job\": <id>}"})
        job = next((j for j in self.app.publisher.status() if j["id"] == job_id), None)
        if job is None:
            return self._send(404, {"ok": False, "error": f"no job {job_id}"})
        return self._send(200, {"ok": True, "job": self.app.publisher.enqueue(job["json"], "retry push", push_only=True)})

    # ---------------------------------------------------------------- PUT

    def do_PUT(self):
        if urlparse(self.path).path != "/api/unit":
            return self._send(404, {"ok": False, "error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError) as e:
            return self._send(400, {"ok": False, "error": f"bad request body: {e}"})
        status, payload = self.app.save_unit(body)
        return self._send(status, payload)


def serve(argv: list[str] | None = None) -> int:
    global WEB_DIR
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dry-run", action="store_true", help="validate and write files, but do not commit or push")
    ap.add_argument("--allow-any-branch", action="store_true", help="do not refuse to start on another branch")
    ap.add_argument("--web", default=WEB_DIR,
                    help="directory with the front end (index.html, app.js, style.css); a staged copy can be tried "
                         "without touching the live one, e.g. share_list_tool/web_next")
    args = ap.parse_args(argv)
    WEB_DIR = os.path.abspath(args.web)
    app = App(dry_run=args.dry_run)
    branch = app.publisher.current_branch()
    if branch != BRANCH and not (args.dry_run or args.allow_any_branch):
        print(f"refusing to start: current branch is {branch!r}; run on {BRANCH!r} "
              f"(or pass --allow-any-branch)", file=sys.stderr)
        return 2
    Handler.app = app
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    mode = "dry-run (no git)" if args.dry_run else f"commits and pushes {branch}"
    print(f"share_list annotation UI: http://localhost:{args.port}/  [{mode}]", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(serve())
