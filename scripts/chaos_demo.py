"""Chaos demo: 3 workers, one gets kill -9'd, one hangs. Prints how the supervisor recovers.

    python scripts/chaos_demo.py            # ~30-60 s, uses a temp database
"""
import os
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
os.environ.update({"FOREMAN_HEARTBEAT_S": "0.5", "FOREMAN_POLL_S": "0.3", "FOREMAN_STUCK_FLOOR_S": "6",
                   "PYTHONPATH": ROOT})

import psutil  # noqa: E402

from managers_os.supervision.job_queue import JobQueue  # noqa: E402
from managers_os.supervision.supervisor import SubprocessLauncher, Supervisor  # noqa: E402

T0 = time.time()
seen = 0


def say(msg):
    print(f"[{time.time() - T0:5.1f}s] {msg}", flush=True)


def drain(q):
    global seen
    for e in q.snapshot(500)["events"]:
        if e["id"] > seen:
            seen = e["id"]
            if e["kind"] != "job_enqueued":
                print(f"          {e['level'].upper():5} {e['message']}", flush=True)


def main():
    db = os.path.join(tempfile.mkdtemp(prefix="foreman_chaos_"), "jobs.db")
    q = JobQueue(db, lease_s=30)
    launcher = SubprocessLauncher(db)
    sup = Supervisor(q, launcher, dead_after_s=4, restart_delay_s=3, interval_s=0.5,
                     on_alert=lambda k, j: say(f"!! ALERT {k}: {j['title']}"))
    ids = {
        "normal": q.enqueue("Write chapter 1", payload={"steps": 6, "step_s": 1.0, "label": "normal"}),
        "hang": q.enqueue("Research literature (will hang)", payload={"steps": 6, "step_s": 1.0, "hang_first_attempt": True,
                                                                     "hang_at": 2, "label": "hang"}),
        "crash": q.enqueue("Build report (will be killed)", payload={"steps": 14, "step_s": 1.0, "label": "crash"}),
    }
    say("starting 3 workers; they pull jobs themselves")
    for i in (1, 2, 3):
        launcher.spawn(f"worker-{i}")

    def tick():
        sup.check_once()
        drain(q)

    victim = None
    end = time.time() + 150
    while time.time() < end:
        tick()
        job = q.get_job(ids["crash"])
        if victim is None and job["state"] == "in_progress" and (job["checkpoint"] or {}).get("step", 0) >= 3:
            victim = job["worker_id"]
            pid = q.get_worker(victim)["pid"]
            say(f"CHAOS: kill -9 {victim} (pid {pid}) while it is on step {job['checkpoint']['step']}/14 of '{job['title']}'")
            psutil.Process(pid).kill()
        if all(q.get_job(j)["state"] in ("done", "failed") for j in ids.values()):
            break
        time.sleep(0.5)
    tick()
    say("RESULT")
    for name, jid in ids.items():
        j = q.get_job(jid)
        print(f"   {name:7} state={j['state']:6} attempts={j['attempts']}  {j['result_summary'] or j['error']}")
    for w in q.list_workers():
        launcher.kill(w["pid"])
    for p in launcher.procs.values():
        p.kill()
    ok = all(q.get_job(j)["state"] == "done" for j in ids.values())
    say("ALL JOBS DONE WITH NO HUMAN ACTION" if ok else "SOME JOBS DID NOT FINISH")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
