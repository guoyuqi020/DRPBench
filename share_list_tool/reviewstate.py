"""Whether a unit counts as reviewed.

The unit files record that they were reviewed (``reviewed`` / ``reviewed_at``); tools never rewrite
those flags.  A unit *counts* as reviewed only while the file was not changed since the review:

* Look at the latest commit that changed the file's annotations.  If that commit set the review
  time, it is the review itself and the unit counts as reviewed.  If it changed anything else in
  ``share_list``, the file was modified after its review and the unit is *stale*: reported as not
  reviewed, with ``changed_at`` telling when.
* Commits that only record confirmations (``confirmed``) are bookkeeping, like the review itself,
  and do not count as changes.
* Uncommitted changes count as changes, unless they only touch ``confirmations``.
* For the directory unit, each member is judged on its own resources and uses.

Only the time orders things here; no clock comparison is involved.  The scan is incremental:
the last commit examined is remembered (on disk, so a restart continues where it stopped) and
later calls only look at commits newer than that plus the uncommitted changes.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime

SUFFIX = ".share_list.json"
REVIEW_KEYS = ('"reviewed"', '"reviewed_at"', '"reviewed_members"')
CONFIRM_KEY = '"confirmed"'


def _git(repo_root: str, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True, errors="replace")
    return r.stdout if r.returncode == 0 else ""


def _parse_iso(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _key_of(line: str) -> str | None:
    """The JSON key a changed line (``+ "key": …``) belongs to."""
    body = line[1:].lstrip()
    for k in REVIEW_KEYS + (CONFIRM_KEY,):
        if body.startswith(k):
            return k
    return None


def change_kinds(old, new) -> set:
    """What a change does: any of ``'annotation'`` (share_list), ``'review'`` (review flags),
    ``'confirmation'`` (confirmed list)."""
    old, new = old or {}, new or {}
    kinds = set()
    if old.get("share_list") != new.get("share_list"):
        kinds.add("annotation")
    if any(old.get(k[1:-1]) != new.get(k[1:-1]) for k in REVIEW_KEYS):
        kinds.add("review")
    if old.get("confirmed") != new.get("confirmed"):
        kinds.add("confirmation")
    return kinds


def classify_change(old, new) -> str:
    """One word for a change: ``'review'`` when it records a review (even if it also changes the
    annotations, as "save and mark reviewed" does), ``'annotation'``, ``'confirmation'``, or ``'none'``."""
    kinds = change_kinds(old, new)
    if "review" in kinds:
        return "review"
    if "annotation" in kinds:
        return "annotation"
    return "confirmation" if "confirmation" in kinds else "none"


class ReviewState:
    """Per unit file: the latest commit that changed it and what that commit did."""

    def __init__(self, repo_root: str, pathspec: str = "sv-benchmarks/c", cache_path: str | None = None):
        self.repo_root = repo_root
        self.pathspec = pathspec
        self.cache_path = cache_path or os.path.join(repo_root, "share_list_tool", "work", "review_state.json")
        self._head: str | None = None
        self._files: dict[str, dict] = {}  # json path -> {"commit", "time", "kind"} of its latest commit
        self._dirty: set = set()
        self._members: dict[str, dict] = {}
        self._checked_at = 0.0
        self._load_cache()

    # ------------------------------------------------------------- scanning

    def _load_cache(self) -> None:
        try:
            with open(self.cache_path, encoding="utf-8") as f:
                c = json.load(f)
            if isinstance(c, dict) and isinstance(c.get("head"), str) and isinstance(c.get("files"), dict):
                self._head, self._files = c["head"], c["files"]
        except (OSError, ValueError):
            pass

    def _save_cache(self) -> None:
        os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
        tmp = self.cache_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"head": self._head, "files": self._files}, f)
        os.replace(tmp, self.cache_path)

    def _scan(self, rev_range: str) -> None:
        """Fold commits (newest first) into ``self._files``; a file keeps the first one seen."""
        # with --name-only git prints no patch under a custom format, so the path is taken from the diff header
        args = ["log", "--format=%x01%H%x02%aI", "-p", "--unified=0", "--no-merges"]
        if rev_range:
            args.append(rev_range)
        out = _git(self.repo_root, *args, "--", self.pathspec)
        commit = when = None
        names: list[str] = []
        changed: dict[str, list[str]] = {}
        current = None
        in_hunk = False
        seen: set = set()  # within one scan the newest commit touching a file wins

        def fold():
            for name in names:
                if not name.endswith(SUFFIX) or name in seen:
                    continue
                seen.add(name)
                lines = changed.get(name, [])
                kinds = {k for k in (_key_of(l) for l in lines) if k}
                if kinds & set(REVIEW_KEYS):
                    kind = "review"
                elif kinds == {CONFIRM_KEY}:
                    kind = "confirmation"
                elif kinds:
                    kind = "annotation"
                else:
                    kind = "unknown"  # no key starts a changed line: compare the file contents instead
                self._files[name] = {"commit": commit, "time": when, "kind": kind}

        for line in out.splitlines():
            if line.startswith("\x01"):
                fold()
                commit, when = line[1:].split("\x02", 1) if "\x02" in line[1:] else (line[1:], None)
                names, changed, current, in_hunk = [], {}, None, False
            elif line.startswith("diff --git "):
                in_hunk = False
                current = line.rsplit(" b/", 1)[-1] if " b/" in line else None
                if current and current.endswith(SUFFIX):
                    names.append(current)
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and current and (line[0] in "+-") and not line.startswith(("+++", "---")):
                changed.setdefault(current, []).append(line)
            elif line.startswith(("index ", "new file", "deleted file", "similarity", "rename ")):
                continue
        fold()
        for name, info in list(self._files.items()):
            if info["kind"] == "unknown" and info.get("commit"):
                info["kind"] = classify_change(self._version(info["commit"] + "~", name), self._version(info["commit"], name))

    def refresh(self, max_age: float = 2.0) -> None:
        """Bring the state up to date; rescans git at most every ``max_age`` seconds."""
        if time.time() - self._checked_at < max_age:
            return
        self._checked_at = time.time()
        head = _git(self.repo_root, "rev-parse", "HEAD").strip()
        if head != self._head:
            incremental = bool(self._head) and subprocess.run(
                ["git", "merge-base", "--is-ancestor", self._head, head], cwd=self.repo_root,
                capture_output=True).returncode == 0
            self._members = {}
            if incremental:
                self._scan(f"{self._head}..{head}")
            else:
                self._files = {}
                self._scan("")
            if head:
                self._head = head
                self._save_cache()
        status = _git(self.repo_root, "status", "--porcelain", "--", self.pathspec)
        self._dirty = {ln[3:].strip().strip('"') for ln in status.splitlines() if ln[3:].strip().strip('"').endswith(SUFFIX)}

    # -------------------------------------------------------------- queries

    def last_commit(self, json_rel: str) -> dict:
        self.refresh()
        return self._files.get(json_rel) or {}

    def is_dirty(self, json_rel: str) -> bool:
        self.refresh()
        return json_rel in self._dirty

    def _head_version(self, json_rel: str):
        text = _git(self.repo_root, "show", f"HEAD:{json_rel}")
        try:
            return json.loads(text)
        except ValueError:
            return None

    def of(self, json_rel: str, data: dict, members: list[str] | None = None) -> dict:
        """Review state of a unit: the file's, and for a directory unit each member's."""
        self.refresh()
        flag = bool(data.get("reviewed"))
        dirty = json_rel in self._dirty
        kinds = change_kinds(self._head_version(json_rel), data) if dirty else set()
        last = self._files.get(json_rel) or {}
        if dirty and kinds:
            # uncommitted edits: "save and mark reviewed" records the review together with the edits
            kind = "review" if "review" in kinds else "annotation" if "annotation" in kinds else "confirmation"
        else:
            kind = last.get("kind", "none")
        stale = flag and kind in ("annotation", "none", "unknown")
        out = {
            "reviewed": flag and not stale,
            "flag": flag,  # what the file records
            "stale": stale,
            "changed_at": last.get("time") if (stale and json_rel not in self._dirty) else None,
            "uncommitted": json_rel in self._dirty,
        }
        rm = data.get("reviewed_members") or {}
        if members and rm:
            per = self._member_states(json_rel, rm)
            if json_rel in self._dirty:
                for m in changed_members(self._head_version(json_rel), data):
                    if m in rm:
                        per[m] = {"reviewed": False, "stale": True, "changed_at": None}
            for m in members:
                per.setdefault(m, {"reviewed": False, "stale": False, "changed_at": None})
                per[m]["reviewed"] = m in rm and not per[m]["stale"]
            out["members"] = {m: per[m] for m in members}
            out["reviewed"] = all(per[m]["reviewed"] for m in members)
            out["stale"] = any(per[m]["stale"] for m in members)
        return out

    def _member_states(self, json_rel: str, reviewed_members: dict) -> dict:
        """Per member: whether a commit newer than the one recording its review touched its annotations."""
        if json_rel not in self._members:
            out: dict = {}
            touched: dict = {}  # member -> time of the newest commit that touched it after its review
            for line in _git(self.repo_root, "log", "--format=%H %aI", "--", json_rel).splitlines():
                parts = line.split(" ", 1)
                if len(parts) != 2:
                    continue
                commit, iso = parts
                old, new = self._version(commit + "~", json_rel), self._version(commit, json_rel)
                old_rm, new_rm = (old or {}).get("reviewed_members") or {}, (new or {}).get("reviewed_members") or {}
                done = set()
                for m in changed_members(old, new):
                    if m in out:
                        continue
                    if new_rm.get(m) == reviewed_members.get(m) and old_rm.get(m) != new_rm.get(m):
                        out[m] = {"stale": False, "changed_at": None}  # this commit is the review itself
                        done.add(m)
                    else:
                        touched.setdefault(m, iso)
                for m, at in touched.items():  # a commit recording the review closes the question for that member
                    if m in done and m not in out:
                        out[m] = {"stale": False, "changed_at": None}
                for m in reviewed_members:
                    # the member's review time was recorded here and nothing newer touched it afterwards
                    if m not in out and new_rm.get(m) == reviewed_members.get(m) and old_rm.get(m) != new_rm.get(m):
                        out[m] = {"stale": m in touched, "changed_at": touched.get(m)}
            for m in reviewed_members:
                out.setdefault(m, {"stale": m in touched, "changed_at": touched.get(m)})
            self._members[json_rel] = out
        return dict(self._members[json_rel])

    def _version(self, rev: str, json_rel: str):
        try:
            return json.loads(_git(self.repo_root, "show", f"{rev}:{json_rel}"))
        except ValueError:
            return None


def changed_members(old, new) -> set:
    """Members of a directory unit whose resources or uses differ between two versions of its file."""
    out: set = set()

    def index(d):
        return {(r.get("key"), r.get("decl")): r for r in (d or {}).get("share_list", []) if isinstance(r, dict)}

    def files_of(loc):
        if isinstance(loc, str) and ":" in loc:
            return {loc.rsplit(":", 1)[0].replace("DRPBench/", "", 1)}
        return set()

    oi, ni = index(old), index(new)
    for k in ni.keys() - oi.keys():
        out |= files_of(ni[k].get("decl"))
    for k in oi.keys() - ni.keys():
        out |= files_of(oi[k].get("decl"))
    for k in oi.keys() & ni.keys():
        a, b = oi[k], ni[k]
        if a.get("type") != b.get("type") or a.get("impl") != b.get("impl"):
            out |= files_of(b.get("decl"))
        au = {u.get("line"): u for u in a.get("use", [])}
        bu = {u.get("line"): u for u in b.get("use", [])}
        for line in bu.keys() ^ au.keys():
            out |= files_of(line)
        for line in bu.keys() & au.keys():
            if au[line].get("op") != bu[line].get("op") or au[line].get("type") != bu[line].get("type"):
                out |= files_of(line)
    return out
