"""A supervised worker: an OS process that pulls jobs from the queue, never gets assigned them.

Run:  python -m managers_os.supervision.worker_runtime --id w1 --db managers_os/workspace/jobs.db

The heartbeat runs on its own thread, so a hung handler is "alive but making no progress"
(STUCK), while a killed process stops beating entirely (DEAD).
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
import time
import traceback

from managers_os.supervision.errors import classify_exception
from managers_os.supervision.handlers import HANDLERS
from managers_os.supervision.job_queue import JobQueue

logger = logging.getLogger("foreman.worker")

HEARTBEAT_S = float(os.environ.get("FOREMAN_HEARTBEAT_S", 2))
POLL_S = float(os.environ.get("FOREMAN_POLL_S", 1))


class LeaseLost(Exception):
    """The supervisor took the job back; this worker must stop touching it."""


class JobContext:
    def __init__(self, job: dict, queue: JobQueue, worker_id: str):
        self.job, self.queue, self.worker_id = job, queue, worker_id
        self.checkpoint = job.get("checkpoint")
        self.attempt = job["attempts"]
        self.lost = threading.Event()

    def progress(self, action: str = "", expected_s: float = 0.0) -> None:
        """Call whenever real work happened. ``expected_s``: e.g. waiting on an LLM call that may take that long."""
        if self.lost.is_set():
            raise LeaseLost()
        ok = self.queue.heartbeat(self.worker_id, self.job["id"], progress=True, action=action,
                                  expected_completion=(time.time() + expected_s) if expected_s else 0)
        if not ok:
            self.lost.set()
            raise LeaseLost()

    def save_checkpoint(self, data: dict) -> None:
        if self.lost.is_set():
            raise LeaseLost()
        self.checkpoint = data
        if not self.queue.heartbeat(self.worker_id, self.job["id"], progress=True, checkpoint=data):
            self.lost.set()
            raise LeaseLost()


def run_worker(worker_id: str, db_path: str, kinds: list[str] | None = None, wtype: str = "generic",
               max_jobs: int | None = None) -> None:
    q = JobQueue(db_path)
    q.register_worker(worker_id, wtype, os.getpid())
    current: dict = {"ctx": None}
    stop = threading.Event()

    def beat() -> None:
        while not stop.is_set():
            ctx = current["ctx"]
            try:
                ok = q.heartbeat(worker_id, ctx.job["id"] if ctx else None)
                if ctx and not ok:
                    ctx.lost.set()
            except Exception:  # DB busy: next beat will do
                logger.exception("heartbeat failed")
            stop.wait(HEARTBEAT_S)

    threading.Thread(target=beat, daemon=True, name=f"hb-{worker_id}").start()
    done = 0
    try:
        while max_jobs is None or done < max_jobs:
            w = q.get_worker(worker_id) or {}
            reset = w.get("rate_limit_reset_at")
            if w.get("state") == "rate_limited" and reset and time.time() < reset:
                time.sleep(min(POLL_S, max(0.1, reset - time.time())))
                continue
            if w.get("state") == "rate_limited":
                q.set_worker_state(worker_id, "idle", f"{worker_id}: rate limit window over")
            job = q.claim(worker_id, kinds)
            if not job:
                time.sleep(POLL_S)
                continue
            ctx = JobContext(job, q, worker_id)
            current["ctx"] = ctx
            handler = HANDLERS.get(job["kind"])
            try:
                if handler is None:
                    raise RuntimeError(f"no handler for kind '{job['kind']}'")
                summary = handler(ctx)
                q.complete(worker_id, job["id"], summary)
                done += 1
            except LeaseLost:
                logger.warning("%s lost lease on %s; abandoning", worker_id, job["id"])
            except Exception as exc:  # noqa: BLE001 - any handler failure must be reported, not crash the worker
                rl = classify_exception(exc)
                if rl:
                    q.release_rate_limited(worker_id, job["id"], rl.reset_at, str(rl)[:200])
                else:
                    q.release_failed(worker_id, job["id"], f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")
            finally:
                current["ctx"] = None
                q.heartbeat(worker_id, None, expected_completion=0)
    finally:
        stop.set()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--kinds", default="")
    ap.add_argument("--type", default="generic")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    run_worker(a.id, a.db, [k for k in a.kinds.split(",") if k] or None, a.type)


if __name__ == "__main__":
    main()
