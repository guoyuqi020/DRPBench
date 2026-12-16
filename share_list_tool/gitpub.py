"""Commit and push share_list.json files, one file per commit.

A single background thread serves a FIFO queue so that git is never run twice
at the same time.  Each job commits exactly one unit file (pathspec commit,
so unrelated staged changes are left alone) and pushes the branch.  The commit
message carries no co-author trailer.
"""

from __future__ import annotations

import itertools
import os
import re
import subprocess
import threading
import time


class Publisher:
    def __init__(self, repo_root: str, branch: str = "share-list-gt", remote: str = "origin", dry_run: bool = False):
        self.repo_root = repo_root
        self.branch = branch
        self.remote = remote
        self.dry_run = dry_run
        self.jobs: list[dict] = []
        self._ids = itertools.count(1)
        self._cv = threading.Condition()
        self._thread = threading.Thread(target=self._loop, name="gitpub", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------- public

    def current_branch(self) -> str:
        r = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=self.repo_root,
                           capture_output=True, text=True)
        return r.stdout.strip()

    def enqueue(self, json_rel: str, label: str = "", push_only: bool = False) -> dict:
        """Queue a commit + push of one unit file, or (``push_only``) just a push of the branch."""
        job = {"id": next(self._ids), "json": json_rel, "label": label, "state": "queued",
               "message": "", "time": time.time(), "push_only": push_only}
        with self._cv:
            self.jobs.append(job)
            del self.jobs[:-100]
            self._cv.notify()
        return dict(job)

    def status(self) -> list[dict]:
        with self._cv:
            return [dict(j) for j in self.jobs]

    def wait(self, job_id: int, timeout: float = 60.0) -> dict | None:
        end = time.time() + timeout
        with self._cv:
            while time.time() < end:
                job = next((j for j in self.jobs if j["id"] == job_id), None)
                if job is None or job["state"] in ("done", "failed", "skipped"):
                    return dict(job) if job else None
                self._cv.wait(0.2)
        return None

    # ---------------------------------------------------------- internals

    def _git(self, *args: str, retries: int = 6) -> subprocess.CompletedProcess:
        for attempt in range(retries):
            r = subprocess.run(["git", *args], cwd=self.repo_root, capture_output=True, text=True)
            err = r.stderr or ""
            if r.returncode != 0 and ("index.lock" in err or "could not lock" in err) and attempt < retries - 1:
                time.sleep(0.5 * (attempt + 1))
                continue
            return r
        return r

    def _set(self, job: dict, state: str, message: str) -> None:
        with self._cv:
            job.update(state=state, message=message[:400], time=time.time())
            self._cv.notify_all()

    def _loop(self) -> None:
        while True:
            with self._cv:
                job = next((j for j in self.jobs if j["state"] == "queued"), None)
                if job is None:
                    self._cv.wait(0.5)
                    continue
                job["state"] = "running"
            try:
                self._publish(job)
            except Exception as e:  # never let the worker thread die
                self._set(job, "failed", f"{type(e).__name__}: {e}")

    def _publish(self, job: dict) -> None:
        rel = job["json"]
        if self.dry_run:
            self._set(job, "done", f"dry run: would commit and push {rel}")
            return
        branch = self.current_branch()
        if branch != self.branch:
            self._set(job, "failed", f"current branch is {branch!r}, expected {self.branch!r}; nothing was committed")
            return
        if job.get("push_only"):
            return self._push(job, "branch")
        staged = self._git("add", "--", rel)
        if staged.returncode != 0:
            self._set(job, "failed", f"git add failed: {staged.stderr.strip()}")
            return
        subject = f"share_list: {rel}"
        if job.get("label"):
            subject += f" ({job['label']})"
        commit = self._git("commit", "-m", subject, "--", rel)
        if commit.returncode != 0:
            nothing = "nothing to commit" in (commit.stdout + commit.stderr) or "no changes added" in (commit.stdout + commit.stderr)
            self._set(job, "skipped" if nothing else "failed",
                      "no changes to commit" if nothing else f"git commit failed: {commit.stderr.strip()}")
            return
        m = re.search(r"\[\S+ ([0-9a-f]{7,40})\]", commit.stdout)
        sha = m.group(1) if m else "?"
        self._push(job, sha)

    def _push(self, job: dict, what: str) -> None:
        """Push the branch; once, integrate remote commits and retry."""
        push = self._git("push", self.remote, self.branch)
        if push.returncode != 0:
            self._git("pull", "--rebase", "--autostash", self.remote, self.branch)
            push = self._git("push", self.remote, self.branch)
            if push.returncode != 0:
                what = "committed " + what if what not in ("branch", "?") else what
                self._set(job, "failed", f"{what} but push failed: {push.stderr.strip()}")
                return
        done = "pushed" if job.get("push_only") else "committed"
        self._set(job, "done", f"{done} {what} and pushed {self.branch}" if not job.get("push_only") else f"pushed {self.branch}")
