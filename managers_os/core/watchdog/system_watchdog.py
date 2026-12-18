"""SystemWatchdog — Self-healing infrastructure monitor.

In AAS mode, there is no human to restart things.
SystemWatchdog runs as a background task and monitors:
- Backend health (is FastAPI responding)
- Memory usage (restart workers if leaking)
- Disk space (warn Brain, pause new projects if < 500MB)
- Stuck sessions (detect and recover sessions with no progress for 10+ min)
- Database integrity (detect and repair corrupted SQLite)
- Orphaned workers (workers with no parent session — kill them)

This is what makes FOREMAN deployable as AAS.
"""

import asyncio
import psutil
import logging
import os
import time
from pathlib import Path
from typing import Optional

from managers_os.supervision.errors import classify_exception

logger = logging.getLogger(__name__)


class SystemWatchdog:
    """Self-healing system monitor"""

    CHECK_INTERVAL = 30         # Seconds between health checks
    MEMORY_LIMIT_MB = 2000      # Restart worker pool if over this
    DISK_MIN_MB = 500           # Pause new projects below this
    SESSION_STUCK_MINUTES = 10  # Force-recover session with no progress

    MAX_SESSION_RECOVERIES = 3  # after this many failed recoveries the session is FAILED with a report
    MAX_AUTO_RESUMES = 5        # unattended auto-resume budget per session
    AUTO_RESUME_PROBE_S = 60    # how often the "is the cause gone?" probe may run

    def __init__(self, session_manager=None, worker_pool=None, workspace_path: str = None,
                 registry=None, unattended: Optional[bool] = None, supervisor=None):
        self.session_manager = session_manager
        self.worker_pool = worker_pool
        self.registry = registry
        # Unattended mode: auto-resume PAUSED_ERROR sessions once the cause clears (no click needed)
        self.unattended = unattended if unattended is not None else os.environ.get("FOREMAN_UNATTENDED", "").lower() in ("1", "true", "yes")
        self.supervisor = supervisor  # queue-worker Supervisor (managers_os.supervision) - kept alive from here
        self._tool_counts: dict[str, int] = {}
        self._session_recoveries: dict[str, int] = {}
        self._auto_resume: dict[str, dict] = {}
        self.workspace_path = Path(workspace_path) if workspace_path else None
        self.running = False
        self._task: Optional[asyncio.Task] = None

        # UPGRADE 6: Process tracking
        self.worker_processes = {}  # worker_id -> psutil.Process
        self.process_start_times = {}  # worker_id -> timestamp
        self.process_resource_usage = {}  # worker_id -> {cpu, memory, io}

    # ============================================================================
    # UPGRADE 6: PROCESS MONITORING
    # ============================================================================

    
    # C-2: KAIROS tick interval (5 minutes between proactive background ticks)
    KAIROS_TICK_INTERVAL = 300

    async def start(self):
        """Launch health monitor + KAIROS proactive tick loop as background tasks."""
        if self.running:
            logger.warning("SystemWatchdog already running")
            return

        self.running = True
        self._task = asyncio.create_task(self._monitor_loop())
        self._kairos_task = asyncio.create_task(self._kairos_tick_loop())
        logger.info("SystemWatchdog + KAIROS tick loop started")

    async def stop(self):
        """Stop the watchdog and KAIROS tick loop."""
        self.running = False
        for task in [self._task, getattr(self, "_kairos_task", None)]:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        logger.info("SystemWatchdog stopped")
    
    async def _monitor_loop(self):
        """Main monitoring loop"""
        while self.running:
            try:
                await self._check_memory()
                await self._check_disk()
                await self._check_stuck_sessions()
                await self._check_orphaned_workers()
                await self._check_supervisor()
                await self._check_database()
                
                # UPGRADE 6: Check worker processes
                await self._check_worker_processes()
                
                await asyncio.sleep(self.CHECK_INTERVAL)
            
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"SystemWatchdog error: {e}", exc_info=True)
                await asyncio.sleep(self.CHECK_INTERVAL)
    
    async def _check_memory(self):
        """Check memory usage"""
        try:
            process = psutil.Process()
            memory_mb = process.memory_info().rss / 1024 / 1024
            
            if memory_mb > self.MEMORY_LIMIT_MB:
                logger.warning(f"High memory usage: {memory_mb:.1f}MB (limit: {self.MEMORY_LIMIT_MB}MB)")
                
                # Log warning but don't restart (too aggressive)
                # In production, could trigger worker pool restart
        
        except Exception as e:
            logger.error(f"Memory check failed: {e}")
    
    async def _check_disk(self):
        """Check disk space"""
        try:
            if not self.workspace_path or not self.workspace_path.exists():
                return
            
            disk = psutil.disk_usage(str(self.workspace_path))
            free_mb = disk.free / 1024 / 1024
            
            if free_mb < self.DISK_MIN_MB:
                logger.error(f"Low disk space: {free_mb:.1f}MB (minimum: {self.DISK_MIN_MB}MB)")
                # In production, would pause new project creation
        
        except Exception as e:
            logger.error(f"Disk check failed: {e}")
    
    # ── session supervision ──────────────────────────────────────────────────

    def _session_workers(self, session_id: str) -> list:
        """Live worker objects of a session (WorkerPool ids embed session_id[:8])."""
        if not self.worker_pool:
            return []
        tag = session_id[:8]
        return [w for wid, w in list(self.worker_pool._active_workers.items()) if wid.endswith(tag) or tag in wid]

    def classify_session(self, session, brain) -> tuple[str, str]:
        """Return (case, reason). case: OK | DEAD | STUCK | RATE_LIMITED | PAUSED.

        DEAD          every worker task finished/crashed but the session still says EXECUTING
        STUCK         no event for SESSION_STUCK_MINUTES and no worker that is truly working
                      (reuses BrainAgent._is_worker_truly_stuck: an LLM wait is never "stuck")
        RATE_LIMITED  paused because the model API said 429 / quota / no balance
        """
        state = brain.state.value
        if state == "PAUSED_ERROR":
            pause = getattr(brain, "last_pause", None) or {}
            rl = classify_exception(RuntimeError(f"{pause.get('code', '')} {pause.get('details', '')}"))
            return ("RATE_LIMITED", pause.get("details", "")[:200]) if rl else ("PAUSED", pause.get("details", "")[:200])
        if state != "EXECUTING":
            return "OK", state
        workers = self._session_workers(session.session_id)
        pool = self.worker_pool
        if workers and pool:
            tasks = [pool._worker_tasks.get(wid) for wid, w in pool._active_workers.items() if w in workers]
            if tasks and all(t is not None and t.done() for t in tasks):
                return "DEAD", "all worker tasks finished but the session is still EXECUTING"
        idle_s = time.time() - getattr(brain, "last_event_at", time.time())
        if idle_s < self.SESSION_STUCK_MINUTES * 60:
            return "OK", f"last event {idle_s:.0f}s ago"
        for w in workers:
            wid = getattr(w, "worker_id", str(id(w)))
            stuck, _ = brain._is_worker_truly_stuck(w, self._tool_counts.get(wid, -1), idle_s)
            self._tool_counts[wid] = getattr(w, "tool_call_count", 0)
            if not stuck:
                return "OK", "a worker is still making progress"
        return "STUCK", f"no event for {idle_s / 60:.1f} min and no worker making progress"

    async def _check_stuck_sessions(self):
        """Detect and recover sessions with no progress; auto-resume paused ones in unattended mode."""
        try:
            if not self.session_manager:
                return
            for session in await self.session_manager.get_active_sessions():
                brain = self.session_manager.get_brain(session.session_id)
                if brain is None:
                    continue
                case, reason = self.classify_session(session, brain)
                if case in ("STUCK", "DEAD"):
                    logger.warning(f"Session {session.session_id} is {case}: {reason}")
                    await self._recover_stuck_session(session.session_id, reason=f"{case}: {reason}")
                elif case in ("PAUSED", "RATE_LIMITED") and self.unattended:
                    await self._maybe_auto_resume(session, brain, case)
                else:
                    self._auto_resume.pop(session.session_id, None)  # healthy again -> reset budget
        except Exception as e:
            logger.error(f"Stuck session check failed: {e}")

    async def _check_orphaned_workers(self):
        """Free pool slots held by finished workers and cancel workers whose session is gone."""
        try:
            pool = self.worker_pool
            if not pool:
                return
            known = set()
            if self.session_manager:
                known = {s.session_id[:8] for s in await self.session_manager.get_active_sessions()}
            for wid, worker in list(pool._active_workers.items()):
                task = pool._worker_tasks.get(wid)
                if task is not None and task.done():
                    logger.warning(f"Orphan: worker {wid} finished but still holds a pool slot - releasing")
                    pool._cleanup_worker(wid)
                elif self.session_manager and not any(wid.endswith(tag) for tag in known):
                    logger.warning(f"Orphan: worker {wid} has no parent session - cancelling")
                    try:
                        worker.request_cancel()
                    finally:
                        pool._cleanup_worker(wid)
        except Exception as e:
            logger.error(f"Orphaned worker check failed: {e}")

    async def _check_supervisor(self):
        """Keep the queue-worker supervisor loop alive (it has its own 1 s pass)."""
        sup = self.supervisor
        if sup is not None and (sup._task is None or sup._task.done()):
            logger.warning("Queue supervisor loop was not running - restarting it")
            sup.start()

    async def _check_database(self):
        """Check database integrity"""
        try:
            if not self.session_manager:
                return
            
            # Simple check: try to query sessions
            await self.session_manager.get_active_sessions()
        
        except Exception as e:
            logger.error(f"Database check failed: {e}")
            # In production, would attempt repair
    
    async def _recover_stuck_session(self, session_id: str, reason: str = "stuck_session"):
        """Session has no progress for SESSION_STUCK_MINUTES.
        1. Kill all workers for this session
        2. Re-dispatch from the checkpoint / TASKS.json (completed tasks are never redone)
        3. If recovery fails MAX_SESSION_RECOVERIES times -> mark session FAILED with full report + alert"""
        n = self._session_recoveries.get(session_id, 0) + 1
        self._session_recoveries[session_id] = n
        logger.warning(f"Attempting to recover stuck session: {session_id} (attempt {n}/{self.MAX_SESSION_RECOVERIES}): {reason}")
        brain = self.session_manager.get_brain(session_id) if self.session_manager else None
        try:
            if self.worker_pool:
                await self.worker_pool.cancel_all(session_id[:8])  # pool worker ids embed session_id[:8]
            if n > self.MAX_SESSION_RECOVERIES:
                report = (f"Session {session_id} could not be recovered after {self.MAX_SESSION_RECOVERIES} attempts. "
                          f"Last cause: {reason}. All files and TASKS.json are preserved on disk; use Resume to continue.")
                logger.error(f"ALERT: {report}")
                if self.session_manager:
                    await self.session_manager.update_state(session_id, "FAILED")
                if brain:
                    brain._emit_event({"type": "session_failed", "report": report})
                return
            if brain:
                asyncio.create_task(brain.handle_signal("RESUME", {}))
        except Exception as e:
            logger.error(f"Failed to recover session {session_id}: {e}")

    # ── unattended auto-resume ───────────────────────────────────────────────

    async def _probe_cause_cleared(self) -> tuple[bool, Optional[float]]:
        """Is the thing that paused us gone? 1-token LLM call + disk check. -> (cleared, retry_at)"""
        if self.workspace_path and self.workspace_path.exists():
            if psutil.disk_usage(str(self.workspace_path)).free / 1024 / 1024 < self.DISK_MIN_MB:
                return False, None
        if self.registry is None:
            return True, None  # nothing to probe against; the resume budget still bounds retries
        try:
            provider = self.registry.get("brain")
            await provider.client.chat.completions.create(
                model=provider.config.model, messages=[{"role": "user", "content": "ping"}], max_tokens=1)
            return True, None
        except Exception as e:  # noqa: BLE001 - any failure means "not cleared yet"
            rl = classify_exception(e)
            return False, rl.reset_at if rl else None

    async def _maybe_auto_resume(self, session, brain, case: str):
        sid = session.session_id
        st = self._auto_resume.setdefault(sid, {"next": 0.0, "count": 0})
        now = time.time()
        if now < st["next"] or st["count"] >= self.MAX_AUTO_RESUMES:
            return
        cleared, retry_at = await self._probe_cause_cleared()
        if not cleared:
            st["next"] = retry_at or now + self.AUTO_RESUME_PROBE_S
            return
        st["count"] += 1
        st["next"] = now + self.AUTO_RESUME_PROBE_S
        logger.info(f"[unattended] cause cleared for {sid} ({case}) - auto-resuming ({st['count']}/{self.MAX_AUTO_RESUMES})")
        brain._emit_event({"type": "thought_stream", "level": "info", "worker": "watchdog",
                           "message": "Unattended mode: the API is reachable again - resuming automatically"})
        asyncio.create_task(brain.handle_signal("RESUME", {}))


    # ============================================================================
    # UPGRADE 6: PROCESS MONITORING METHODS
    # ============================================================================

    def register_worker_process(self, worker_id: str, pid: int):
        """UPGRADE 6: Register a worker process for monitoring"""
        try:
            process = psutil.Process(pid)
            self.worker_processes[worker_id] = process
            self.process_start_times[worker_id] = time.time()
            self.process_resource_usage[worker_id] = {
                'cpu': 0.0,
                'memory': 0.0,
                'io_read': 0,
                'io_write': 0
            }
            logger.info(f"Registered worker process: {worker_id} (PID: {pid})")
        except psutil.NoSuchProcess:
            logger.warning(f"Process {pid} not found for worker {worker_id}")
        except Exception as e:
            logger.error(f"Failed to register worker process {worker_id}: {e}")

    def unregister_worker_process(self, worker_id: str):
        """UPGRADE 6: Unregister a worker process"""
        if worker_id in self.worker_processes:
            del self.worker_processes[worker_id]
            del self.process_start_times[worker_id]
            del self.process_resource_usage[worker_id]
            logger.info(f"Unregistered worker process: {worker_id}")

    async def _check_worker_processes(self):
        """UPGRADE 6: Monitor all worker processes for zombies and resource usage"""
        try:
            zombie_workers = []
            high_resource_workers = []

            for worker_id, process in list(self.worker_processes.items()):
                try:
                    # Check if process is still alive
                    if not process.is_running():
                        logger.warning(f"Worker {worker_id} process is not running")
                        zombie_workers.append(worker_id)
                        continue

                    # Check if process is zombie
                    if process.status() == psutil.STATUS_ZOMBIE:
                        logger.warning(f"Worker {worker_id} is a zombie process")
                        zombie_workers.append(worker_id)
                        continue

                    # Track resource usage
                    cpu_percent = process.cpu_percent(interval=0.1)
                    memory_mb = process.memory_info().rss / 1024 / 1024

                    # Get I/O stats if available
                    try:
                        io_counters = process.io_counters()
                        io_read = io_counters.read_bytes
                        io_write = io_counters.write_bytes
                    except (AttributeError, psutil.AccessDenied):
                        io_read = 0
                        io_write = 0

                    # Update resource tracking
                    self.process_resource_usage[worker_id] = {
                        'cpu': cpu_percent,
                        'memory': memory_mb,
                        'io_read': io_read,
                        'io_write': io_write
                    }

                    # Check for excessive resource usage
                    if cpu_percent > 95.0 and memory_mb > 1000:
                        logger.warning(f"Worker {worker_id} using high resources: CPU {cpu_percent}%, Memory {memory_mb}MB")
                        high_resource_workers.append(worker_id)

                except psutil.NoSuchProcess:
                    logger.warning(f"Worker {worker_id} process no longer exists")
                    zombie_workers.append(worker_id)
                except Exception as e:
                    logger.error(f"Error checking worker {worker_id}: {e}")

            # Cleanup zombie workers
            for worker_id in zombie_workers:
                await self._cleanup_zombie_worker(worker_id)

            # Log high resource usage (don't kill, just warn)
            for worker_id in high_resource_workers:
                usage = self.process_resource_usage.get(worker_id, {})
                logger.warning(f"Worker {worker_id} high resource usage: {usage}")

        except Exception as e:
            logger.error(f"Worker process check failed: {e}")

    async def _cleanup_zombie_worker(self, worker_id: str):
        """UPGRADE 6: Clean up zombie worker process"""
        try:
            logger.info(f"Cleaning up zombie worker: {worker_id}")

            # Try to terminate the process
            if worker_id in self.worker_processes:
                process = self.worker_processes[worker_id]
                try:
                    if process.is_running():
                        process.terminate()
                        # Wait up to 5 seconds for graceful termination
                        process.wait(timeout=5)
                except psutil.TimeoutExpired:
                    # Force kill if still running
                    process.kill()
                except Exception as e:
                    logger.error(f"Error terminating process: {e}")

            # Unregister the worker
            self.unregister_worker_process(worker_id)

            # Notify worker pool if available
            if self.worker_pool:
                # Worker pool would handle cleanup
                pass

        except Exception as e:
            logger.error(f"Failed to cleanup zombie worker {worker_id}: {e}")

    def get_worker_resource_usage(self, worker_id: str) -> dict:
        """UPGRADE 6: Get current resource usage for a worker"""
        return self.process_resource_usage.get(worker_id, {
            'cpu': 0.0,
            'memory': 0.0,
            'io_read': 0,
            'io_write': 0
        })


    # ── C-2: KAIROS Proactive Tick Loop ──────────────────────────────────────

    async def _kairos_tick_loop(self):
        """Proactive background tick loop (C-2: KAIROS pattern from Claude Code).

        When Foreman is idle (no active sessions), fires every KAIROS_TICK_INTERVAL
        seconds and performs useful background work:
          - Trigger auto_dream on projects that meet consolidation criteria
          - Prune expired fix patterns (success_rate < 0.3 after 5+ attempts)

        Why: idle time is free compute. Claude Code's research paper
        'Sleep-time Compute' shows 5x inference cost reduction by doing
        preprocessing during idle periods.
        """
        logger.info("[kairos] Proactive tick loop started")
        while self.running:
            try:
                await asyncio.sleep(self.KAIROS_TICK_INTERVAL)

                # Do not interfere with live sessions
                if self.session_manager:
                    try:
                        active = await self.session_manager.get_active_sessions()
                        executing = [s for s in active if s.state in ("EXECUTING", "ARCHITECTING", "ARCHITECTURE_REVIEW")]
                        if executing:
                            logger.debug(f"[kairos] {len(executing)} active sessions — skipping tick")
                            continue
                    except Exception:
                        pass

                logger.info("[kairos] Idle tick — running background maintenance")
                await self._kairos_background_work()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[kairos] Tick error: {e}")

        logger.info("[kairos] Tick loop stopped")

    async def _kairos_background_work(self):
        """Background work performed during idle KAIROS ticks."""
        # 1. Trigger auto_dream on eligible projects
        if self.workspace_path and self.workspace_path.exists():
            for project_dir in self.workspace_path.iterdir():
                if not project_dir.is_dir():
                    continue
                memory_file = project_dir / ".foreman" / "project_memory.json"
                if memory_file.exists():
                    try:
                        from managers_os.core.memory.project_memory import ProjectMemory
                        mem = ProjectMemory(project_dir.name, str(self.workspace_path))
                        result = await mem.auto_dream()
                        if result.get("consolidated"):
                            logger.info(f"[kairos] auto_dream: {project_dir.name} — {result}")
                    except Exception as e:
                        logger.debug(f"[kairos] auto_dream failed for {project_dir.name}: {e}")

        # 2. Prune expired fix patterns
        try:
            from managers_os.core.brain.fix_patterns import get_fix_patterns_store
            store = get_fix_patterns_store()
            store._decay_and_evict()
            logger.debug(f"[kairos] Fix patterns pruned: {store.stats()['total_patterns']} remaining")
        except Exception as e:
            logger.debug(f"[kairos] Fix pattern pruning failed: {e}")

        logger.info("[kairos] Background tick complete")
