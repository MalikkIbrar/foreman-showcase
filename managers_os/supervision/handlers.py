"""Job handlers a supervised worker can run. A handler gets (ctx) and returns a result summary string."""

from __future__ import annotations

import os
import time
from typing import Callable

from managers_os.supervision.errors import RateLimited


def demo_handler(ctx) -> str:
    """Deterministic fake workload used by tests and scripts/chaos_demo.py.

    payload: steps, step_s, hang_first_attempt, rate_limit_first_attempt, fail_until_attempt
    Resumes from ctx.checkpoint, so a re-queued job continues where the dead worker stopped.
    """
    p = ctx.job["payload"]
    steps, step_s = int(p.get("steps", 5)), float(p.get("step_s", 1.0))
    done = int((ctx.checkpoint or {}).get("step", 0))
    first = ctx.attempt == 0
    for step in range(done, steps):
        if first and p.get("hang_first_attempt") and step == int(p.get("hang_at", 1)):
            ctx.progress(f"step {step + 1}/{steps}: (simulated hang)")
            time.sleep(10_000)  # alive, heartbeat thread keeps beating, but no progress
        if p.get("rate_limit_first_attempt") and step == int(p.get("rate_limit_at", 1)) and not (ctx.checkpoint or {}).get("rl_done"):
            ctx.save_checkpoint({"step": step, "rl_done": True})  # a rate limit burns no attempt, so remember we hit it
            raise RateLimited("429 Too Many Requests (simulated); retry after 3s", time.time() + float(p.get("reset_s", 3)))
        if ctx.attempt < int(p.get("fail_until_attempt", 0)) and step == 1:
            raise RuntimeError(f"simulated handler failure on attempt {ctx.attempt + 1}")
        ctx.progress(f"step {step + 1}/{steps}")
        time.sleep(step_s)
        ctx.save_checkpoint({"step": step + 1})
    return f"{p.get('label', 'demo')} finished {steps} steps (resumed from step {done}) on {ctx.worker_id}"


def resume_session_handler(ctx) -> str:
    """Real Foreman integration: auto-resume a PAUSED_ERROR session via the local API."""
    import httpx
    base = os.environ.get("FOREMAN_API_URL", "http://127.0.0.1:8000")
    sid = ctx.job["payload"]["session_id"]
    ctx.progress(f"POST /sessions/{sid}/resume")
    r = httpx.post(f"{base}/api/sessions/{sid}/resume", timeout=30)
    if r.status_code == 429:
        raise RateLimited(r.text[:200])
    r.raise_for_status()
    return f"session {sid} resumed: {r.json()}"


HANDLERS: dict[str, Callable] = {"demo": demo_handler, "resume_session": resume_session_handler}
