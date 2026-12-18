import os
import sys
import time

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from managers_os.supervision.job_queue import JobQueue  # noqa: E402
from managers_os.supervision.supervisor import SubprocessLauncher, Supervisor  # noqa: E402


@pytest.fixture
def fast_env(monkeypatch):
    """Short timers so real-process tests take seconds, not minutes."""
    for k, v in {"FOREMAN_HEARTBEAT_S": "0.3", "FOREMAN_POLL_S": "0.2", "FOREMAN_STUCK_FLOOR_S": "2"}.items():
        monkeypatch.setenv(k, v)


@pytest.fixture
def queue(tmp_path):
    return JobQueue(tmp_path / "jobs.db", lease_s=30)


@pytest.fixture
def cluster(tmp_path, fast_env):
    """A queue + launcher + supervisor with fast timers. Kills every spawned process on teardown."""
    q = JobQueue(tmp_path / "jobs.db", lease_s=30)
    launcher = SubprocessLauncher(q.db_path, env={"PYTHONPATH": os.getcwd()})
    sup = Supervisor(q, launcher, dead_after_s=2.0, restart_delay_s=1.0, interval_s=0.3)
    yield q, launcher, sup
    for p in launcher.procs.values():
        p.kill()
    for w in q.list_workers():
        launcher.kill(w["pid"])


def wait_for(pred, timeout=30.0, step=0.2, tick=None):
    end = time.time() + timeout
    while time.time() < end:
        if tick:
            tick()
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("condition not met within %.0fs" % timeout)
