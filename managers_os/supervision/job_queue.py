"""Persistent job queue with self-claiming workers and lease-based ownership.

Design rules (see README "Supervision layer"):
  * Workers *pull* jobs by calling ``claim``; nobody assigns work to them.
  * A claim is a **lease** (default 60 s). The worker heartbeat renews it.
  * If a lease expires the job goes back to ``waiting`` with attempts+1.
    After ``max_attempts`` (default 3) it becomes ``failed`` with a full report.
  * A job can never run on two workers at once: claim / renew / complete are
    single SQLite write transactions guarded by ``state='in_progress' AND worker_id=?``.
    A worker that lost its lease gets ``False`` from ``heartbeat`` and must abort.
  * Work is never lost: ``checkpoint`` (JSON) is stored with the job and handed to
    the next worker that claims it.

All state lives in SQLite (WAL) so separate OS processes (workers, supervisor,
API) can share it safely.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

DEFAULT_LEASE_S = float(os.environ.get("FOREMAN_LEASE_S", 60))
DEFAULT_MAX_ATTEMPTS = int(os.environ.get("FOREMAN_MAX_ATTEMPTS", 3))

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'demo',
    payload TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'waiting',          -- waiting|in_progress|done|failed
    worker_id TEXT,
    claimed_at REAL,
    lease_expires_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    not_before REAL NOT NULL DEFAULT 0,             -- rate-limit back-off
    checkpoint TEXT,
    result_summary TEXT,
    error TEXT,
    history TEXT NOT NULL DEFAULT '[]',             -- [{ts, worker_id, outcome, reason}]
    failed_workers TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workers (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL DEFAULT 'generic',
    pid INTEGER,
    state TEXT NOT NULL DEFAULT 'idle',             -- working|stuck|stopped|rate_limited|idle
    current_job_id TEXT,
    last_heartbeat REAL,
    last_progress_at REAL,
    progress_counter INTEGER NOT NULL DEFAULT 0,
    current_action TEXT,
    expected_completion REAL,
    rate_limit_reset_at REAL,
    started_at REAL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    kind TEXT NOT NULL,
    worker_id TEXT,
    job_id TEXT,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state);
"""


class JobQueue:
    def __init__(self, db_path: str | os.PathLike, lease_s: float = DEFAULT_LEASE_S,
                 max_attempts: int = DEFAULT_MAX_ATTEMPTS):
        self.db_path = str(db_path)
        self.lease_s = lease_s
        self.max_attempts = max_attempts
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    # ── connection helpers ────────────────────────────────────────────────
    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """Write transaction taking the write lock up-front (no lost updates)."""
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    @staticmethod
    def _now() -> float:
        return time.time()

    def _event(self, c: sqlite3.Connection, kind: str, message: str, *, level: str = "info",
               worker_id: Optional[str] = None, job_id: Optional[str] = None) -> None:
        c.execute("INSERT INTO events(ts,level,kind,worker_id,job_id,message) VALUES (?,?,?,?,?,?)",
                  (self._now(), level, kind, worker_id, job_id, message))

    def log_event(self, kind: str, message: str, **kw: Any) -> None:
        with self._tx() as c:
            self._event(c, kind, message, **kw)

    # ── jobs ──────────────────────────────────────────────────────────────
    def enqueue(self, title: str, kind: str = "demo", payload: Optional[dict] = None,
                max_attempts: Optional[int] = None, job_id: Optional[str] = None) -> str:
        job_id = job_id or uuid.uuid4().hex[:12]
        now = self._now()
        with self._tx() as c:
            c.execute(
                "INSERT INTO jobs(id,title,kind,payload,max_attempts,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                (job_id, title, kind, json.dumps(payload or {}), max_attempts or self.max_attempts, now, now))
            self._event(c, "job_enqueued", f"Job '{title}' queued", job_id=job_id)
        return job_id

    def get_job(self, job_id: str) -> Optional[dict]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self._job_dict(row) if row else None

    @staticmethod
    def _job_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        for k in ("payload", "checkpoint", "history", "failed_workers"):
            if d.get(k):
                d[k] = json.loads(d[k])
        return d

    def claim(self, worker_id: str, kinds: Optional[list[str]] = None) -> Optional[dict]:
        """Atomically lease the oldest eligible waiting job to ``worker_id``.

        A job is skipped for a worker that already failed it, as long as some other
        live worker exists to take it (hand-off to a *different* worker).
        """
        now = self._now()
        with self._tx() as c:
            live_others = {r["id"] for r in c.execute(
                "SELECT id FROM workers WHERE state!='stopped' AND id!=? AND last_heartbeat>?",
                (worker_id, now - 3 * self.lease_s))}
            rows = c.execute(
                "SELECT * FROM jobs WHERE state='waiting' AND not_before<=? ORDER BY created_at, rowid", (now,)).fetchall()
            for row in rows:
                if kinds and row["kind"] not in kinds:
                    continue
                failed_by = set(json.loads(row["failed_workers"]))
                if worker_id in failed_by and (live_others - failed_by):
                    continue
                cur = c.execute(
                    "UPDATE jobs SET state='in_progress', worker_id=?, claimed_at=?, lease_expires_at=?, updated_at=? "
                    "WHERE id=? AND state='waiting'",
                    (worker_id, now, now + self.lease_s, now, row["id"]))
                if cur.rowcount != 1:
                    continue
                c.execute("UPDATE workers SET state='working', current_job_id=?, last_progress_at=?, rate_limit_reset_at=NULL "
                          "WHERE id=?", (row["id"], now, worker_id))
                self._event(c, "job_claimed",
                            f"{worker_id} claimed '{row['title']}' (attempt {row['attempts'] + 1}/{row['max_attempts']})",
                            worker_id=worker_id, job_id=row["id"])
                return self._job_dict(c.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        return None

    def heartbeat(self, worker_id: str, job_id: Optional[str] = None, *, progress: bool = False,
                  action: Optional[str] = None, checkpoint: Optional[dict] = None,
                  expected_completion: Optional[float] = None) -> bool:
        """Record liveness; renew the lease. Returns False if the lease was lost."""
        now = self._now()
        with self._tx() as c:
            sets, args = ["last_heartbeat=?"], [now]
            if progress:
                sets += ["progress_counter=progress_counter+1", "last_progress_at=?"]
                args.append(now)
            if action is not None:
                sets.append("current_action=?")
                args.append(action)
            if expected_completion is not None:
                sets.append("expected_completion=?")
                args.append(expected_completion or None)
            c.execute(f"UPDATE workers SET {', '.join(sets)} WHERE id=?", (*args, worker_id))
            if job_id is None:
                return True
            if checkpoint is not None:
                c.execute("UPDATE jobs SET checkpoint=? WHERE id=? AND worker_id=? AND state='in_progress'",
                          (json.dumps(checkpoint), job_id, worker_id))
            cur = c.execute("UPDATE jobs SET lease_expires_at=?, updated_at=? "
                            "WHERE id=? AND worker_id=? AND state='in_progress'",
                            (now + self.lease_s, now, job_id, worker_id))
            return cur.rowcount == 1

    def complete(self, worker_id: str, job_id: str, result_summary: str) -> bool:
        now = self._now()
        with self._tx() as c:
            cur = c.execute("UPDATE jobs SET state='done', result_summary=?, lease_expires_at=NULL, updated_at=?, "
                            "history=json_insert(history,'$[#]',json(?)) "
                            "WHERE id=? AND worker_id=? AND state='in_progress'",
                            (result_summary, now,
                             json.dumps({"ts": now, "worker_id": worker_id, "outcome": "done"}), job_id, worker_id))
            if cur.rowcount != 1:
                return False  # lease was lost; result is discarded, never double-completed
            c.execute("UPDATE workers SET state='idle', current_job_id=NULL WHERE id=?", (worker_id,))
            self._event(c, "job_done", f"{worker_id} finished job: {result_summary[:120]}",
                        worker_id=worker_id, job_id=job_id)
            return True

    def release_failed(self, worker_id: str, job_id: str, error: str) -> Optional[str]:
        """Worker reports a handler failure for its own job. Returns new job state."""
        return self._requeue(job_id, worker_id, "error", error, expect_worker=worker_id)

    def release_rate_limited(self, worker_id: str, job_id: str, reset_at: float, reason: str) -> bool:
        """Give the job back WITHOUT burning an attempt; it is invisible until reset_at."""
        now = self._now()
        with self._tx() as c:
            cur = c.execute(
                "UPDATE jobs SET state='waiting', worker_id=NULL, lease_expires_at=NULL, not_before=?, updated_at=?, "
                "history=json_insert(history,'$[#]',json(?)) WHERE id=? AND worker_id=? AND state='in_progress'",
                (reset_at, now, json.dumps({"ts": now, "worker_id": worker_id, "outcome": "rate_limited", "reason": reason}),
                 job_id, worker_id))
            if cur.rowcount != 1:
                return False
            c.execute("UPDATE workers SET state='rate_limited', current_job_id=NULL, rate_limit_reset_at=? WHERE id=?",
                      (reset_at, worker_id))
            self._event(c, "rate_limited", f"{worker_id} rate limited ({reason}); retry after "
                        f"{time.strftime('%H:%M:%S', time.localtime(reset_at))}", level="warn",
                        worker_id=worker_id, job_id=job_id)
            return True

    def _requeue(self, job_id: str, worker_id: str, outcome: str, reason: str,
                 expect_worker: Optional[str] = None) -> Optional[str]:
        """attempts+1; back to waiting, or failed with a full report after max_attempts."""
        now = self._now()
        with self._tx() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["state"] != "in_progress":
                return None
            if expect_worker and row["worker_id"] != expect_worker:
                return None
            attempts = row["attempts"] + 1
            history = json.loads(row["history"]) + [{"ts": now, "worker_id": worker_id, "outcome": outcome, "reason": reason}]
            failed_workers = sorted(set(json.loads(row["failed_workers"])) | {worker_id})
            if attempts >= row["max_attempts"]:
                report = self._failure_report(row["title"], attempts, history, row["checkpoint"])
                c.execute("UPDATE jobs SET state='failed', worker_id=?, lease_expires_at=NULL, attempts=?, history=?, "
                          "failed_workers=?, error=?, updated_at=? WHERE id=?",
                          (worker_id, attempts, json.dumps(history), json.dumps(failed_workers), report, now, job_id))
                self._event(c, "job_failed", f"ALERT: job '{row['title']}' FAILED after {attempts} attempts", level="error",
                            worker_id=worker_id, job_id=job_id)
                new_state = "failed"
            else:
                c.execute("UPDATE jobs SET state='waiting', worker_id=NULL, lease_expires_at=NULL, attempts=?, history=?, "
                          "failed_workers=?, error=?, updated_at=? WHERE id=?",
                          (attempts, json.dumps(history), json.dumps(failed_workers), reason, now, job_id))
                self._event(c, "job_requeued",
                            f"Job '{row['title']}' back to waiting ({outcome}: {reason}); attempts={attempts}/{row['max_attempts']}",
                            level="warn", worker_id=worker_id, job_id=job_id)
                new_state = "waiting"
            c.execute("UPDATE workers SET current_job_id=NULL WHERE id=? AND current_job_id=?", (worker_id, job_id))
            return new_state

    @staticmethod
    def _failure_report(title: str, attempts: int, history: list, checkpoint: Optional[str]) -> str:
        lines = [f"Job '{title}' failed after {attempts} attempts.", "History:"]
        for h in history:
            ts = time.strftime("%H:%M:%S", time.localtime(h["ts"]))
            lines.append(f"  [{ts}] {h['worker_id']}: {h['outcome']} - {h.get('reason', '')}")
        lines.append(f"Last checkpoint preserved: {'yes' if checkpoint else 'no'} (work is not lost; re-enqueue to resume)")
        return "\n".join(lines)

    def requeue_worker_jobs(self, worker_id: str, outcome: str, reason: str) -> list[tuple[str, str]]:
        """Return every in-progress job held by ``worker_id`` to the queue. [(job_id, new_state)]"""
        with self._conn() as c:
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM jobs WHERE state='in_progress' AND worker_id=?", (worker_id,))]
        out = []
        for jid in ids:
            st = self._requeue(jid, worker_id, outcome, reason, expect_worker=worker_id)
            if st:
                out.append((jid, st))
        return out

    def reap_expired_leases(self) -> list[tuple[str, str]]:
        """Jobs whose lease ran out go back to waiting (attempts+1) or failed."""
        now = self._now()
        with self._conn() as c:
            rows = c.execute("SELECT id, worker_id FROM jobs WHERE state='in_progress' AND lease_expires_at<?", (now,)).fetchall()
        out = []
        for r in rows:
            st = self._requeue(r["id"], r["worker_id"], "lease_expired", "lease expired (no heartbeat renewal)")
            if st:
                out.append((r["id"], st))
        return out

    # ── workers ───────────────────────────────────────────────────────────
    def register_worker(self, worker_id: str, wtype: str = "generic", pid: Optional[int] = None) -> None:
        now = self._now()
        with self._tx() as c:
            c.execute(
                "INSERT INTO workers(id,type,pid,state,last_heartbeat,last_progress_at,started_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET pid=excluded.pid, type=excluded.type, state='idle', current_job_id=NULL, "
                "last_heartbeat=excluded.last_heartbeat, last_progress_at=excluded.last_progress_at, "
                "progress_counter=0, rate_limit_reset_at=NULL, started_at=excluded.started_at",
                (worker_id, wtype, pid or os.getpid(), "idle", now, now, now))
            self._event(c, "worker_started", f"Worker {worker_id} started (pid {pid or os.getpid()})", worker_id=worker_id)

    def set_worker_state(self, worker_id: str, state: str, message: Optional[str] = None,
                         level: str = "info") -> None:
        with self._tx() as c:
            prev = c.execute("SELECT state FROM workers WHERE id=?", (worker_id,)).fetchone()
            if not prev or prev["state"] == state:
                return
            c.execute("UPDATE workers SET state=? WHERE id=?", (state, worker_id))
            if state != "stopped":
                c.execute("UPDATE workers SET rate_limit_reset_at=CASE WHEN ?='rate_limited' THEN rate_limit_reset_at ELSE NULL END "
                          "WHERE id=?", (state, worker_id))
            self._event(c, f"worker_{state}", message or f"Worker {worker_id} -> {state}", level=level, worker_id=worker_id)

    def list_workers(self) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM workers ORDER BY id")]

    def get_worker(self, worker_id: str) -> Optional[dict]:
        with self._conn() as c:
            r = c.execute("SELECT * FROM workers WHERE id=?", (worker_id,)).fetchone()
        return dict(r) if r else None

    # ── read side for the Panel ───────────────────────────────────────────
    def snapshot(self, n_events: int = 50, dead_after_s: Optional[float] = None) -> dict:
        """Everything the Panel contract needs, straight from the persisted data.

        ``dead_after_s``: a worker whose heartbeat is older than this is shown ``stopped`` even if the
        supervisor has not got to it yet (so the Panel is truthful without waiting for a recovery pass).
        """
        now = self._now()

        def shown(w: sqlite3.Row) -> str:
            if dead_after_s and w["state"] != "stopped" and now - (w["last_heartbeat"] or 0) > dead_after_s:
                return "stopped"
            return w["state"]

        with self._conn() as c:
            workers = [{
                "id": w["id"], "type": w["type"], "state": shown(w), "current_job_id": w["current_job_id"],
                "last_heartbeat": w["last_heartbeat"], "rate_limit_reset_at": w["rate_limit_reset_at"],
            } for w in c.execute("SELECT * FROM workers ORDER BY id")]
            jobs = []
            for j in c.execute("SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT 200"):
                jobs.append({
                    "id": j["id"], "title": j["title"], "state": j["state"], "worker_id": j["worker_id"],
                    "claimed_at": j["claimed_at"], "attempts": j["attempts"],
                    "result_summary": j["result_summary"], "error": j["error"],
                })
            events = [dict(r) for r in c.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (n_events,))][::-1]
        return {"workers": workers, "jobs": jobs, "events": events}

    def version(self) -> int:
        """Cheap change detector for the SSE stream."""
        with self._conn() as c:
            return c.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0] * 1000 + c.execute(
                "SELECT COALESCE(SUM(progress_counter),0)+COUNT(*) FROM workers").fetchone()[0]
