"""Supervisor: classifies every worker as DEAD / STUCK / RATE_LIMITED / healthy from real
process + heartbeat + queue data, and recovers without a human.

  DEAD          process gone or zombie (or heartbeat silent for ``dead_after_s``)
  STUCK         process alive, heartbeat thread beating, but no progress. Decided by the existing
                activity-aware ``BrainAgent._is_worker_truly_stuck`` (never kills a worker that is
                waiting on an LLM call, running a subprocess, burning CPU or making tool calls)
  RATE_LIMITED  the worker reported 429 / quota / no balance (with reset time when known).
                Not a failure: nothing is killed and no attempt is burned.

Recovery
  dead   -> mark stopped, return its job to the queue (checkpoint kept), restart the worker
  stuck  -> mark stuck, kill, return its job to the queue, restart
  jobs that keep failing are handed to a *different* worker (queue.claim) and, after
  max_attempts, marked failed with a full report and an alert is raised.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

import psutil

from managers_os.supervision.job_queue import JobQueue

logger = logging.getLogger("foreman.supervisor")


class Health(str, Enum):
    HEALTHY = "healthy"
    DEAD = "dead"
    STUCK = "stuck"
    RATE_LIMITED = "rate_limited"


# ── adapters so the existing BrainAgent._is_worker_truly_stuck can judge a queue worker ──────────
@dataclass
class _Heartbeat:
    last_update: float
    expected_completion: Optional[float]
    subprocess_active: bool
    cpu_percent: float
    tool_calls: int
    current_action: str


class _WorkerView:
    active_http_task = None  # an out-of-process worker has no asyncio task; LLM waits use expected_completion

    def __init__(self, w: dict, cpu: float):
        self.worker_id = w["id"]
        self.tool_call_count = w["progress_counter"]
        self.heartbeat = _Heartbeat(
            last_update=w["last_progress_at"] or w["started_at"] or time.time(),
            expected_completion=w["expected_completion"],
            subprocess_active=False,
            cpu_percent=cpu,
            tool_calls=w["progress_counter"],
            current_action=w["current_action"] or "",
        )


def _is_truly_stuck(view: _WorkerView, last_progress_counter: int) -> tuple[bool, str]:
    from managers_os.core.brain.agent import BrainAgent  # reuse, do not re-implement
    return BrainAgent._is_worker_truly_stuck(None, view, last_progress_counter, 0.0)  # self is unused by the method


class SubprocessLauncher:
    """Starts / kills worker OS processes that run ``worker_runtime``."""

    def __init__(self, db_path: str, kinds: Optional[list[str]] = None, env: Optional[dict] = None):
        self.db_path, self.kinds, self.env = db_path, kinds, env
        self.procs: dict[str, subprocess.Popen] = {}

    def spawn(self, worker_id: str, wtype: str = "generic") -> int:
        cmd = [sys.executable, "-m", "managers_os.supervision.worker_runtime", "--id", worker_id,
               "--db", self.db_path, "--type", wtype]
        if self.kinds:
            cmd += ["--kinds", ",".join(self.kinds)]
        p = subprocess.Popen(cmd, env={**os.environ, **(self.env or {})}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs[worker_id] = p
        return p.pid

    def kill(self, pid: Optional[int]) -> None:
        if not pid:
            return
        try:
            proc = psutil.Process(pid)
            for child in proc.children(recursive=True):
                child.kill()
            proc.kill()
            proc.wait(timeout=5)
        except (psutil.NoSuchProcess, psutil.TimeoutExpired):
            pass

    def reap(self) -> None:
        for p in self.procs.values():
            p.poll()  # collect exit status so a killed child doesn't linger as a zombie


class Supervisor:
    def __init__(self, queue: JobQueue, launcher: Optional[SubprocessLauncher] = None, *,
                 dead_after_s: float = float(os.environ.get("FOREMAN_DEAD_AFTER_S", 10)),
                 restart_delay_s: float = float(os.environ.get("FOREMAN_RESTART_DELAY_S", 4)),
                 interval_s: float = float(os.environ.get("FOREMAN_SUPERVISOR_INTERVAL_S", 1)),
                 on_alert: Optional[Callable[[str, dict], None]] = None):
        self.q, self.launcher = queue, launcher
        self.dead_after_s, self.restart_delay_s, self.interval_s = dead_after_s, restart_delay_s, interval_s
        self.on_alert = on_alert
        self._last_progress: dict[str, int] = {}
        self._procs: dict[int, psutil.Process] = {}
        self._pending_restart: dict[str, tuple[float, str]] = {}
        self._alerted: set[str] = set()
        self._task: Optional[asyncio.Task] = None

    # ── classification ────────────────────────────────────────────────────
    def _proc(self, pid: Optional[int]) -> Optional[psutil.Process]:
        if not pid:
            return None
        p = self._procs.get(pid)
        try:
            if p is None:
                p = self._procs[pid] = psutil.Process(pid)
                p.cpu_percent(None)  # prime
            return p if p.is_running() and p.status() != psutil.STATUS_ZOMBIE else None
        except psutil.NoSuchProcess:
            self._procs.pop(pid, None)
            return None

    def classify(self, w: dict, now: Optional[float] = None) -> tuple[Health, str]:
        now = now or time.time()
        proc = self._proc(w["pid"])
        if proc is None:
            return Health.DEAD, f"process {w['pid']} is gone or a zombie"
        if now - (w["last_heartbeat"] or 0) > self.dead_after_s:
            return Health.DEAD, f"no heartbeat for {now - (w['last_heartbeat'] or 0):.0f}s (> {self.dead_after_s:.0f}s)"
        if w["state"] == "rate_limited" or (w["rate_limit_reset_at"] and w["rate_limit_reset_at"] > now):
            return Health.RATE_LIMITED, "waiting on model API (429/quota)"
        if w["state"] in ("working", "stuck") and w["current_job_id"]:
            try:
                cpu = proc.cpu_percent(None)
            except psutil.Error:
                cpu = 0.0
            last = self._last_progress.get(w["id"], -1)
            self._last_progress[w["id"]] = w["progress_counter"]
            stuck, reason = _is_truly_stuck(_WorkerView(w, cpu), last)
            if stuck:
                return Health.STUCK, reason
        return Health.HEALTHY, "ok"

    # ── recovery ──────────────────────────────────────────────────────────
    def check_once(self) -> list[dict]:
        """One supervision pass. Returns the actions taken (also written to the event log)."""
        actions: list[dict] = []
        if self.launcher:
            self.launcher.reap()
        for job_id, state in self.q.reap_expired_leases():
            actions.append({"action": "lease_expired", "job_id": job_id, "job_state": state})
            self._maybe_alert(job_id)
        for w in self.q.list_workers():
            if w["state"] == "stopped":
                continue
            health, reason = self.classify(w)
            if health is Health.DEAD:
                actions += self._recover(w, "worker_dead", reason, kill=False)
            elif health is Health.STUCK:
                self.q.set_worker_state(w["id"], "stuck", f"{w['id']} STUCK: {reason}", level="warn")
                actions += self._recover(w, "worker_stuck", reason, kill=True)
            elif health is Health.RATE_LIMITED and w["state"] not in ("rate_limited",):
                self.q.set_worker_state(w["id"], "rate_limited", f"{w['id']} rate limited", level="warn")
            elif health is Health.HEALTHY and w["state"] == "stuck":
                self.q.set_worker_state(w["id"], "working", f"{w['id']} recovered by itself")
        self._do_restarts(actions)
        return actions

    def _recover(self, w: dict, outcome: str, reason: str, kill: bool) -> list[dict]:
        wid = w["id"]
        if kill and self.launcher:
            self.launcher.kill(w["pid"])
        self.q.set_worker_state(wid, "stopped", f"{wid} stopped ({outcome}: {reason})", level="error")
        moved = self.q.requeue_worker_jobs(wid, outcome, reason)  # checkpoint stays on the job
        self._last_progress.pop(wid, None)
        out = [{"action": outcome, "worker_id": wid, "reason": reason}]
        for job_id, state in moved:
            out.append({"action": "requeued", "job_id": job_id, "job_state": state})
            self._maybe_alert(job_id)
        if self.launcher:
            self._pending_restart[wid] = (time.time() + self.restart_delay_s, w["type"])
        return out

    def _do_restarts(self, actions: list[dict]) -> None:
        now = time.time()
        for wid, (due, wtype) in list(self._pending_restart.items()):
            if now >= due and self.launcher:
                pid = self.launcher.spawn(wid, wtype)
                del self._pending_restart[wid]
                self.q.log_event("worker_restarted", f"Supervisor restarted {wid} (pid {pid})", worker_id=wid)
                actions.append({"action": "restarted", "worker_id": wid, "pid": pid})

    def _maybe_alert(self, job_id: str) -> None:
        job = self.q.get_job(job_id)
        if job and job["state"] == "failed" and job_id not in self._alerted:
            self._alerted.add(job_id)
            logger.error("ALERT job failed: %s\n%s", job["title"], job["error"])
            if self.on_alert:
                self.on_alert("job_failed", job)

    # ── loop ──────────────────────────────────────────────────────────────
    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.check_once)
            except Exception:  # noqa: BLE001 - supervisor must never die
                logger.exception("supervisor pass failed")
            await asyncio.sleep(self.interval_s)

    def start(self) -> asyncio.Task:
        self._task = asyncio.create_task(self.run())
        return self._task

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
