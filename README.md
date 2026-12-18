# Foreman — autonomous multi-agent software factory with an always-on supervision layer

Describe a project in plain language; a **Brain** plans it and a pool of **Coder / Reviewer / QA workers** builds, reviews, tests and runs it.
Everything streams live to a 3-panel UI (chat · file tree · code). If the model API dies, a worker hangs or a process crashes, the system **recovers by itself** and never loses the work.

![Foreman vibe UI](docs/img/vibe-ui.png)

## Why it is interesting
| Capability | How it is done |
|---|---|
| **Brain → workers pipeline** | `BrainAgent` turns the prompt into a task DAG; Coder, Reviewer, Judge and QA workers execute it with per-file locks and AST-aware review |
| **Self-healing (5 levels)** | targeted fix → different approach → AST analysis → web research → full Brain diagnosis |
| **Soft pause** | API down / out of balance → `PAUSED_ERROR`, all progress kept; in *unattended mode* it resumes by itself once the API answers again |
| **Activity-aware stuck detection** | a worker waiting on an LLM call, running a subprocess, using CPU or making tool calls is **never** killed; only truly idle ones are (`_is_worker_truly_stuck`) |
| **Supervision layer** (`managers_os/supervision`) | SQLite job queue, **self-claiming workers**, 60 s **leases** renewed by heartbeat, attempts + hand-off, `DEAD / STUCK / RATE_LIMITED` classification, restart + re-queue from checkpoint |
| **Live Panel contract** | `GET /api/panel/status` and SSE `GET /api/panel/stream` — workers, jobs, events straight from the machines (no human status reports) |
| **Resume from anywhere** | sessions and the Brain are rebuilt from disk after a backend restart |

## Architecture
```mermaid
flowchart TB
  U[User prompt] --> B[BrainAgent<br/>plan · approve · dispatch]
  B --> WP[WorkerPool]
  WP --> C[Coder] & R[Reviewer] & Q[QA]
  C & R & Q --> J[Judge] --> DONE[Completed project + Run App]
  SW[SystemWatchdog<br/>sessions · orphans · auto-resume] -. watches .-> B
  subgraph Supervision layer
    JQ[(Job queue<br/>leases · attempts · checkpoints)]
    W1[Worker process] & W2[Worker process] -->|claim| JQ
    SUP[Supervisor<br/>dead / stuck / rate-limited] -->|restart · requeue · hand off| JQ
  end
  JQ --> PANEL[/api/panel/status + SSE/]
```

## Supervision in action
`python scripts/chaos_demo.py` starts 3 workers, `kill -9`s one and hangs another. Real output:
```
[  0.0s] starting 3 workers; they pull jobs themselves
          INFO  worker-1 claimed 'Build report (will be killed)' (attempt 1/3)
[  4.1s] CHAOS: kill -9 worker-1 (pid 23500) while it is on step 3/14
          ERROR worker-1 stopped (worker_dead: process 23500 is gone or a zombie)
          WARN  Job 'Build report (will be killed)' back to waiting (worker_dead ...); attempts=1/3
          INFO  worker-2 claimed 'Build report (will be killed)' (attempt 2/3)
          INFO  Supervisor restarted worker-1
          WARN  worker-3 STUCK: Truly idle: no LLM call, stale heartbeat (6s > 6s), low CPU (0.0%), no subprocess, no tool progress
          INFO  worker-2 finished job: crash finished 14 steps (resumed from step 3) on worker-2
[ 18.2s] ALL JOBS DONE WITH NO HUMAN ACTION
```
The job resumed **from step 3** — the checkpoint survived the crash.

## Run
```bash
python -m venv venv && venv/Scripts/activate          # or source venv/bin/activate
pip install -r managers_os/requirements.txt
cp managers_os/.env.example managers_os/.env         # add DEEPSEEK_API_KEY (any OpenAI-compatible API works)
python -m managers_os                                 # API  http://localhost:8000
cd frontend && npm install && npm run dev             # UI   http://localhost:8080/vibe
```
Unattended mode (supervisor + 2 queue workers + auto-resume): `FOREMAN_UNATTENDED=1 python -m managers_os`.
Foreman executes model-written code - run it in a container or VM, not on a machine with data you care about.

## Tests
```bash
pip install pytest pytest-asyncio && python -m pytest tests/supervision   # 21 tests: crash, hang, rate limit, lease expiry, double-claim, watchdog, panel API
```

## Repository map
```
managers_os/core/brain      BrainAgent, planner, judge, change handler, fix patterns, AST analyser
managers_os/core/workers    coder / reviewer / QA / research workers (OpenHands SDK based)
managers_os/core/watchdog   SystemWatchdog (stuck sessions, orphans, unattended auto-resume)
managers_os/supervision     job queue, worker runtime, supervisor, panel API
managers_os/api             FastAPI routes + websocket        frontend/   React + Vite + shadcn/ui (Vibe UI)
tests/supervision           pytest suite                       scripts/    chaos_demo.py
```
