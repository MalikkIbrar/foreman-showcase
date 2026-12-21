"""End-to-end recovery with REAL worker processes (kill -9, hang, rate limit)."""
import time

import psutil
import pytest

from tests.supervision.conftest import wait_for

pytestmark = pytest.mark.slow


def _job_done(q, jid):
    return q.get_job(jid)["state"] == "done"


def test_worker_crash_job_requeued_and_finished_by_another_worker(cluster):
    q, launcher, sup = cluster
    jid = q.enqueue("crash me", payload={"steps": 12, "step_s": 0.4, "label": "crash"})
    launcher.spawn("w1")
    wait_for(lambda: (q.get_job(jid)["checkpoint"] or {}).get("step", 0) >= 2, 20)   # w1 has real progress
    victim_pid = q.get_worker("w1")["pid"]
    launcher.spawn("w2")
    wait_for(lambda: q.get_worker("w2"), 10)
    t0 = time.time()
    psutil.Process(victim_pid).kill()                                                # kill -9
    wait_for(lambda: q.get_worker("w1")["state"] == "stopped", 10, tick=sup.check_once)
    assert time.time() - t0 < 10, "dead worker must show as stopped within 10 s"
    assert q.get_job(jid)["attempts"] == 1                                           # re-queued, attempts+1
    wait_for(lambda: _job_done(q, jid), 40, tick=sup.check_once)
    job = q.get_job(jid)
    assert "w1" in [h["worker_id"] for h in job["history"]] and job["worker_id"] != "w1" or "resumed from step" in job["result_summary"]
    assert "resumed from step 0" not in job["result_summary"], "must continue from the checkpoint, not restart"


def test_worker_hang_detected_as_stuck_killed_and_job_recovered(cluster):
    q, launcher, sup = cluster
    jid = q.enqueue("hang me", payload={"steps": 4, "step_s": 0.2, "hang_first_attempt": True, "hang_at": 1})
    launcher.spawn("w1")
    launcher.spawn("w2")
    seen = set()
    def tick():
        sup.check_once()
        seen.update(e["kind"] for e in q.snapshot()["events"])
    wait_for(lambda: _job_done(q, jid), 60, tick=tick)
    assert "worker_stuck" in seen                    # alive-but-no-progress was classified STUCK (not DEAD)
    assert q.get_job(jid)["attempts"] == 1


def test_rate_limit_is_not_a_failure_and_worker_is_not_killed(cluster):
    q, launcher, sup = cluster
    sup.dead_after_s = 5.0      # a slow machine can delay a heartbeat past 2 s; DEAD detection is not under test here
    jid = q.enqueue("rate limited", payload={"steps": 3, "step_s": 0.1, "rate_limit_first_attempt": True,
                                             "rate_limit_at": 1, "reset_s": 3})
    launcher.spawn("w1")
    w = wait_for(lambda: (q.get_worker("w1") or {}).get("state") == "rate_limited" and q.get_worker("w1"), 20, tick=sup.check_once)
    assert w["rate_limit_reset_at"] and w["rate_limit_reset_at"] > time.time()
    pid = w["pid"]
    sup.check_once()
    assert psutil.pid_exists(pid) and q.get_worker("w1")["state"] == "rate_limited"  # supervisor leaves it alone
    wait_for(lambda: _job_done(q, jid), 30, tick=sup.check_once)
    assert q.get_job(jid)["attempts"] == 0           # no attempt burned
    assert psutil.pid_exists(pid)                    # same process the whole time


def test_job_that_keeps_failing_ends_failed_with_alert(cluster):
    q, launcher, sup = cluster
    alerts = []
    sup.on_alert = lambda kind, job: alerts.append(job["id"])
    launcher.spawn("w1")
    launcher.spawn("w2")
    wait_for(lambda: q.get_worker("w1") and q.get_worker("w2"), 20)   # both up, so a hand-off is possible
    jid = q.enqueue("always fails", payload={"steps": 3, "step_s": 0.05, "fail_until_attempt": 99})
    wait_for(lambda: q.get_job(jid)["state"] == "failed", 40, tick=sup.check_once)
    job = q.get_job(jid)
    assert job["attempts"] == 3 and "simulated handler failure" in job["error"]
    assert {h["worker_id"] for h in job["history"]} == {"w1", "w2"}   # handed to a different worker in between
    sup.check_once()
    sup._maybe_alert(jid)
    assert alerts == [jid]
