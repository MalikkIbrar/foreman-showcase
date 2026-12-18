"""Shared Panel contract (identical in Foreman and Scrivio):

  GET /api/panel/status -> {workers:[...], jobs:[...], events:[latest 50]}
  GET /api/panel/stream -> Server-Sent Events, same payload, pushed when something changes

Everything is derived from the queue database; nothing here is hand-written.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from managers_os.supervision.job_queue import JobQueue

router = APIRouter(prefix="/api/panel", tags=["panel"])

_queue: Optional[JobQueue] = None
DEAD_AFTER_S = float(os.environ.get("FOREMAN_DEAD_AFTER_S", 10))


def set_queue(q: JobQueue) -> None:
    global _queue
    _queue = q


def get_queue() -> JobQueue:
    global _queue
    if _queue is None:
        _queue = JobQueue(os.environ.get("FOREMAN_JOBS_DB", "managers_os/workspace/jobs.db"))
    return _queue


def _status() -> dict:
    return get_queue().snapshot(50, dead_after_s=DEAD_AFTER_S)


@router.get("/status")
async def panel_status() -> dict:
    return await asyncio.to_thread(_status)


@router.get("/stream")
async def panel_stream(request: Request) -> StreamingResponse:
    async def gen():
        last = None
        last_sent = 0.0
        loop = asyncio.get_event_loop()
        while not await request.is_disconnected():
            q = get_queue()
            ver = await asyncio.to_thread(q.version)
            workers_view = await asyncio.to_thread(lambda: tuple(w["state"] for w in _status()["workers"]))
            key = (ver, workers_view)
            now = loop.time()
            if key != last or now - last_sent > 5:  # heartbeat every 5 s keeps proxies open + ages fresh
                last, last_sent = key, now
                yield f"event: status\ndata: {json.dumps(await asyncio.to_thread(_status))}\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/jobs")
async def enqueue_job(body: dict) -> dict:
    """Queue a job (workers pull it themselves). body: {title, kind?, payload?}"""
    job_id = await asyncio.to_thread(get_queue().enqueue, body["title"], body.get("kind", "demo"), body.get("payload"))
    return {"id": job_id}
