import asyncio
import time
from types import SimpleNamespace

from managers_os.core.watchdog.system_watchdog import SystemWatchdog


class FakeBrain:
    def __init__(self, state, last_event_age=0.0, last_pause=None):
        self.state = SimpleNamespace(value=state)
        self.last_event_at = time.time() - last_event_age
        self.last_pause = last_pause
        self.signals, self.events = [], []

    def _emit_event(self, e):
        self.events.append(e)

    async def handle_signal(self, kind, data):
        self.signals.append(kind)


class FakeSM:
    def __init__(self, brain):
        self.s = SimpleNamespace(session_id="abcd1234-0000", state="EXECUTING")
        self.brain, self.updated = brain, []

    async def get_active_sessions(self):
        return [self.s]

    def get_brain(self, sid):
        return self.brain

    async def update_state(self, sid, st):
        self.updated.append(st)


def _wd(brain, **kw):
    return SystemWatchdog(session_manager=FakeSM(brain), **kw)


def test_classify_rate_limited_vs_other_pause():
    rl = FakeBrain("PAUSED_ERROR", last_pause={"code": "LLM_DEAD", "details": "Error 429 Too Many Requests"})
    other = FakeBrain("PAUSED_ERROR", last_pause={"code": "DISK", "details": "no space left"})
    wd = _wd(rl)
    assert wd.classify_session(wd.session_manager.s, rl)[0] == "RATE_LIMITED"
    assert wd.classify_session(wd.session_manager.s, other)[0] == "PAUSED"


def test_session_with_no_workers_and_old_last_event_is_stuck_and_recovered():
    brain = FakeBrain("EXECUTING", last_event_age=11 * 60)
    wd = _wd(brain)
    assert wd.classify_session(wd.session_manager.s, brain)[0] == "STUCK"

    async def go():
        await wd._check_stuck_sessions()
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert brain.signals == ["RESUME"]


def test_recent_activity_is_not_stuck():
    brain = FakeBrain("EXECUTING", last_event_age=5)
    wd = _wd(brain)
    assert wd.classify_session(wd.session_manager.s, brain)[0] == "OK"


def test_session_failed_after_repeated_recovery_failures():
    brain = FakeBrain("EXECUTING", last_event_age=3600)
    wd = _wd(brain)

    async def go():
        for _ in range(wd.MAX_SESSION_RECOVERIES + 1):
            await wd._recover_stuck_session("abcd1234-0000", "test")
    asyncio.run(go())
    assert wd.session_manager.updated == ["FAILED"]
    assert any(e["type"] == "session_failed" for e in brain.events)


def test_unattended_auto_resumes_only_when_cause_cleared():
    brain = FakeBrain("PAUSED_ERROR", last_pause={"code": "LLM_DEAD", "details": "connection refused"})
    wd = _wd(brain, unattended=True)
    state = {"ok": False}

    async def probe():
        return state["ok"], None
    wd._probe_cause_cleared = probe

    async def go():
        await wd._check_stuck_sessions()          # API still down -> stay paused
        assert brain.signals == []
        state["ok"] = True
        wd._auto_resume["abcd1234-0000"]["next"] = 0
        await wd._check_stuck_sessions()          # API back -> resumes with no click
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert brain.signals == ["RESUME"]


def test_attended_mode_never_auto_resumes():
    brain = FakeBrain("PAUSED_ERROR", last_pause={"code": "X", "details": "y"})
    wd = _wd(brain, unattended=False)
    asyncio.run(wd._check_stuck_sessions())
    assert brain.signals == []


def test_orphaned_finished_worker_releases_pool_slot():
    async def go():
        done = asyncio.get_event_loop().create_future()
        done.set_result(None)
        pool = SimpleNamespace(_active_workers={"coder_t1_abcd1234": object()}, _worker_tasks={"coder_t1_abcd1234": done},
                               _cleanup_worker=lambda wid: pool._active_workers.pop(wid))
        wd = SystemWatchdog(session_manager=FakeSM(None), worker_pool=pool)
        await wd._check_orphaned_workers()
        return pool
    pool = asyncio.run(go())
    assert pool._active_workers == {}
