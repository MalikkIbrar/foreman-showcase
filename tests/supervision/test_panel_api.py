import json
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from managers_os.supervision import panel


def _client(queue):
    panel.set_queue(queue)
    app = FastAPI()
    app.include_router(panel.router)
    return TestClient(app)


def test_status_contract_shape_from_real_queue_data(queue):
    queue.register_worker("w1", "coder", pid=1)
    jid = queue.enqueue("Write intro")
    queue.claim("w1")
    body = _client(queue).get("/api/panel/status").json()
    assert set(body) == {"workers", "jobs", "events"}
    w = body["workers"][0]
    assert set(w) == {"id", "type", "state", "current_job_id", "last_heartbeat", "rate_limit_reset_at"}
    assert w["state"] == "working" and w["current_job_id"] == jid
    j = body["jobs"][0]
    assert set(j) == {"id", "title", "state", "worker_id", "claimed_at", "attempts", "result_summary", "error"}
    assert j["state"] == "in_progress" and j["worker_id"] == "w1"
    assert {"claimed", "started"} <= {e["kind"].split("_")[-1] for e in body["events"]}


def test_silent_worker_is_shown_stopped_even_before_supervisor_acts(queue, monkeypatch):
    queue.register_worker("w1", pid=1)
    monkeypatch.setattr(panel, "DEAD_AFTER_S", 0.2)
    time.sleep(0.4)
    assert _client(queue).get("/api/panel/status").json()["workers"][0]["state"] == "stopped"


def test_enqueue_and_stream_pushes_changes(queue):
    c = _client(queue)
    with c.stream("GET", "/api/panel/stream") as r:
        lines = r.iter_lines()
        first = next(l for l in lines if l.startswith("data:"))
        assert json.loads(first[5:])["jobs"] == []
        c.post("/api/panel/jobs", json={"title": "pushed"})
        for l in lines:
            if l.startswith("data:") and json.loads(l[5:])["jobs"]:
                assert json.loads(l[5:])["jobs"][0]["title"] == "pushed"
                break
