import threading
import time

from managers_os.supervision.errors import classify_exception, RateLimited


def test_double_claim_prevented(queue):
    queue.enqueue("only one")
    for i in range(8):
        queue.register_worker(f"w{i}", pid=1)
    got, barrier = [], threading.Barrier(8)

    def go(i):
        barrier.wait()
        j = queue.claim(f"w{i}")
        if j:
            got.append((i, j["id"]))

    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(got) == 1, f"job leased to {len(got)} workers at once"


def test_lease_expiry_requeues_and_fences_old_worker(tmp_path):
    from managers_os.supervision.job_queue import JobQueue
    q = JobQueue(tmp_path / "j.db", lease_s=0.3)
    jid = q.enqueue("lease test")
    q.register_worker("a", pid=1)
    q.register_worker("b", pid=1)
    assert q.claim("a")["id"] == jid
    assert q.claim("b") is None                      # held by a
    time.sleep(0.5)
    assert q.reap_expired_leases() == [(jid, "waiting")]
    job = q.get_job(jid)
    assert job["state"] == "waiting" and job["attempts"] == 1
    assert q.claim("b")["id"] == jid                 # another worker takes over
    assert q.heartbeat("a", jid) is False            # old holder learns it lost the lease
    assert q.complete("a", jid, "stale result") is False  # and cannot complete it
    assert q.complete("b", jid, "ok") is True
    assert q.get_job(jid)["state"] == "done"


def test_heartbeat_renews_lease(tmp_path):
    from managers_os.supervision.job_queue import JobQueue
    q = JobQueue(tmp_path / "j.db", lease_s=0.6)
    jid = q.enqueue("renew")
    q.register_worker("a", pid=1)
    q.claim("a")
    for _ in range(4):
        time.sleep(0.3)
        assert q.heartbeat("a", jid)
    assert q.reap_expired_leases() == []             # 1.2 s elapsed > lease, but it was renewed


def test_three_failures_mark_failed_with_report_and_handoff(tmp_path):
    from managers_os.supervision.job_queue import JobQueue
    q = JobQueue(tmp_path / "j.db", lease_s=60)
    jid = q.enqueue("flaky")
    for w in ("a", "b", "c"):
        q.register_worker(w, pid=1)
    assert q.claim("a")["id"] == jid
    assert q.release_failed("a", jid, "boom 1") == "waiting"
    assert q.claim("a") is None                      # failed here -> handed to a DIFFERENT worker
    assert q.claim("b")["id"] == jid
    assert q.release_failed("b", jid, "boom 2") == "waiting"
    assert q.claim("c")["id"] == jid
    assert q.release_failed("c", jid, "boom 3") == "failed"
    job = q.get_job(jid)
    assert job["state"] == "failed" and job["attempts"] == 3
    assert "boom 1" in job["error"] and "boom 3" in job["error"] and "failed after 3 attempts" in job["error"]


def test_checkpoint_survives_requeue(queue):
    jid = queue.enqueue("ckpt")
    queue.register_worker("a", pid=1)
    queue.claim("a")
    queue.heartbeat("a", jid, progress=True, checkpoint={"step": 4})
    queue.requeue_worker_jobs("a", "worker_dead", "killed")
    assert queue.get_job(jid)["checkpoint"] == {"step": 4}


def test_rate_limit_classification():
    assert classify_exception(RuntimeError("Error 429 Too Many Requests, try again in 20s")).reset_at - time.time() < 25
    assert classify_exception(RuntimeError("Insufficient Balance")) is not None   # DeepSeek no-balance
    assert classify_exception(RuntimeError("You exceeded your current quota")) is not None
    assert classify_exception(ValueError("division by zero")) is None
    assert isinstance(classify_exception(RateLimited("x")), RateLimited)


def test_rate_limited_release_keeps_attempts_and_hides_job(queue):
    jid = queue.enqueue("rl")
    queue.register_worker("a", pid=1)
    queue.claim("a")
    reset = time.time() + 5
    assert queue.release_rate_limited("a", jid, reset, "429")
    job = queue.get_job(jid)
    assert job["state"] == "waiting" and job["attempts"] == 0    # a rate limit is not a failure
    assert queue.claim("a") is None                               # invisible until the window passes
    assert queue.get_worker("a")["state"] == "rate_limited"
    assert queue.get_worker("a")["rate_limit_reset_at"] == reset
