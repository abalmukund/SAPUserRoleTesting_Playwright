"""Durable job records (SQLite, standard library only)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

DRAFT, QUEUED, RUNNING, DONE, FAILED, CANCELLED = (
    "draft", "queued", "running", "done", "failed", "cancelled")
ACTIVE = (QUEUED, RUNNING)

_COLUMNS = ("id", "owner", "status", "created", "started", "finished", "rows",
            "plan", "summary", "error", "headed", "screenshot_dir")


class Store:
    def __init__(self, path: Path):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, owner TEXT NOT NULL,"
                " status TEXT NOT NULL, created REAL, started REAL, finished REAL,"
                " rows INTEGER, plan TEXT, summary TEXT, error TEXT, headed INTEGER DEFAULT 0, screenshot_dir TEXT)")
            for column in ("headed INTEGER DEFAULT 0", "screenshot_dir TEXT"):
                try:  # databases made before these options existed
                    self._db.execute(f"ALTER TABLE jobs ADD COLUMN {column}")
                except sqlite3.OperationalError:
                    pass

    def create(self, owner: str, plan: dict, rows: int) -> str:
        job_id = uuid.uuid4().hex[:16]
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO jobs (id, owner, status, created, rows, plan) VALUES (?,?,?,?,?,?)",
                (job_id, owner, DRAFT, time.time(), rows, json.dumps(plan)))
        return job_id

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._decode(r)

    def for_owner(self, owner: str, limit: int = 30) -> list[dict]:
        with self._lock:
            rs = self._db.execute(
                "SELECT * FROM jobs WHERE owner=? AND status!=? ORDER BY created DESC LIMIT ?",
                (owner, DRAFT, limit)).fetchall()
        return [self._decode(r) for r in rs]

    def count_active(self, owner: str) -> int:
        with self._lock:
            return self._db.execute(
                "SELECT COUNT(*) FROM jobs WHERE owner=? AND status IN (?,?)",
                (owner, *ACTIVE)).fetchone()[0]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rs = self._db.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rs}

    def queue_position(self, job_id: str) -> int:
        """1 = next to run. 0 if the job is not queued."""
        with self._lock:
            ids = [r["id"] for r in self._db.execute(
                "SELECT id FROM jobs WHERE status=? ORDER BY created", (QUEUED,))]
        return ids.index(job_id) + 1 if job_id in ids else 0

    def is_running(self) -> bool:
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM jobs WHERE status=? LIMIT 1", (RUNNING,)).fetchone() is not None

    def claim_next(self) -> dict | None:
        """Atomically move the oldest queued job to running."""
        with self._lock, self._db:
            r = self._db.execute(
                "SELECT id FROM jobs WHERE status=? ORDER BY created LIMIT 1", (QUEUED,)).fetchone()
            if not r:
                return None
            self._db.execute("UPDATE jobs SET status=?, started=? WHERE id=?",
                             (RUNNING, time.time(), r["id"]))
        return self.get(r["id"])

    def transition(self, job_id: str, expect: tuple[str, ...], status: str, **fields) -> bool:
        """Change status only if the job is currently in one of `expect`."""
        sets = ["status=?"]
        values: list = [status]
        for key, value in fields.items():
            sets.append(f"{key}=?")
            values.append(json.dumps(value) if key == "summary" else value)
        if status in (DONE, FAILED, CANCELLED):
            sets.append("finished=?")
            values.append(time.time())
        marks = ",".join("?" * len(expect))
        with self._lock, self._db:
            cur = self._db.execute(
                f"UPDATE jobs SET {', '.join(sets)} WHERE id=? AND status IN ({marks})",
                (*values, job_id, *expect))
        return cur.rowcount == 1

    def fail_interrupted(self) -> int:
        with self._lock, self._db:
            cur = self._db.execute(
                "UPDATE jobs SET status=?, finished=?, error=? WHERE status=?",
                (FAILED, time.time(), "The service restarted while this run was in progress. "
                 "Please submit it again.", RUNNING))
        return cur.rowcount

    def expired(self, cutoff: float, draft_cutoff: float | None = None) -> list[str]:
        """Finished jobs past `cutoff`; never-started drafts past the shorter `draft_cutoff`."""
        draft_cutoff = cutoff if draft_cutoff is None else draft_cutoff
        with self._lock:
            return [r["id"] for r in self._db.execute(
                "SELECT id FROM jobs WHERE (status NOT IN (?,?,?) AND COALESCE(finished, created) < ?)"
                " OR (status=? AND created < ?)",
                (QUEUED, RUNNING, DRAFT, cutoff, DRAFT, draft_cutoff))]

    def delete(self, job_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    @staticmethod
    def _decode(r) -> dict | None:
        if r is None:
            return None
        d = {k: r[k] for k in _COLUMNS}
        d["plan"] = json.loads(d["plan"]) if d["plan"] else {}
        d["summary"] = json.loads(d["summary"]) if d["summary"] else None
        return d
