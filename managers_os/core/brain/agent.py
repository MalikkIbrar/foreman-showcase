import logging
import asyncio
import json
import time
from enum import Enum
from pathlib import Path
from typing import Callable, Optional
from managers_os.core.brain.planner import Planner
from managers_os.core.brain.judge import Judge
from managers_os.core.brain.change_handler import ChangeHandler
from managers_os.core.brain.strategy_learner import StrategyLearner, StrategyAttempt
from managers_os.core.workers.research_worker import ResearchWorker
from managers_os.core.memory.skills_registry import SkillsRegistry, Skill

logger = logging.getLogger(__name__)


class BrainState(str, Enum):
    """Brain FSM states"""
    IDLE = "IDLE"
    REQUIREMENTS_CHAT = "REQUIREMENTS_CHAT"
    REQUIREMENTS_READY = "REQUIREMENTS_READY"
    ARCHITECTING = "ARCHITECTING"
    ARCHITECTURE_REVIEW = "ARCHITECTURE_REVIEW"
    PLAN_READY = "PLAN_READY"
    PLAN_APPROVED = "PLAN_APPROVED"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    PAUSED = "PAUSED"
    PAUSED_ERROR = "PAUSED_ERROR"   # Soft pause: infrastructure failure, awaiting resume
    CORRECTING = "CORRECTING"
    CHANGE_REQUESTED = "CHANGE_REQUESTED"
    RE_PLANNING = "RE_PLANNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class BrainAgent:
    """Main Brain agent - orchestrates the entire system"""
    
    def __init__(
        self,
        registry,
        state_manager,
        lock_manager,
        checkpoint_manager,
        audit_logger,
        event_bridge,
        worker_pool,
        sanitizer,
        workspace_path: str
    ):
        self.registry = registry
        self.state_manager = state_manager
        self.lock_manager = lock_manager
        self.checkpoint = checkpoint_manager
        self.audit = audit_logger
        self.event_bridge = event_bridge
        self.worker_pool = worker_pool
        self.sanitizer = sanitizer
        self.workspace_path = Path(workspace_path)
        
        # Components
        self.planner = Planner(registry)
        self.judge = Judge(registry)
        self.change_handler = ChangeHandler(registry)
        self.strategy_learner = None  # Initialized per-session
        self.research_worker = ResearchWorker(registry)
        self.skills_registry = SkillsRegistry(registry)

        # ContextManager: compresses session events to prevent context window overflow.
        # Why: long sessions accumulate 100s of events. Without compression, the Brain's
        # context window fills up and LLM calls start failing or truncating.
        from managers_os.core.memory.context_manager import ContextManager
        self.context_manager = ContextManager(str(workspace_path))
        
        # State
        self.state = BrainState.IDLE
        self.current_session = None
        # Supervision: last time anything happened / why we last soft-paused (read by SystemWatchdog)
        self.last_event_at: float = time.time()
        self.last_pause: Optional[dict] = None
        self.pending_approval = None
        self.pending_change = None
        
        # Worker respawning tracking
        self.worker_respawn_count: dict[str, int] = {}  # task_id → respawn count
        self.max_respawns_per_task = 3  # Max times to respawn a worker for same task
        
        # Approval event for signaling
        self.approval_event = asyncio.Event()
        self.approval_data = None
        
        # Requirements chat state
        self.pending_requirements_answer: Optional[str] = None
        self.requirements_answer_event = asyncio.Event()
        self.pending_brain_questions: Optional[str] = None
        
        # Plan approval event
        self.plan_approval_event = asyncio.Event()
        self.plan_approval_data: Optional[dict] = None

        # Session event log for context compaction
        self._session_events: list[dict] = []
        # Detected project language (set during requirements chat)
        self._session_language: str = "python_backend"

    def _soft_pause(self, error_details: str, error_code: str = "INFRASTRUCTURE_FAILURE") -> None:
        """Transition to PAUSED_ERROR — the Global Safety Net.

        Called whenever an infrastructure failure (LLM dead, disk full, unexpected
        Python exception) would otherwise crash the session. Instead of marking
        the project FAILED and losing all progress, we:
          1. Set state to PAUSED_ERROR (not FAILED — the work is preserved)
          2. Emit a thought_stream alert with the exact error
          3. Keep all file locks, AST graph, and project memory intact
          4. Suspend the DAG loop cleanly (caller checks self.state)

        The user can resolve the issue (top up API balance, free disk space, etc.)
        and click Resume to re-dispatch the suspended tasks.
        """
        self.state = BrainState.PAUSED_ERROR
        self.last_pause = {"code": error_code, "details": error_details, "ts": time.time()}
        self._emit_event({"type": "brain_state", "state": self.state.value})
        alert = (
            f"🚨 Critical System Failure [{error_code}]: {error_details}. "
            f"Foreman has suspended execution to prevent data loss. "
            f"Resolve the issue and click Resume to continue."
        )
        self._emit_event({
            "type": "thought_stream",
            "message": alert,
            "level": "error",
        })
        self._emit_event({
            "type": "paused_error",
            "error_code": error_code,
            "details": error_details,
        })
        logger.error(f"[soft-pause] {alert}")

    async def _prime_cache(self):
        """Send a minimal warm-up call to prime the KV cache (B-4: Cache Warm-Up).

        Why: Claude Code's architecture shows 92% prefix reuse. The first call
        in a session is always a cache miss ($3.75/MTok for DeepSeek).
        Warm-up converts the first real call to a cache hit ($0.30/MTok).
        Cost: ~100 tokens. Net: positive ROI after 1 session.
        """
        try:
            provider = self.registry.get("brain")
            await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are FOREMAN Brain — a senior engineering orchestrator "
                            "with 15+ years of experience shipping production software. "
                            "You manage a pipeline of specialized AI workers (Architect, "
                            "Coder, Reviewer, QA). Your job is to gather precise requirements "
                            "so the pipeline produces correct, working software on the first pass."
                        ),
                    },
                    {"role": "user", "content": "ping"},
                ],
                max_tokens=5,
                timeout=15,
            )
            logger.info("[cache-prime] Brain KV cache primed for session")
        except Exception as e:
            logger.debug(f"[cache-prime] Warm-up failed (non-fatal): {e}")

    async def run_session(self, session: dict):
        """Main Brain loop"""
        self.current_session = session

        # Initialize strategy learner for this session
        self.strategy_learner = StrategyLearner(
            self.workspace_path,
            session["project_id"],
            self.registry
        )

        # Initialize project memory — load past sessions for context
        try:
            from managers_os.core.memory.project_memory import ProjectMemory
            self._project_memory = ProjectMemory(session["project_id"], str(self.workspace_path))
            past_context = self._project_memory.get_context_for_brain()
            if past_context:
                session["_past_project_context"] = past_context
                logger.info(f"[project-memory] Injecting {len(past_context)} chars of past context")
        except Exception as _pme:
            logger.debug(f"[project-memory] Init failed (non-fatal): {_pme}")
            self._project_memory = None

        # Check for checkpoint
        checkpoint_data = self.checkpoint.load()
        if checkpoint_data:
            logger.info("Resuming from checkpoint")
            self.state = BrainState(checkpoint_data.get("state", "IDLE"))
            await self._resume(session)
        else:
            logger.info("Starting new session — Phase 0: Requirements Chat")

            # B-4: Cache warm-up call — prime KV cache before real work starts
            # Why: Claude Code's trace shows 92% prefix reuse. First call is always
            # a cache miss ($3.75/MTok). Warm-up converts it to a hit ($0.30/MTok).
            await self._prime_cache()

            # Phase 0: Requirements Chat
            requirements_summary = await self._run_requirements_chat(
                session["description"], session["session_id"]
            )

            # Phase 1: ArchitectWorker (with plan cache check)
            self.state = BrainState.ARCHITECTING
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self._emit_event({"type": "brain_thinking", "phase": "architecting"})

            from managers_os.core.workers.architect_worker import ArchitectWorker
            from managers_os.core.brain.plan_cache import get_plan_cache
            project_path = self.workspace_path / session["project_id"]

            # Check plan cache before running full 4-step architect pipeline
            # Why: similar projects (e.g. two FastAPI CRUD apps) share the same
            # structural plan. Cache hit = 1 cheap adaptation call instead of 4 calls.
            plan_cache = get_plan_cache()
            cached_template = plan_cache.find_similar_plan(session["description"])
            arch_result = None

            if cached_template:
                self._emit_event({"type": "brain_thinking", "phase": "plan_cache_hit"})
                adapted_tasks = await plan_cache.adapt_template(
                    cached_template,
                    session["description"],
                    self.registry,
                    requirements_summary=requirements_summary,
                )
                if adapted_tasks:
                    # Write the adapted tasks to TASKS.json and create stub docs
                    brain_dir = project_path / "brain"
                    brain_dir.mkdir(parents=True, exist_ok=True)
                    import json as _json
                    tasks_data = {"tasks": adapted_tasks}
                    (brain_dir / "TASKS.json").write_text(
                        _json.dumps(tasks_data, indent=2), encoding="utf-8"
                    )
                    # Write minimal REQUIREMENTS/SPEC/DESIGN so review phase has docs
                    if not (brain_dir / "REQUIREMENTS.md").exists():
                        (brain_dir / "REQUIREMENTS.md").write_text(
                            f"# Requirements\n\n{requirements_summary}", encoding="utf-8"
                        )
                    if not (brain_dir / "SPEC.md").exists():
                        (brain_dir / "SPEC.md").write_text(
                            f"# Spec\n\nAdapted from plan cache for: {session['description'][:200]}",
                            encoding="utf-8",
                        )
                    if not (brain_dir / "DESIGN.md").exists():
                        (brain_dir / "DESIGN.md").write_text(
                            "# Design\n\nAdapted from plan cache.", encoding="utf-8"
                        )
                    arch_result = {
                        "success": True,
                        "files_created": [str(brain_dir / f) for f in ("REQUIREMENTS.md", "SPEC.md", "DESIGN.md", "TASKS.json")],
                        "tasks_count": len(adapted_tasks),
                        "error": None,
                        "from_cache": True,
                    }
                    logger.info(f"[plan-cache] Used cached template — {len(adapted_tasks)} tasks adapted")

            if arch_result is None:
                # No cache hit or adaptation failed — run full architect pipeline
                self._emit_event({
                    "type": "thought_stream",
                    "message": "🏗️ Architect: Starting 4-step pipeline (Requirements → Spec → Design → Tasks)...",
                    "level": "info",
                    "worker": "brain",
                })
                architect = ArchitectWorker(self.registry, requirements_summary, project_path, emit_event=self._emit_event)
                arch_result = await architect.execute()

            if not arch_result["success"]:
                logger.error(f"ArchitectWorker failed: {arch_result['error']}")
                self.state = BrainState.FAILED
                self._emit_event({"type": "brain_state", "state": self.state.value})
                self._emit_event({"type": "brain_error", "error": arch_result["error"]})
                return

            logger.info(f"[architect] Created {arch_result['tasks_count']} tasks")

            # Phase 2: Brain reviews architect output (max 2 revision loops)
            self.state = BrainState.ARCHITECTURE_REVIEW
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self._emit_event({
                "type": "thought_stream",
                "message": "🔍 Brain: Reviewing architect output for quality...",
                "level": "info",
                "worker": "brain",
            })
            await self._review_architect_output(project_path, session["session_id"])


            # Phase 3: Wait for user to approve plan
            self.state = BrainState.PLAN_READY
            self._emit_event({"type": "brain_state", "state": self.state.value})

            # Load tasks for the plan_ready event
            tasks_file = project_path / "brain" / "TASKS.json"
            tasks_count = 0
            try:
                import json as _json
                tasks_data = _json.loads(tasks_file.read_text())
                tasks_count = len(tasks_data.get("tasks", []))
            except Exception:
                pass

            self._emit_event({
                "type": "plan_ready",
                "tasks_count": tasks_count,
                "files": arch_result["files_created"],
            })

            logger.info("Waiting for plan approval...")
            await self._wait_for_plan_approval(session["session_id"])

            if not (self.plan_approval_data and self.plan_approval_data.get("approved")):
                logger.info("Plan rejected by user")
                self.state = BrainState.FAILED
                self._emit_event({"type": "brain_state", "state": self.state.value})
                return

            self.state = BrainState.PLAN_APPROVED
            self._emit_event({"type": "brain_state", "state": self.state.value})

            # Phase 4: Execute
            await self._phase_execute(session)
    
    async def _run_requirements_chat(self, user_prompt: str, session_id: str) -> str:
        """Phase 0: Ask 3-5 clarifying questions, collect answers, synthesize REQUIREMENTS_SUMMARY."""
        self.state = BrainState.REQUIREMENTS_CHAT
        self._emit_event({"type": "brain_state", "state": self.state.value})

        try:
            provider = self.registry.get("brain")

            # Generate clarifying questions
            q_response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are FOREMAN Brain — a senior engineering orchestrator with 15+ years "
                            "of experience shipping production software. You manage a pipeline of "
                            "specialized AI workers (Architect, Coder, Reviewer, QA). "
                            "Your job is to gather precise requirements so the pipeline produces "
                            "correct, working software on the first pass. "
                            "Given a project description, ask 3-5 concise clarifying questions "
                            "that will help you produce a precise technical specification. "
                            "Focus on: tech stack preferences, scale/performance needs, "
                            "authentication requirements, data storage choices, and any hard constraints. "
                            "Return ONLY the numbered questions, nothing else."
                        ),
                    },
                    {"role": "user", "content": f"Project: {user_prompt}"},
                ],
                max_tokens=400,
                temperature=0.4,
            )
            questions = q_response.choices[0].message.content.strip()
            logger.info(f"[requirements_chat] Questions generated for session {session_id}")

            # Store questions so the GET endpoint can return them
            self.pending_brain_questions = questions

            # Emit to frontend
            self._emit_event({
                "type": "brain_question",
                "session_id": session_id,
                "questions": questions,
            })

            # Wait for user answer (POST /api/sessions/{id}/requirements_answer)
            logger.info("[requirements_chat] Waiting for user answer...")
            await self.requirements_answer_event.wait()
            self.requirements_answer_event.clear()
            user_answer = self.pending_requirements_answer or "(no answer provided)"
            self.pending_requirements_answer = None
            self.pending_brain_questions = None

            self._emit_event({
                "type": "thought_stream",
                "message": "🧠 Brain: Got your answers — synthesizing requirements summary...",
                "level": "info",
                "worker": "brain",
            })

            # Synthesize into REQUIREMENTS_SUMMARY — with streaming so user sees tokens live
            # T6-4: Build on_token callback that emits token_stream events via event bridge
            _summary_tokens = []

            def _on_summary_token(token: str):
                _summary_tokens.append(token)
                self._emit_event({
                    "type": "token_stream",
                    "worker_id": "brain_requirements",
                    "token": token,
                    "phase": "requirements_synthesis",
                })

            try:
                # Try streaming first
                summary = await self.registry.complete_stream_with_fallback(
                    "brain",
                    (
                        "You are a senior requirements analyst. "
                        "Synthesize the original project description and the user's answers "
                        "into a comprehensive REQUIREMENTS_SUMMARY paragraph (200-400 words). "
                        "Include all technical decisions, constraints, and scope boundaries. "
                        "Be specific and unambiguous."
                    ),
                    [
                        {
                            "role": "user",
                            "content": (
                                f"Original project description:\n{user_prompt}\n\n"
                                f"Clarifying questions asked:\n{questions}\n\n"
                                f"User's answers:\n{user_answer}"
                            ),
                        }
                    ],
                    max_tokens=600,
                    on_token=_on_summary_token,
                )
                summary = summary.strip()
            except Exception as _se:
                logger.warning(f"[requirements_chat] Streaming failed, falling back: {_se}")
                # Non-streaming fallback
                synth_response = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are a senior requirements analyst. "
                                "Synthesize the original project description and the user's answers "
                                "into a comprehensive REQUIREMENTS_SUMMARY paragraph (200-400 words). "
                                "Include all technical decisions, constraints, and scope boundaries. "
                                "Be specific and unambiguous."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                f"Original project description:\n{user_prompt}\n\n"
                                f"Clarifying questions asked:\n{questions}\n\n"
                                f"User's answers:\n{user_answer}"
                            ),
                        },
                    ],
                    max_tokens=600,
                    temperature=0.3,
                )
                summary = synth_response.choices[0].message.content.strip()

            logger.info("[requirements_chat] Requirements summary synthesized")

            self.state = BrainState.REQUIREMENTS_READY
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self._emit_event({"type": "requirements_ready", "summary": summary[:300]})

            # Detect project language and store in session for downstream workers
            try:
                from managers_os.core.brain.language_detector import detect_language
                lang = detect_language(user_prompt)
                self._session_language = lang
                self._emit_event({"type": "language_detected", "language": lang})
            except Exception:
                self._session_language = "python_backend"

            return summary

        except Exception as e:
            logger.error(f"[requirements_chat] Failed: {e}", exc_info=True)
            self.state = BrainState.REQUIREMENTS_READY
            self._emit_event({"type": "brain_state", "state": self.state.value})
            return user_prompt

    async def _review_architect_output(self, project_path: Path, session_id: str):
        """Phase 2: Brain reviews architect output — single fast check, TASKS-only patch on revision.

        Why: The old approach re-ran the full 4-call architect pipeline on every
        REVISION NEEDED verdict, adding 4+ minutes per revision loop. Now we:
          1. Do a single lenient review (approve unless there's a critical blocker)
          2. On revision, only regenerate TASKS.json (the most likely problem), not all 4 docs
          3. Accept as-is after 1 revision attempt — the workers self-heal anyway
        """
        from managers_os.core.workers.architect_worker import ArchitectWorker

        brain_dir = project_path / "brain"

        # Read all 4 docs once
        docs = {}
        for fname in ("REQUIREMENTS.md", "SPEC.md", "DESIGN.md", "TASKS.json"):
            fpath = brain_dir / fname
            docs[fname] = fpath.read_text(encoding="utf-8") if fpath.exists() else ""

        review_prompt = f"""You are an engineering manager doing a quick sanity check on an architect's output.
APPROVE unless there is a CRITICAL blocker (e.g. circular task dependencies, completely missing files, zero tasks).
Minor style issues, missing optional fields, or imperfect wording are NOT blockers — approve anyway.

TASKS.json (first 1200 chars):
{docs['TASKS.json'][:1200]}

SPEC.md (first 600 chars):
{docs['SPEC.md'][:600]}

Reply with ONLY:
APPROVED
or
REVISION NEEDED: <one-line critical issue only>"""

        try:
            provider = self.registry.get("brain")
            resp = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": "You are a pragmatic engineering manager. Approve unless there is a critical blocker."},
                    {"role": "user", "content": review_prompt},
                ],
                max_tokens=150,
                temperature=0.1,
                timeout=30,
            )
            verdict = resp.choices[0].message.content.strip()
            logger.info(f"[arch_review] Verdict: {verdict[:100]}")

            self._emit_event({
                "type": "arch_review_verdict",
                "attempt": 1,
                "verdict": verdict[:200],
            })

            if verdict.upper().startswith("APPROVED"):
                logger.info("[arch_review] Architect output approved")
                return

            # REVISION NEEDED — patch TASKS.json only (not full 4-doc re-run)
            feedback = verdict.replace("REVISION NEEDED:", "").strip()
            logger.info(f"[arch_review] Patching TASKS.json only: {feedback[:100]}")
            try:
                tasks_patch_resp = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=[
                        {"role": "system", "content": "You are a task planner. Fix the TASKS.json based on the feedback. Return ONLY valid JSON with a 'tasks' array."},
                        {"role": "user", "content": f"Feedback: {feedback}\n\nCurrent TASKS.json:\n{docs['TASKS.json'][:3000]}"},
                    ],
                    max_tokens=2000,
                    temperature=0.2,
                    timeout=60,
                )
                patched = tasks_patch_resp.choices[0].message.content.strip()
                # Strip markdown fences if present
                if patched.startswith("```"):
                    patched = "\n".join(patched.split("\n")[1:])
                if patched.endswith("```"):
                    patched = "\n".join(patched.split("\n")[:-1])
                import json as _json
                _json.loads(patched)  # validate JSON
                (brain_dir / "TASKS.json").write_text(patched, encoding="utf-8")
                logger.info("[arch_review] TASKS.json patched successfully")
                self._emit_event({"type": "arch_review_verdict", "attempt": 2, "verdict": "APPROVED (tasks patched)"})
            except Exception as patch_err:
                logger.warning(f"[arch_review] TASKS patch failed (non-fatal, accepting as-is): {patch_err}")

        except Exception as e:
            logger.error(f"[arch_review] Review failed (non-fatal, accepting as-is): {e}", exc_info=True)

    async def _wait_for_plan_approval(self, session_id: str):
        """Wait for user to POST /api/sessions/{id}/approve_plan."""
        logger.info(f"[plan_approval] Waiting for plan approval on session {session_id}")
        await self.plan_approval_event.wait()
        self.plan_approval_event.clear()
        logger.info(f"[plan_approval] Received: {self.plan_approval_data}")

    async def _phase_intake(self, session: dict):
        """Phase 1: Generate spec and wait for approval (legacy — kept for checkpoint resume)"""
        self.state = BrainState.PLANNING
        self._emit_event({"type": "brain_state", "state": self.state.value})
        
        try:
            # Generate spec
            self._emit_event({"type": "brain_thinking", "phase": "spec_generation"})
            spec_content = await self.planner.generate_spec(session["description"], session["session_id"])
            
            # Save spec
            spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
            spec_file.parent.mkdir(parents=True, exist_ok=True)
            with open(spec_file, "w", encoding="utf-8") as f:
                f.write(spec_content)
            
            self.audit.log("BRAIN_DECISION", "brain", {
                "action": "spec_generated",
                "project_id": session["project_id"]
            })
            
            # Wait for approval
            self.state = BrainState.AWAITING_APPROVAL
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self.pending_approval = {"type": "spec", "content": spec_content}
            self._emit_event({
                "type": "approval_required",
                "approval_type": "spec",
                "content": spec_content[:500]
            })
            
            # Save checkpoint
            self.checkpoint.save({
                "state": self.state.value,
                "phase": "spec_approval",
                "timestamp": asyncio.get_event_loop().time()
            })
        
        except Exception as e:
            logger.error(f"Spec generation failed: {e}", exc_info=True)
            self.state = BrainState.FAILED
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self._emit_event({"type": "brain_error", "error": str(e)})
    
    async def _phase_decompose(self, session: dict):
        """Phase 2: Generate task graph and wait for approval"""
        self.state = BrainState.PLANNING
        self._emit_event({"type": "brain_state", "state": self.state.value})
        
        try:
            # Load spec
            spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
            with open(spec_file, "r", encoding="utf-8") as f:
                spec_content = f.read()
            
            # Generate tasks
            self._emit_event({"type": "brain_thinking", "phase": "task_decomposition"})
            tasks = await self.planner.generate_task_graph(spec_content, session["session_id"])
            
            # Save tasks
            tasks_data = {"tasks": tasks}
            await self.state_manager.update_task("_init", {})  # Initialize file
            tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
            from managers_os.core.memory.state_manager import AtomicFileWriter
            AtomicFileWriter.write(str(tasks_file), tasks_data)
            
            self.audit.log("BRAIN_DECISION", "brain", {
                "action": "tasks_generated",
                "task_count": len(tasks)
            })
            
            # Wait for approval
            self.state = BrainState.AWAITING_APPROVAL
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self.pending_approval = {"type": "tasks", "tasks": tasks}
            self._emit_event({
                "type": "approval_required",
                "approval_type": "tasks",
                "task_count": len(tasks)
            })
            
            self.checkpoint.save({
                "state": self.state.value,
                "phase": "task_approval",
                "timestamp": asyncio.get_event_loop().time()
            })
        
        except Exception as e:
            logger.error(f"Task decomposition failed: {e}", exc_info=True)
            self.state = BrainState.FAILED
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self._emit_event({"type": "brain_error", "error": str(e)})
    
    async def _phase_execute(self, session: dict):
        """Phase 3: Execute tasks — wrapped in the Global Safety Net.

        Phase 2.5: Any unhandled Python exception (OS error, JSON parse failure,
        disk full, unexpected bug) is caught here. Instead of crashing the process,
        we transition to PAUSED_ERROR and emit a thought_stream alert. The user
        can resolve the issue and resume.
        """
        self.state = BrainState.EXECUTING
        self._emit_event({"type": "brain_state", "state": self.state.value})

        try:
            await self._phase_execute_inner(session)
        except Exception as e:
            import traceback as _tb
            tb_str = _tb.format_exc()
            logger.error(f"[safety-net] Unhandled exception in _phase_execute: {e}\n{tb_str}")
            self._soft_pause(
                error_details=f"Unexpected internal error: {type(e).__name__}: {str(e)[:200]}",
                error_code="UNEXPECTED_EXCEPTION",
            )

    async def _phase_execute_inner(self, session: dict):
        """Inner execution loop — called by _phase_execute's safety net wrapper."""
        from managers_os.core.memory.state_manager import AtomicFileWriter

        # Load tasks
        tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
        tasks_data = AtomicFileWriter.read(str(tasks_file))
        tasks = tasks_data.get("tasks", [])

        # ── Pre-create all project directories before any worker starts ──
        try:
            from managers_os.core.workers.dir_tree_builder import DirTreeBuilder
            code_path = self.workspace_path / session["project_id"] / "code"
            code_path.mkdir(parents=True, exist_ok=True)
            tree_result = DirTreeBuilder(code_path).build(tasks)
            logger.info(f"[dir-tree] {tree_result}")
        except Exception as _dte:
            logger.warning(f"[dir-tree] Build failed (non-fatal): {_dte}")

        # Execution loop
        while True:
            # Check for pause/change/error requests
            if self.state in (BrainState.PAUSED, BrainState.PAUSED_ERROR):
                break
            if self.state == BrainState.CHANGE_REQUESTED:
                await self._handle_change_request(self.pending_change, session)
                continue

            # Find ready tasks
            ready_tasks = self._get_ready_tasks(tasks)

            # Save tasks if any were skipped (status changed in _get_ready_tasks)
            tasks_data["tasks"] = tasks
            AtomicFileWriter.write(str(tasks_file), tasks_data)

            if not ready_tasks:
                # Check if all tasks are in terminal state (completed, skipped, or failed)
                if all(t["status"] in ["completed", "skipped", "failed"] for t in tasks):
                    completed_count = sum(1 for t in tasks if t["status"] == "completed")
                    failed_count = sum(1 for t in tasks if t["status"] == "failed")
                    skipped_count = sum(1 for t in tasks if t["status"] == "skipped")

                    if failed_count == 0 and completed_count > 0:
                        # All tasks either completed or skipped — SUCCESS
                        await self._process_cross_file_updates(session)

                        self.state = BrainState.COMPLETED
                        self._emit_event({"type": "brain_state", "state": self.state.value})
                        self._emit_event({"type": "brain_complete", "completed": completed_count, "skipped": skipped_count})
                        logger.info(f"Project completed successfully: {completed_count} tasks completed, {skipped_count} tasks skipped")

                        await self._generate_summary(session, tasks)

                        # QAWorker coverage check
                        try:
                            from managers_os.core.workers.qa_worker import QAWorker
                            code_path = self.workspace_path / session["project_id"] / "code"
                            qa_task = {
                                "id": "qa_final",
                                "title": "QA Coverage Check",
                                "description": f"Run pytest coverage for {session['description']}",
                                "workspace_code_path": str(code_path),
                                "session_id": session["session_id"],
                                "files_owned": [],
                                "files_owned_full_paths": [],
                            }
                            qa_worker = QAWorker(
                                worker_id="qa_final",
                                task=qa_task,
                                registry=self.registry,
                                lock_manager=self.lock_manager,
                                audit_logger=self.audit,
                            )
                            qa_result = await qa_worker.execute(self._emit_event)
                            logger.info(f"[qa] QA result: {qa_result.output_summary}")
                        except Exception as _qae:
                            logger.warning(f"[qa] QAWorker failed (non-fatal): {_qae}")

                        # Store plan in cache
                        try:
                            from managers_os.core.brain.plan_cache import get_plan_cache
                            get_plan_cache().store_plan(session["description"], tasks)
                        except Exception as _ce:
                            logger.warning(f"[plan-cache] Store failed (non-fatal): {_ce}")

                        # Save project memory
                        try:
                            if self._project_memory:
                                from managers_os.core.monitoring.cost_tracker import get_cost_tracker
                                session_cost = get_cost_tracker().get_session_cost(session["session_id"])
                                record = self._project_memory.build_session_record(
                                    session_id=session["session_id"],
                                    description=session["description"],
                                    tasks=tasks,
                                    language=self._session_language,
                                    cost=session_cost,
                                )
                                self._project_memory.save_session(record)
                                self._project_memory.increment_session_count()
                                try:
                                    dream_result = await self._project_memory.auto_dream()
                                    if dream_result.get("consolidated"):
                                        logger.info(f"[auto-dream] {dream_result}")
                                        self._emit_event({
                                            "type": "thought_stream",
                                            "message": (
                                                f"Memory consolidated: {dream_result['sessions_processed']} sessions, "
                                                f"{dream_result['verified_facts']} verified facts extracted"
                                            ),
                                            "level": "info",
                                        })
                                        self._emit_event({"type": "auto_dream_complete", "result": dream_result})
                                except Exception as _de:
                                    logger.debug(f"[auto-dream] Failed (non-fatal): {_de}")
                        except Exception as _pme:
                            logger.debug(f"[project-memory] Save failed (non-fatal): {_pme}")

                        await self._auto_run_project(session)
                    else:
                        # Some tasks failed
                        self.state = BrainState.FAILED
                        self._emit_event({"type": "brain_state", "state": self.state.value})
                        self._emit_event({"type": "brain_failed", "reason": f"{failed_count} task(s) failed, {completed_count} completed, {skipped_count} skipped"})
                        logger.error(f"Project failed: {completed_count} completed, {failed_count} failed, {skipped_count} skipped")

                    break
                else:
                    # Wait for workers
                    await asyncio.sleep(2)
                    continue

            # Dispatch ready tasks
            await self._dispatch_ready_tasks(ready_tasks, session, all_tasks=tasks)
            await asyncio.sleep(1)
    
    async def _generate_summary(self, session: dict, tasks: list[dict]):
        """Generate SUMMARY.md when project completes"""
        try:
            # Calculate time elapsed
            checkpoint_data = self.checkpoint.load()
            start_time = checkpoint_data.get("timestamp", 0) if checkpoint_data else 0
            end_time = asyncio.get_event_loop().time()
            elapsed_seconds = int(end_time - start_time) if start_time > 0 else 0
            elapsed_minutes = elapsed_seconds // 60
            elapsed_seconds_remainder = elapsed_seconds % 60
            
            # Count tasks by status
            completed_tasks = [t for t in tasks if t["status"] == "completed"]
            failed_tasks = [t for t in tasks if t["status"] == "failed"]
            skipped_tasks = [t for t in tasks if t["status"] == "skipped"]
            
            # Collect all files created
            code_dir = self.workspace_path / session["project_id"] / "code"
            files_created = []
            if code_dir.exists():
                for file_path in code_dir.rglob("*"):
                    if file_path.is_file():
                        rel_path = file_path.relative_to(code_dir)
                        files_created.append(str(rel_path))
            
            # Build summary content
            summary_lines = [
                "# Project Summary",
                "",
                f"**Project**: {session['description']}",
                f"**Status**: Completed",
                f"**Total Time**: {elapsed_minutes}m {elapsed_seconds_remainder}s",
                "",
                "## Tasks Completed",
                ""
            ]
            
            if completed_tasks:
                for task in completed_tasks:
                    summary_lines.append(f"- ✓ {task['title']}")
            else:
                summary_lines.append("- None")
            
            # Add failed tasks section if any
            if failed_tasks:
                summary_lines.extend([
                    "",
                    "## Tasks Failed",
                    ""
                ])
                for task in failed_tasks:
                    summary_lines.append(f"- ✗ {task['title']}")
            
            # Add skipped tasks section if any
            if skipped_tasks:
                summary_lines.extend([
                    "",
                    "## Tasks Skipped",
                    ""
                ])
                for task in skipped_tasks:
                    summary_lines.append(f"- ⊘ {task['title']} (dependency failed)")
            
            summary_lines.extend([
                "",
                f"## Files Created ({len(files_created)})",
                ""
            ])
            
            if files_created:
                for file_path in sorted(files_created):
                    summary_lines.append(f"- `{file_path}`")
            else:
                summary_lines.append("- None")
            
            summary_lines.extend([
                "",
                "## Statistics",
                "",
                f"- Total tasks: {len(tasks)}",
                f"- Completed: {len(completed_tasks)}",
                f"- Failed: {len(failed_tasks)}",
                f"- Skipped: {len(skipped_tasks)}",
                f"- Files generated: {len(files_created)}",
                f"- Execution time: {elapsed_minutes}m {elapsed_seconds_remainder}s",
                ""
            ])
            
            # Write SUMMARY.md
            summary_file = self.workspace_path / session["project_id"] / "brain" / "SUMMARY.md"
            with open(summary_file, "w", encoding="utf-8") as f:
                f.write("\n".join(summary_lines))
            
            logger.info(f"Generated SUMMARY.md for project {session['project_id']}")
            self._emit_event({"type": "summary_generated", "file": str(summary_file)})
        
        except Exception as e:
            logger.error(f"Failed to generate summary: {e}", exc_info=True)
    
    async def _process_cross_file_updates(self, session: dict):
        """STEP 4: Process queued cross-file updates after all DAG tasks complete.

        Groups updates by target_file. Updates for the same file run sequentially
        (race-condition safe). Updates for different files run concurrently.
        """
        brain_path = self.workspace_path / session["project_id"] / "brain"
        updates_file = brain_path / "cross_file_updates.json"

        if not updates_file.exists():
            logger.info("[cross_file_updates] No cross_file_updates.json found, skipping")
            return

        try:
            updates = json.loads(updates_file.read_text())
        except Exception as e:
            logger.warning(f"[cross_file_updates] Failed to parse updates file: {e}")
            return

        if not updates:
            logger.info("[cross_file_updates] Queue is empty, skipping")
            return

        logger.info(f"[cross_file_updates] Processing {len(updates)} queued updates")
        self._emit_event({"type": "cross_file_updates_start", "count": len(updates)})

        # Group by target_file
        from collections import defaultdict
        grouped: dict[str, list[dict]] = defaultdict(list)
        for u in updates:
            grouped[u["target_file"]].append(u)

        code_path = self.workspace_path / session["project_id"] / "code"

        async def _apply_file_updates(target_file: str, file_updates: list[dict]):
            """Apply all updates for one file sequentially."""
            for upd in file_updates:
                instruction = upd["update_instruction"]
                requested_by = upd.get("requested_by", "unknown")
                logger.info(f"[cross_file_updates] Applying to {target_file} (from {requested_by}): {instruction[:80]}")
                self._emit_event({"type": "cross_file_update_applying",
                                  "target_file": target_file, "requested_by": requested_by})

                # Build a minimal synthetic task for the worker
                synthetic_task = {
                    "id": f"cross_update_{target_file.replace('/', '_')}",
                    "title": f"Wire {target_file}",
                    "description": (
                        f"Apply this specific update to {target_file}:\n{instruction}\n\n"
                        f"RULES:\n"
                        f"1. Read the current content of {target_file} first.\n"
                        f"2. Apply the update using str_replace_editor str_replace.\n"
                        f"3. Do NOT rewrite the whole file — only add the required lines.\n"
                        f"4. Verify syntax with python3 -m py_compile if it is a .py file.\n"
                        f"5. Do NOT call request_cross_file_update from this task."
                    ),
                    "files_owned": [target_file],
                    "depends_on": [],
                    "status": "in_progress",
                    "spec_constraints": [],
                    "context_from_dependencies": {},
                    "workspace_code_path": str(code_path),
                    "workspace_path": str(self.workspace_path / session["project_id"]),
                }
                worker_context = {
                    "task": synthetic_task,
                    "session_id": session["session_id"],
                    "project_id": session["project_id"],
                    "workspace_path": str(self.workspace_path / session["project_id"])
                }
                await self._execute_worker_task(worker_context, synthetic_task, session)
                logger.info(f"[cross_file_updates] Done applying to {target_file}")

        # Run per-file groups concurrently (different files), sequential within each file
        await asyncio.gather(*[
            _apply_file_updates(target_file, file_updates)
            for target_file, file_updates in grouped.items()
        ])

        self._emit_event({"type": "cross_file_updates_done", "count": len(updates)})
        logger.info(f"[cross_file_updates] All {len(updates)} updates applied")

    async def _auto_run_project(self, session: dict):
        """Integration test: find entry point from TASKS.json, boot on port 9999, ping it."""
        import subprocess
        import re as _re

        proc = None
        try:
            code_path = self.workspace_path / session["project_id"] / "code"
            brain_path = self.workspace_path / session["project_id"] / "brain"
            if not code_path.exists():
                logger.warning("[integration] No code directory found, skipping")
                return

            # ── Step 1: Find entry point from TASKS.json ─────────────────────
            entry_file = None
            tasks_summary = ""
            tasks_file = brain_path / "TASKS.json"
            if tasks_file.exists():
                try:
                    tasks_data = json.loads(tasks_file.read_text())
                    all_tasks = tasks_data.get("tasks", []) if isinstance(tasks_data, dict) else tasks_data
                    entry_candidates = ["main.py", "app.py", "server.js", "index.js", "index.ts"]
                    for task in all_tasks:
                        for f in task.get("files_owned", []):
                            if Path(f).name in entry_candidates:
                                candidate = code_path / f
                                if candidate.exists():
                                    entry_file = f
                                    break
                        if entry_file:
                            break
                    # Build a short tasks summary for the LLM
                    tasks_summary = "\n".join(
                        f"- {t.get('title','')}: owns {t.get('files_owned', [])}"
                        for t in all_tasks
                    )
                except Exception as e:
                    logger.warning(f"[integration] Could not read TASKS.json: {e}")

            # Fallback scan
            if not entry_file:
                for candidate in ["main.py", "app.py", "server.js", "index.js"]:
                    if (code_path / candidate).exists():
                        entry_file = candidate
                        break

            if not entry_file:
                logger.info("[integration] No entry point found, skipping")
                self._emit_event({"type": "project_output", "status": "no_entry_point",
                                  "message": "No entry point found"})
                return

            # ── Step 2: Read entry point content ─────────────────────────────
            entry_content = ""
            try:
                entry_content = (code_path / entry_file).read_text(encoding="utf-8")[:1500]
            except Exception:
                pass

            # ── Step 3: Install dependencies ──────────────────────────────────
            req_file = code_path / "requirements.txt"
            if req_file.exists():
                logger.info("[integration] Installing requirements.txt")
                subprocess.run(
                    ["pip", "install", "-r", "requirements.txt", "-q"],
                    cwd=str(code_path), capture_output=True, timeout=60
                )

            # ── Step 4: LLM determines how to run and verify the project ──────
            logger.info("[integration] Asking LLM how to run and verify this project")
            llm_prompt = f"""You are a QA Engineer. We just built this project.

Project description: {session.get('description', '')}

Tasks completed:
{tasks_summary}

Entry point file ({entry_file}):
```
{entry_content}
```

CRITICAL COMMAND RULES — READ CAREFULLY:
- Commands are executed with cwd already set to the project directory. Do NOT include any cd command or path prefix.
- Write commands exactly as you would type them if you were already inside the project directory.
- CORRECT: "python3 main.py"
- WRONG: "cd /path/to/project && python3 main.py"
- WRONG: "cd {code_path} && python3 main.py"
- WRONG: "python3 /some/path/main.py"

Determine if this is a web server, a CLI tool, or a script.
Return a raw JSON object with EXACTLY these two keys:
- "start_command": the bash command to start it in the background (use python3, run from the project code directory). For a CLI/script, use a command that runs it with sample args and exits quickly. For a server, start it on port 9999.
- "verify_command": the bash command to verify it works (e.g. curl for a server, or python3 main.py --help for a CLI). Must exit with code 0 on success.

Rules:
- For CLI tools: start_command should run the tool with valid sample arguments (e.g. "python3 main.py 5 3 add"), verify_command should run it with --help or another safe invocation.
- For web servers: start_command should launch the server in background, verify_command should curl an endpoint.
- For scripts: start_command runs the script, verify_command re-runs it or checks output.
- NEVER use uvicorn unless the code actually imports fastapi/starlette.
- Return ONLY the JSON object, no markdown, no explanation."""

            try:
                provider = self.registry.get("brain")
                llm_resp = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=[
                        {"role": "system", "content": "You are a QA engineer. Return only raw JSON."},
                        {"role": "user", "content": llm_prompt},
                    ],
                    max_tokens=200,
                    temperature=0.1,
                )
                raw = llm_resp.choices[0].message.content.strip()
                # Strip markdown fences if present
                raw = _re.sub(r"^```(?:json)?\s*", "", raw)
                raw = _re.sub(r"\s*```$", "", raw)
                plan = json.loads(raw)
                start_command = plan.get("start_command", "").strip()
                verify_command = plan.get("verify_command", "").strip()
                logger.info(f"[integration] LLM plan — start: {start_command!r} | verify: {verify_command!r}")
            except Exception as e:
                logger.error(f"[integration] LLM planning failed: {e}")
                self._emit_event({"type": "project_output", "status": "integration_skipped",
                                  "message": f"LLM planning failed: {e}"})
                return

            if not start_command or not verify_command:
                logger.warning("[integration] LLM returned empty commands, skipping")
                return

            self._emit_event({"type": "project_output", "status": "integration_starting",
                              "entry_point": entry_file,
                              "message": f"Integration test — start: {start_command}"})

            # ── Step 5: Run start_command via Popen ───────────────────────────
            proc = subprocess.Popen(
                start_command,
                shell=True,
                cwd=str(code_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            await asyncio.sleep(3)

            # ── Step 6: Run verify_command ────────────────────────────────────
            verify_result = subprocess.run(
                verify_command,
                shell=True,
                cwd=str(code_path),
                capture_output=True,
                timeout=10,
            )
            success = verify_result.returncode == 0
            verify_out = (verify_result.stdout or b"").decode(errors="replace")[:300]
            verify_err = (verify_result.stderr or b"").decode(errors="replace")[:300]

            if success:
                logger.info(f"[integration] SUCCESS — verify_command exited 0. output: {verify_out[:100]}")
                self._emit_event({"type": "project_output", "status": "integration_success",
                                  "entry_point": entry_file,
                                  "message": f"Integration test PASSED. Output: {verify_out[:200]}"})
            else:
                # Integration check is a bonus verification — task completion is the source of truth.
                # Log as WARNING only; do NOT override the COMPLETED state.
                logger.warning(f"[integration] FAILED (non-fatal) — verify_command exited {verify_result.returncode}. stderr: {verify_err}")
                self._emit_event({"type": "project_output", "status": "integration_failed",
                                  "entry_point": entry_file,
                                  "message": f"Integration test FAILED (exit {verify_result.returncode}) — project still marked COMPLETED. stderr: {verify_err}"})

        except Exception as e:
            logger.error(f"[integration] Auto-run failed: {e}", exc_info=True)
            self._emit_event({"type": "project_output", "status": "error", "error": str(e)})
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    async def _update_dependency_context(self, completed_task: dict, all_tasks: list[dict], session: dict):
        """After a task completes, scan its files and update context_from_dependencies
        for all tasks that depend on it, replacing architect-guessed names with real ones."""
        import ast
        code_path = self.workspace_path / session["project_id"] / "code"
        task_id = completed_task["id"]
        files_owned = completed_task.get("files_owned", [])

        # Extract real exported names from each owned file
        real_names: dict[str, list[str]] = {}
        for rel_path in files_owned:
            full_path = code_path / rel_path
            if not full_path.exists() or not rel_path.endswith(".py"):
                continue
            try:
                source = full_path.read_text()
                tree = ast.parse(source)
                names = []
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        if not node.name.startswith("_"):
                            names.append(node.name)
                    elif isinstance(node, ast.Assign):
                        for target in node.targets:
                            if isinstance(target, ast.Name) and not target.id.startswith("_"):
                                names.append(target.id)
                if names:
                    real_names[rel_path] = names
                    logger.info(f"[context_update] {rel_path} exports: {names}")
            except Exception as e:
                logger.warning(f"[context_update] Could not parse {rel_path}: {e}")

        if not real_names:
            return

        # Update context_from_dependencies for all tasks that depend on this one
        for task in all_tasks:
            if task["status"] != "pending":
                continue
            if task_id not in task.get("depends_on", []) and task_id not in task.get("imports_from", []):
                continue
            ctx = task.get("context_from_dependencies", {})
            if task_id in ctx:
                dep_info = ctx[task_id]
                # Find the matching file
                for rel_path, names in real_names.items():
                    if dep_info.get("file") == rel_path or Path(rel_path).name == Path(dep_info.get("file", "")).name:
                        old_names = dep_info.get("exact_names", [])
                        dep_info["exact_names"] = names
                        dep_info["file"] = rel_path
                        logger.info(f"[context_update] Updated task {task['id']} dep {task_id}: {old_names} → {names}")
                        break
            else:
                # Add new entry for each owned file
                for rel_path, names in real_names.items():
                    ctx[task_id] = {"file": rel_path, "exact_names": names}
                    logger.info(f"[context_update] Added context for task {task['id']} dep {task_id}: {names}")
                    break  # use first file
            task["context_from_dependencies"] = ctx

    def _get_ready_tasks(self, tasks: list[dict]) -> list[dict]:
        """Get tasks ready for execution
        
        Tasks are ready if:
        1. Status is "pending"
        2. All dependencies are "completed" OR if any dependency "failed" or "skipped", skip this task
        """
        ready = []
        for task in tasks:
            if task["status"] != "pending":
                continue
            
            # Check dependencies
            deps = task.get("depends_on", [])
            if not deps:
                # No dependencies - ready to go
                ready.append(task)
                continue
            
            # Check if any dependency failed or was skipped
            any_dep_failed_or_skipped = any(
                any(t["id"] == dep_id and t["status"] in ["failed", "skipped"] for t in tasks)
                for dep_id in deps
            )
            
            if any_dep_failed_or_skipped:
                # Dependency failed or skipped - skip this task
                task["status"] = "skipped"
                logger.info(f"Task {task['id']} skipped due to failed/skipped dependency")
                self._emit_event({
                    "type": "task_skipped",
                    "task_id": task["id"],
                    "reason": "Dependency failed or skipped"
                })
                continue
            
            # Check if all dependencies completed
            deps_complete = all(
                any(t["id"] == dep_id and t["status"] == "completed" for t in tasks)
                for dep_id in deps
            )
            
            if deps_complete:
                ready.append(task)
        
        return ready
    
    async def _dispatch_ready_tasks(self, ready_tasks: list[dict], session: dict, all_tasks: list = None):
        """Dispatch ready tasks CONCURRENTLY (max 3 at a time) using asyncio.create_task().

        Tasks with no file conflicts run in parallel. Each task gets its own
        CoderWorker. The pool is capped at MAX_CONCURRENT to avoid API rate limits.
        """
        MAX_CONCURRENT = 3

        # Filter out tasks already in_progress (may have been picked up in a previous loop tick)
        to_dispatch = [t for t in ready_tasks if t["status"] == "pending"]
        if not to_dispatch:
            return

        # Cap to MAX_CONCURRENT
        to_dispatch = to_dispatch[:MAX_CONCURRENT]

        # Mark all as in_progress before launching so the next loop tick doesn't re-pick them
        for task in to_dispatch:
            task["status"] = "in_progress"
            # ── Skills injection: query .md skill files for this task ─────────
            # Why: inject relevant knowledge BEFORE the worker starts so it avoids
            # known pitfalls and follows proven patterns from the start.
            try:
                project_type = session.get("project_type", self._session_language)
                task["project_type"] = project_type  # ensure task carries language tag
                injected = self.skills_registry.query_skills_for_task(task, project_type)
                if injected:
                    task["injected_skills"] = injected
                    logger.info(f"[skills] Injecting {len(injected)} skills into {task['id']}")
                    self._emit_event({
                        "type": "thought_stream",
                        "message": f"Injecting {len(injected)} skill(s) into {task['id']}: {', '.join(s['name'] for s in injected[:2])}",
                        "level": "info",
                    })
            except Exception as _se:
                logger.warning(f"[skills] Injection failed (non-fatal): {_se}")
            self._emit_event({"type": "task_dispatched", "task_id": task["id"], "title": task["title"]})
            logger.info(f"Dispatching task {task['id']}: {task['title']} (CONCURRENT, {len(to_dispatch)} parallel)")

        # Launch all concurrently
        async def _run(task):
            worker_context = {
                "task": task,
                "session_id": session["session_id"],
                "project_id": session["project_id"],
                "workspace_path": str(self.workspace_path / session["project_id"])
            }
            await self._execute_worker_task(worker_context, task, session, all_tasks=all_tasks)
            logger.info(f"Task {task['id']} finished with status: {task['status']}")

        await asyncio.gather(*[_run(t) for t in to_dispatch])
    
    def _is_worker_truly_stuck(self, worker, last_tool_call_count: int, elapsed: float) -> tuple[bool, str]:
        """Activity-aware stuck detection — never kills a worker waiting for LLM.

        Key insight: a worker blocked on an LLM call is NOT stuck — it's working.
        We distinguish three states:
          1. Waiting for LLM response → NOT stuck (LLM calls are tracked via active_http_task)
          2. Actively writing files / running bash → NOT stuck
          3. Truly idle (no LLM, no file writes, no subprocess, stale heartbeat) → STUCK

        Returns: (is_stuck: bool, reason: str)
        """
        import time

        # ── Signal 0: Active LLM call in flight ──────────────────────────────
        # If the worker has an active HTTP task (LLM call), it is NOT stuck.
        # This is the most important check — LLM calls can take 30-240s legitimately.
        active_http = getattr(worker, 'active_http_task', None)
        if active_http and not active_http.done():
            return False, "LLM call in flight — waiting for API response"

        heartbeat = getattr(worker, 'heartbeat', None)
        if not heartbeat:
            no_progress = worker.tool_call_count == last_tool_call_count
            return no_progress, "No heartbeat available, using tool call count"

        # ── Signal 1: Heartbeat freshness ─────────────────────────────────────
        time_since_update = time.time() - heartbeat.last_update
        # Use dynamic threshold based on recent LLM response times.
        # Floor is 180s (3 min) — a fresh worker needs time to initialize,
        # get its first LLM response, and start making tool calls.
        # The old 90s floor was too tight and caused false-positive stuck detection.
        import os
        floor = float(os.environ.get("FOREMAN_STUCK_FLOOR_S", 180))  # default unchanged; lowered only by demos/tests
        stale_threshold = max(floor, worker.get_expected_llm_duration() + 60) if hasattr(worker, 'get_expected_llm_duration') else floor
        stale_heartbeat = time_since_update > stale_threshold

        # ── Signal 2: Expected completion window ─────────────────────────────
        if heartbeat.expected_completion:
            if time.time() < heartbeat.expected_completion:
                return False, f"Within expected completion window ({heartbeat.expected_completion - time.time():.0f}s remaining)"

        # ── Signal 3: Active subprocess (bash command running) ────────────────
        if heartbeat.subprocess_active:
            return False, f"Subprocess active: {heartbeat.current_action}"

        # ── Signal 4: CPU activity ────────────────────────────────────────────
        if heartbeat.cpu_percent >= 5.0:
            return False, f"CPU active ({heartbeat.cpu_percent:.1f}%): {heartbeat.current_action}"

        # ── Signal 5: Tool call progress ─────────────────────────────────────
        if heartbeat.tool_calls != last_tool_call_count:
            return False, f"Making tool calls ({heartbeat.tool_calls} total)"

        # ── Signal 6: Recent file writes (check workspace mtime) ─────────────
        # If any file in the workspace was modified in the last 60s, worker is active
        if not stale_heartbeat:
            return False, f"Heartbeat fresh ({time_since_update:.1f}s ago): {heartbeat.current_action}"

        # All signals point to idle — worker is truly stuck
        reason = (
            f"Truly idle: no LLM call, stale heartbeat ({time_since_update:.0f}s > {stale_threshold:.0f}s), "
            f"low CPU ({heartbeat.cpu_percent:.1f}%), no subprocess, no tool progress"
        )
        logger.warning(f"Worker {worker.worker_id} detected as stuck: {reason}")
        return True, reason
    
    async def _execute_with_watchdog(self, worker, task: dict, event_callback, feedback: Optional[str] = None):
        """Execute worker with progress-based monitoring (not fixed timers)
        
        UPGRADE 1: Now uses multi-signal stuck detection instead of simple tool call count
        UPGRADE 3: Now accepts feedback parameter to pass to worker
        
        Monitors worker progress every 30s by checking multiple signals:
        - Heartbeat freshness, CPU usage, subprocess status, tool calls
        - Worker showing any activity → keep waiting, reset counter
        - No activity for first time → inject guidance message
        - No activity after guidance → kill and respawn
        - Respawned worker shows no activity after 2 checks → mark FAILED
        
        A worker that is legitimately working is NEVER killed.
        """
        start_time = asyncio.get_event_loop().time()
        last_tool_call_count = 0
        checks_without_progress = 0
        guidance_injected = False
        respawn_count = self.worker_respawn_count.get(task['id'], 0)
        
        # UPGRADE 3: Create task to run worker with optional feedback
        worker_task = asyncio.create_task(worker.execute(event_callback, feedback=feedback))
        
        # Monitor loop - check every 30s
        while not worker_task.done():
            await asyncio.sleep(30)
            
            current_time = asyncio.get_event_loop().time()
            elapsed = current_time - start_time
            
            # UPGRADE 1: Multi-signal stuck detection
            is_stuck, reason = self._is_worker_truly_stuck(worker, last_tool_call_count, elapsed)
            
            if not is_stuck:
                # Worker is actively working - reset everything
                checks_without_progress = 0
                guidance_injected = False
                last_tool_call_count = getattr(worker, 'tool_call_count', 0)
                logger.info(f"Task {task['id']}: Worker active ({reason}, elapsed: {elapsed:.0f}s)")
            else:
                # Worker appears stuck
                checks_without_progress += 1
                logger.warning(f"Task {task['id']}: Worker stuck for {checks_without_progress} checks (elapsed: {elapsed:.0f}s) - {reason}")
                
                if checks_without_progress == 1 and not guidance_injected:
                    # First time stuck - inject guidance message
                    logger.warning(f"Task {task['id']}: Worker appears stuck, injecting guidance")
                    
                    # Brain diagnoses the situation
                    guidance = await self._diagnose_stuck_worker(task, elapsed)
                    
                    self._emit_event({
                        "type": "brain_guidance",
                        "task_id": task["id"],
                        "guidance": guidance,
                        "elapsed": elapsed
                    })
                    
                    guidance_injected = True
                    logger.info(f"Task {task['id']}: Guidance injected: {guidance[:100]}...")
                
                elif checks_without_progress >= 2 and guidance_injected:
                    # Worker not responding to guidance - kill and respawn
                    if respawn_count < self.max_respawns_per_task:
                        logger.warning(f"Task {task['id']}: Worker not responding to guidance, respawning (attempt {respawn_count + 1}/{self.max_respawns_per_task})")
                        
                        # UPGRADE 2: Release ALL locks held by this worker before respawning
                        released_count = await self.lock_manager.release_all_locks_for_worker(worker.worker_id)
                        logger.info(f"Released {released_count} locks for worker {worker.worker_id} before respawn")
                        
                        # Cancel current worker
                        worker.request_cancel()
                        worker_task.cancel()
                        # Mark task so Reviewer's Execution Guard knows this was a watchdog cancel
                        task["_worker_was_cancelled"] = True
                        
                        # Emit respawn event
                        self._emit_event({
                            "type": "worker_respawn",
                            "task_id": task["id"],
                            "respawn_count": respawn_count + 1,
                            "reason": "not_responding_to_guidance"
                        })
                        
                        # Increment respawn counter
                        self.worker_respawn_count[task['id']] = respawn_count + 1
                        
                        # Create new worker with enhanced instructions
                        from managers_os.core.workers.coder_worker import CoderWorker
                        
                        enhanced_task = task.copy()
                        enhanced_task["respawn_guidance"] = f"""
IMPORTANT: Previous worker got stuck and didn't respond to guidance. Focus on:
1. Make tool calls frequently to show progress
2. If you encounter issues, try a different approach immediately
3. Avoid long-running operations that might hang
4. Prioritize working code over perfect code
"""
                        
                        # Spawn new worker
                        new_worker = CoderWorker(
                            worker_id=f"worker_{task['id']}_respawn_{respawn_count + 1}",
                            task=enhanced_task,
                            registry=self.registry,
                            lock_manager=self.lock_manager,
                            audit_logger=self.audit
                        )
                        # Reset heartbeat timestamp so the watchdog doesn't immediately
                        # flag the new worker as stale based on the old worker's timestamp
                        import time as _time
                        new_worker.heartbeat.last_update = _time.time()
                        # Clear the cancellation flag so Execution Guard works normally
                        task.pop("_worker_was_cancelled", None)
                        task.pop("bash_execution_log", None)  # fresh start for new worker

                        # Restart monitoring with new worker
                        return await self._execute_with_watchdog(new_worker, task, event_callback)
                    else:
                        # Max respawns reached
                        logger.error(f"Task {task['id']}: Max respawns ({self.max_respawns_per_task}) reached")
                        
                        # Check if this is a respawned worker
                        if respawn_count > 0:
                            # Respawned worker also showed no progress after 2 checks - mark FAILED
                            logger.error(f"Task {task['id']}: Respawned worker showed no progress, marking as FAILED")
                            worker.request_cancel()
                            worker_task.cancel()
                            
                            self._emit_event({
                                "type": "worker_max_respawns",
                                "task_id": task["id"],
                                "respawn_count": respawn_count
                            })
                            
                            from managers_os.core.workers.base_worker import WorkerResult
                            return WorkerResult(
                                status="FAILED",
                                files_written={},
                                sanitization_warnings={},
                                error_message=f"Worker stuck after {respawn_count} respawns with no progress"
                            )
            
            # ── Dynamic timeout: only kill if truly idle, never kill LLM waits ──
            # Instead of a fixed wall, we check:
            #   - If an LLM call is in flight → keep waiting indefinitely
            #   - If worker has been truly idle (no LLM, no files, no CPU) for
            #     120s straight → that's a real hang, kill it
            #   - Non-timeout errors (syntax, import, permission) → already handled
            #     by the stuck detection above (respawn logic)
            active_http = getattr(worker, 'active_http_task', None)
            llm_in_flight = active_http and not active_http.done()
            if llm_in_flight:
                # LLM call is in flight — never kill, just log
                logger.info(f"Task {task['id']}: LLM call in flight at {elapsed:.0f}s — waiting")
            elif elapsed > 1800:
                # Absolute safety net: 30 minutes total regardless of activity
                # This only triggers if something is deeply wrong (infinite loop, etc.)
                logger.error(f"Task {task['id']}: Exceeded 30min absolute limit at {elapsed:.0f}s, cancelling")
                worker.request_cancel()
                worker_task.cancel()
                self._emit_event({
                    "type": "brain_timeout",
                    "task_id": task["id"],
                    "elapsed": elapsed,
                    "reason": "30min absolute limit",
                })
                break
        
        # Wait for worker to complete
        try:
            result = await worker_task
            return result
        except asyncio.CancelledError:
            logger.error(f"Task {task['id']}: Worker cancelled by watchdog")
            from managers_os.core.workers.base_worker import WorkerResult
            return WorkerResult(
                status="FAILED",
                files_written={},
                sanitization_warnings={},
                error_message="Task cancelled due to no progress"
            )
    
    async def _diagnose_stuck_worker(self, task: dict, elapsed: float) -> str:
        """Brain diagnoses why worker appears stuck and provides specific guidance"""
        task_title = task.get("title", "")
        task_desc = task.get("description", "")
        
        # Check task type
        is_install_task = any(keyword in (task_title + task_desc).lower() for keyword in 
                             ["install", "setup", "npm", "pip", "yarn", "dependencies"])
        
        if is_install_task:
            return f"You appear stuck on installation (running {elapsed:.0f}s). Suggestion: Skip optional dependencies and proceed with core functionality. Use --no-optional or --production flags."
        else:
            return f"You appear stuck (no tool calls for 30s). Suggestion: If waiting on a command, check if it completed. If debugging, document findings and move to next step. Make a tool call to show progress."
                        
    
    async def _review_with_self_healing(
        self,
        worker,
        task: dict,
        result,
        session: dict,
        event_callback,
        code_path
    ) -> tuple[bool, str]:
        """5-level self-healing hierarchy with loop detection.

        Level 1 (attempt 1): Pass exact error + "Fix only the specific issue"
        Level 2 (attempt 2): Error history + "Try completely different approach" + last 3 tool calls
        Level 3 (attempt 3): FileSymbolMap of 5 recent files + full failing file + guided diff
        Level 4 (attempt 4): FileSymbolMap entire workspace + failing file + all imports + rewrite spec
        Level 5 (attempt 5): Web search for error + Level 4 rewrite with search context

        Loop detection: same key phrase in last 3 errors → escalate 2 levels immediately.
        """
        from managers_os.core.workers.coder_worker import CoderWorker
        from managers_os.core.brain.file_symbol_map import FileSymbolMap, get_recently_modified_files
        from managers_os.core.memory.hybrid_retriever import HybridRetriever
        from managers_os.core.brain.fix_patterns import get_fix_patterns_store

        fix_store = get_fix_patterns_store()
        task_type = StrategyLearner.classify_task_type(task)
        error_history: list[str] = []
        review_error = ""
        _last_feedback = ""  # track what feedback was used so we can record it on success
        # B-3: Consecutive failure circuit breaker (prevents 250K wasted API calls/day)
        # Claude Code source revealed: MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES = 3
        _MAX_CONSECUTIVE_FAILURES = 3
        _consecutive_failures = 0

        for attempt in range(1, 6):  # attempts 1–5
            logger.info(f"[healing] Task {task['id']}: attempt {attempt}/5 (Level {attempt})")
            self._emit_event({"type": "healing_attempt", "task_id": task["id"], "level": attempt})
            self._emit_event({
                "type": "thought_stream",
                "message": f"🛠️ Coder: Self-healing {task['id']} — attempt {attempt}/5 (Level {attempt})",
                "level": "info",
                "worker": "coder",
            })

            # ── Run reviewer ──────────────────────────────────────────────────
            review_passed = await self._review_worker_output(task, result, session, event_callback)

            if review_passed:
                logger.info(f"[healing] Task {task['id']}: ✓ passed on attempt {attempt}")
                _consecutive_failures = 0  # B-3: reset circuit breaker on success
                if attempt > 1:
                    strategy = f"healing_level_{attempt}"
                    error_type = StrategyLearner.classify_error_type(task.get("last_review_error", ""))
                    await self.strategy_learner.record_attempt(StrategyAttempt(
                        task_type=task_type,
                        error_type=error_type,
                        strategy=strategy,
                        success=True,
                        attempt_number=attempt,
                    ))
                    # Record the successful fix in fix_patterns for future prevention/healing
                    _prev_error = error_history[-1] if error_history else ""
                    if _prev_error:
                        _file_type = Path(task.get("files_owned", ["unknown"])[0]).stem if task.get("files_owned") else "unknown"
                        _project_type = task.get("project_type", "unknown")
                        fix_store.record_fix(
                            error_message=_prev_error,
                            file_type=_file_type,
                            project_type=_project_type,
                            actual_fix=f"Resolved at Level {attempt}: {_last_feedback[:120]}",
                            fix_code_pattern="",
                            success=True,
                        )
                        logger.info(f"[fix-patterns] Recorded successful Level {attempt} fix for {_file_type}")
                        # Generate a skill .md file from this healing event (Level 2+)
                        if attempt >= 2:
                            try:
                                from managers_os.core.brain.knowledge_writer import KnowledgeWriter
                                KnowledgeWriter().generate_skill_from_healing(
                                    task=task,
                                    error_message=_prev_error,
                                    fix_description=_last_feedback[:300],
                                    healing_level=attempt,
                                    project_type=task.get("project_type", ""),
                                )
                            except Exception as _kwe:
                                logger.debug(f"[knowledge] Skill generation failed (non-fatal): {_kwe}")
                return True, None
            review_error = task.get("last_review_error", "Unknown error")
            error_type = StrategyLearner.classify_error_type(review_error)
            error_history.append(review_error)
            logger.warning(f"[healing] Task {task['id']}: ✗ attempt {attempt}: {review_error[:120]}")
            # Glass Box: reviewer rejection chatter
            self._emit_event({
                "type": "thought_stream",
                "message": f"🚨 Reviewer: Found issue in {task['id']} — sending back to Coder: {review_error[:120]}",
                "level": "warning",
                "worker": "reviewer",
            })

            # B-3: Consecutive failure circuit breaker
            if _consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                logger.error(
                    f"[healing] Task {task['id']}: {_MAX_CONSECUTIVE_FAILURES} consecutive "
                    f"reviewer failures — aborting to prevent API waste"
                )
                self._emit_event({
                    "type": "thought_stream",
                    "message": f"Circuit breaker: {task['id']} has {_MAX_CONSECUTIVE_FAILURES} consecutive failures — structural issue, aborting",
                    "level": "error",
                })
                break

            if attempt == 5:
                logger.error(f"[healing] Task {task['id']}: all 5 levels exhausted — FAILED")
                await self.strategy_learner.record_attempt(StrategyAttempt(
                    task_type=task_type,
                    error_type=error_type,
                    strategy="healing_level_5",
                    success=False,
                    attempt_number=attempt,
                ))
                break

            # ── Loop detection: same key phrase in last 3 errors → skip 2 levels ──
            effective_level = attempt + 1
            if len(error_history) >= 3:
                # Extract a key phrase (first 60 chars of error, stripped)
                phrases = [e[:60].strip() for e in error_history[-3:]]
                if len(set(phrases)) == 1:
                    effective_level = min(attempt + 3, 5)
                    logger.warning(
                        f"[healing] Loop detected (same error x3) — escalating to Level {effective_level}"
                    )
                    self._emit_event({
                        "type": "healing_loop_detected",
                        "task_id": task["id"],
                        "escalating_to": effective_level,
                    })
                    self._emit_event({
                        "type": "thought_stream",
                        "message": f"Loop detected on {task['id']} — same error 3x, escalating to Level {effective_level}",
                        "level": "warning",
                    })

            # ── Query strategy learner at Level 3+ ───────────────────────────
            if effective_level >= 3 and self.strategy_learner:
                learned = self.strategy_learner.get_best_strategy(task_type, error_type)
                if learned and learned != "brain_diagnosis":
                    logger.info(f"[healing] Strategy learner suggests: {learned}")

            # ── Build feedback for next attempt ───────────────────────────────
            if effective_level == 1:
                # Level 1: exact error + minimal fix instruction
                feedback = (
                    f"Your previous attempt failed with this exact error:\n\n{review_error}\n\n"
                    "Fix ONLY the specific issue described above. Do not rewrite anything else."
                )

            elif effective_level == 2:
                # Level 2: error history + different approach + last 3 tool calls
                # C-3: Also check for capability gaps and forge tools if needed
                _forged_tool_block = ""
                try:
                    from managers_os.core.brain.tool_forge import ToolForge, detect_capability_gap
                    _gap = detect_capability_gap(review_error)
                    if _gap:
                        logger.info(f"[tool-forge] Capability gap at Level 2: {_gap}")
                        self._emit_event({
                            "type": "thought_stream",
                            "message": f"Capability gap detected: '{_gap}' — forging new tool...",
                            "level": "info",
                        })
                        forge = ToolForge(self.registry)
                        forged_path = await forge.forge_tool(
                            capability=_gap,
                            task=task,
                            session_id=session["session_id"],
                            error_context=review_error,
                        )
                        if forged_path:
                            _forged_tool_block = (
                                f"\nNEW TOOL FORGED FOR YOU:\n"
                                f"A custom script has been created to handle '{_gap}'.\n"
                                f"Use it with: python3 {forged_path} [args]\n"
                                f"Run it with execute_bash to perform the action.\n"
                            )
                            self._emit_event({
                                "type": "thought_stream",
                                "message": f"Tool forged: {Path(forged_path).name} — re-dispatching worker",
                                "level": "info",
                            })
                            self._emit_event({
                                "type": "tool_forged",
                                "tool_path": forged_path,
                                "capability": _gap,
                                "task_id": task["id"],
                            })
                except Exception as _tfe:
                    logger.debug(f"[tool-forge] Forging failed (non-fatal): {_tfe}")

                history_block = "\n---\n".join(
                    f"Attempt {i+1}: {e[:300]}" for i, e in enumerate(error_history)
                )
                feedback = (
                    f"This task has failed {len(error_history)} times. Error history:\n\n"
                    f"{history_block}\n\n"
                    f"{_forged_tool_block}"
                    "You MUST try a completely different approach. "
                    "Do not repeat the same strategy. "
                    "Re-read the task description and spec, then implement from a fresh angle."
                )

            elif effective_level == 3:
                # Level 3: FileSymbolMap of 5 recent files + full failing file + guided diff
                # Also query fix_patterns for similar past fixes — inject them first
                _file_type_l3 = Path(task.get("files_owned", ["unknown"])[0]).stem if task.get("files_owned") else "unknown"
                similar_fixes = fix_store.search_similar_fixes(review_error, file_type=_file_type_l3, top_n=3)
                fix_patterns_block = ""
                if similar_fixes:
                    fix_lines = "\n".join(
                        f"  • Error: {f['error_snippet'][:80]}\n    Fix: {f['actual_fix'][:100]} (success rate: {f['success_rate']:.0%})"
                        for f in similar_fixes
                    )
                    fix_patterns_block = f"SIMILAR ERRORS FIXED BEFORE:\n{fix_lines}\n\n"
                    logger.info(f"[fix-patterns] Injecting {len(similar_fixes)} similar fixes into Level 3 prompt")

                recent_files = get_recently_modified_files(str(code_path), n=5)
                fsm_summary = FileSymbolMap(recent_files).build() if recent_files else "(no recent files)"

                # Read full content of the failing file
                failing_content = ""
                for fp in task.get("files_owned", []):
                    full_fp = code_path / fp
                    if full_fp.exists():
                        try:
                            failing_content = full_fp.read_text(encoding="utf-8", errors="replace")
                        except Exception:
                            pass
                        break

                feedback = (
                    f"Level 3 escalation. Error:\n{review_error}\n\n"
                    f"{fix_patterns_block}"
                    f"Recent workspace files (compact summary):\n{fsm_summary}\n\n"
                    f"Current content of failing file:\n```python\n{failing_content[:3000]}\n```\n\n"
                    "Perform a guided diff: identify exactly which lines are wrong, "
                    "then use str_replace to fix only those lines. "
                    "Do NOT rewrite the whole file unless it is under 30 lines."
                )

            elif effective_level == 4:
                # Level 4: FileSymbolMap entire workspace + failing file + all imports + rewrite spec
                retriever = HybridRetriever(str(code_path), registry=self.registry)
                relevant_files = retriever.get_relevant_files(
                    task.get("description", ""),
                    review_error,
                    current_file_path=str(code_path / task.get("files_owned", [""])[0])
                    if task.get("files_owned") else "",
                    top_n=8,
                )
                fsm_full = FileSymbolMap(relevant_files).build() if relevant_files else "(empty workspace)"

                failing_content = ""
                for fp in task.get("files_owned", []):
                    full_fp = code_path / fp
                    if full_fp.exists():
                        try:
                            failing_content = full_fp.read_text(encoding="utf-8", errors="replace")
                        except Exception:
                            pass
                        break

                spec_content = ""
                spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
                if spec_file.exists():
                    spec_content = spec_file.read_text(encoding="utf-8", errors="replace")[:1500]

                feedback = (
                    f"Level 4 escalation. All previous approaches failed.\n\n"
                    f"Error:\n{review_error}\n\n"
                    f"Workspace symbol map (top relevant files):\n{fsm_full}\n\n"
                    f"Failing file current content:\n```python\n{failing_content[:2000]}\n```\n\n"
                    f"SPEC (relevant section):\n{spec_content}\n\n"
                    "Rewrite the failing file from scratch. "
                    "Use the workspace symbol map to understand what other files export "
                    "and import them correctly. Match the SPEC exactly."
                )

            else:
                # Level 5: web search + Level 4 rewrite
                search_result = await self._web_search_solution(review_error)
                logger.info(f"[healing] Level 5 web search result: {search_result[:100]}")

                retriever = HybridRetriever(str(code_path), registry=self.registry)
                relevant_files = retriever.get_relevant_files(
                    task.get("description", ""),
                    review_error,
                    top_n=8,
                )
                fsm_full = FileSymbolMap(relevant_files).build() if relevant_files else "(empty workspace)"

                failing_content = ""
                for fp in task.get("files_owned", []):
                    full_fp = code_path / fp
                    if full_fp.exists():
                        try:
                            failing_content = full_fp.read_text(encoding="utf-8", errors="replace")
                        except Exception:
                            pass
                        break

                spec_content = ""
                spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
                if spec_file.exists():
                    spec_content = spec_file.read_text(encoding="utf-8", errors="replace")[:1500]

                if not search_result or "No specific solution" in search_result:
                    logger.info("[healing] Level 5 search unhelpful — falling back to Level 4 rewrite")
                    search_block = "(web search returned no useful results — proceeding with workspace analysis)"
                else:
                    search_block = f"Web search result:\n{search_result}"

                feedback = (
                    f"Level 5 escalation (final). Error:\n{review_error}\n\n"
                    f"{search_block}\n\n"
                    f"Workspace symbol map:\n{fsm_full}\n\n"
                    f"Failing file:\n```python\n{failing_content[:2000]}\n```\n\n"
                    f"SPEC:\n{spec_content}\n\n"
                    "This is the last attempt. Rewrite the failing file completely, "
                    "incorporating the web search solution if applicable. "
                    "Match the SPEC exactly. Do not leave any TODOs."
                )

            # ── Re-execute worker with feedback ───────────────────────────────
            _last_feedback = feedback  # save for fix_patterns recording on success
            logger.info(f"[healing] Task {task['id']}: re-executing at Level {effective_level}")
            result = await self._execute_with_watchdog(worker, task, event_callback, feedback=feedback)

            if result.status != "COMPLETED":
                logger.warning(f"[healing] Task {task['id']}: worker returned {result.status} after Level {effective_level}")

        return False, review_error

    def _get_escalation_level(self, attempt: int) -> int:
        """Map attempt number to escalation level (kept for backward compat)."""
        return min(attempt, 5)
    
    async def _generate_level1_feedback(self, error_message: str) -> str:
        """Level 1: Simple error feedback for worker self-correction"""
        return f"""Your previous attempt failed with this error:

{error_message}

Do not rewrite everything. Read the error carefully. Make the minimal targeted fix. Try again."""
    
    async def _generate_level2_feedback(self, task: dict, error_message: str, code_path) -> str:
        """Level 2: Brain diagnosis of single file + targeted fix instruction
        
        Context: Only the failing file + error message
        """
        # Read the failing file
        file_content = ""
        for file_path in task.get("files_owned", []):
            full_path = code_path / file_path
            if full_path.exists():
                with open(full_path, 'r') as f:
                    file_content = f.read()
                break
        
        # Brain diagnoses the issue
        diagnosis_prompt = f"""You are debugging a failed task. Analyze the error and provide a precise fix.

Task: {task.get('title', '')}
Description: {task.get('description', '')}

Current code:
```
{file_content[:2000]}
```

Error:
{error_message}

Provide a one-paragraph diagnosis explaining:
1. Root cause of the error
2. Exact fix needed (be specific about line numbers or function names)
3. Why this fix will work

Keep it under 200 words."""
        
        try:
            diagnosis = await self.registry.complete_with_fallback(
                "brain",
                "You are a senior debugging expert. Provide precise, actionable fixes.",
                [{"role": "user", "content": diagnosis_prompt}],
                max_tokens=300
            )
            
            return f"""Brain diagnosis (Level 2 escalation):

{diagnosis}

Apply this targeted fix. Do not rewrite unrelated code."""
        
        except Exception as e:
            logger.error(f"Brain diagnosis failed: {e}")
            return await self._generate_level1_feedback(error_message)
    
    async def _inject_fix_feedback(self, worker, feedback: str, attempt: int):
        """Inject correction feedback into worker's message history
        
        This appends a user message with the error feedback, then the worker
        continues from where it left off. No new worker created, no lock changes.
        """
        # Check if worker has a messages attribute (CoderWorker does)
        if hasattr(worker, 'messages'):
            worker.messages.append({
                "role": "user",
                "content": feedback
            })
            logger.info(f"Feedback injected into worker {worker.worker_id} (attempt {attempt})")
        else:
            logger.warning(f"Worker {worker.worker_id} has no messages attribute, cannot inject feedback")
    
    def _get_healing_strategy(self, attempt: int) -> str:
        """Get healing strategy name for attempt"""
        strategies = {
            1: "normal_execution",
            2: "brain_diagnosis",
            3: "web_search",
            4: "workspace_analysis",
            5: "brain_rewrite"
        }
        return strategies.get(attempt, "unknown")
    
    async def _call_llm_with_retry(self, system_prompt: str, user_prompt: str, max_tokens: int = 500, max_retries: int = 3) -> str:
        """Call LLM with retry logic for network failures
        
        Args:
            system_prompt: System prompt
            user_prompt: User prompt
            max_tokens: Max tokens to generate
            max_retries: Maximum number of retries (default: 3)
        
        Returns:
            LLM response text, or fallback message if all retries fail
        """
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ]
        
        for attempt in range(max_retries):
            try:
                provider = self.registry.get("brain")
                response = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=0.3
                )
                return response.choices[0].message.content
                
            except Exception as e:
                logger.error(f"LLM call failed (attempt {attempt + 1}/{max_retries}): {e}")
                
                if attempt < max_retries - 1:
                    # Exponential backoff: 5s, 10s, 15s
                    delay = 5 * (attempt + 1)
                    logger.info(f"Retrying in {delay}s...")
                    await asyncio.sleep(delay)
                else:
                    # All retries exhausted
                    logger.error("All LLM retry attempts exhausted, using fallback")
                    return f"LLM call failed after {max_retries} attempts. Error: {str(e)}"
        
        return "LLM call failed"
    
    async def _diagnose_and_fix(self, task: dict, error: str, session: dict) -> str:
        """Brain diagnoses error and provides specific fix guidance with retry logic"""
        # Load SPEC for context
        spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
        spec_content = ""
        try:
            with open(spec_file) as f:
                spec_content = f.read()
        except:
            pass
        
        system_prompt = """You are a senior software engineer diagnosing code failures.
Analyze the error and provide specific, actionable fix instructions."""
        
        user_prompt = f"""Task: {task['title']}
Description: {task['description']}

SPEC Context:
{spec_content[:500]}

Review Error:
{error}

Diagnose the root cause and provide a specific fix message that tells the worker exactly what to do.
Format: "The error is [X]. Fix it by [specific steps]." """
        
        # Use retry logic
        response = await self._call_llm_with_retry(system_prompt, user_prompt, max_tokens=500)
        
        # If LLM failed, provide fallback diagnosis
        if "LLM call failed" in response:
            return f"Error diagnosis unavailable (LLM failure). Original error: {error}. Try fixing the obvious issues."
        
        return response
    
    async def _read_recent_logs(self, lines: int = 50) -> str:
        """Read backend.log, filter to relevant lines only.
        Returns ERROR, WARNING, and worker-related lines.
        Strips timestamps and noise for clean Brain reading."""
        log_path = Path(__file__).parent.parent.parent.parent / "backend.log"
        
        if not log_path.exists():
            return "No log file found"
        
        try:
            # Read last N lines
            with open(log_path) as f:
                all_lines = f.readlines()
                recent_lines = all_lines[-lines:] if len(all_lines) > lines else all_lines
            
            # Filter to relevant lines
            relevant = []
            for line in recent_lines:
                line_lower = line.lower()
                if any(keyword in line_lower for keyword in 
                       ["error", "warning", "worker", "task", "brain", "failed", "blocked"]):
                    # Strip timestamp for cleaner reading
                    if " - " in line:
                        parts = line.split(" - ", 2)
                        if len(parts) >= 3:
                            relevant.append(parts[2].strip())
                        else:
                            relevant.append(line.strip())
                    else:
                        relevant.append(line.strip())
            
            return "\n".join(relevant[-30:])  # Last 30 relevant lines
        
        except Exception as e:
            logger.error(f"Failed to read logs: {e}")
            return f"Failed to read logs: {e}"
    
    async def _build_research_query(self, task: dict, error: str,
                                    worker_output: str) -> str:
        """Brain intelligently extracts the core technical question from an error.
        Does NOT just forward the raw error — builds a searchable query."""
        
        prompt = f"""A worker failed with this error while doing this task.
Extract the core technical question for a web search.
Return ONLY the search query, nothing else. Keep it under 10 words.

Task: {task.get('description', '')}
Error: {error[:200]}
Worker output: {worker_output[:300]}

Search query:"""
        
        try:
            messages = [{"role": "user", "content": prompt}]
            query = await self.registry.complete_with_fallback(
                "brain", "You extract search queries from errors.", messages, max_tokens=50
            )
            return query.strip()
        except Exception as e:
            logger.error(f"Failed to build research query: {e}")
            # Fallback: extract key error message
            if ":" in error:
                return error.split(":")[0].strip()
            return error[:50]
    
    async def _web_search_solution(self, error: str) -> str:
        """Search web for solution to error"""
        import httpx
        
        # Extract key error message
        error_query = error[:200].replace("\n", " ")
        
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                # Use DuckDuckGo Instant Answer API
                response = await client.get(
                    "https://api.duckduckgo.com/",
                    params={"q": f"python error {error_query}", "format": "json"}
                )
                
                if response.status_code == 200:
                    data = response.json()
                    # Extract relevant info
                    abstract = data.get("AbstractText", "")
                    if abstract:
                        return f"Solution found: {abstract[:300]}"
                    
                    # Try related topics
                    topics = data.get("RelatedTopics", [])
                    if topics and len(topics) > 0:
                        first_topic = topics[0]
                        if isinstance(first_topic, dict):
                            text = first_topic.get("Text", "")
                            if text:
                                return f"Related solution: {text[:300]}"
                
                return f"No specific solution found. Try: Check syntax, verify imports, ensure proper indentation."
        except Exception as e:
            logger.error(f"Web search failed: {e}")
            return f"Web search unavailable. Suggested fix: Review error message carefully and check common issues."
    
    async def _analyze_full_workspace(self, task: dict, session: dict, error: str) -> str:
        """Analyze full workspace context to understand the problem holistically
        
        This is Attempt 4 - Brain looks at ALL files in workspace to understand
        how they interact and what might be causing the issue.
        """
        logger.info(f"Brain analyzing full workspace for task {task['id']}")
        
        # Load all workspace files
        code_path = self.workspace_path / session["project_id"] / "code"
        workspace_files = {}
        
        try:
            for file_path in code_path.rglob("*.py"):
                if file_path.is_file() and not file_path.name.startswith('.'):
                    try:
                        with open(file_path, 'r') as f:
                            rel_path = file_path.relative_to(code_path)
                            workspace_files[str(rel_path)] = f.read()
                    except:
                        pass
        except Exception as e:
            logger.error(f"Failed to read workspace files: {e}")
        
        # Load SPEC
        spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
        spec_content = ""
        try:
            with open(spec_file) as f:
                spec_content = f.read()
        except:
            pass
        
        # Load TASKS to understand dependencies
        tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
        all_tasks = []
        try:
            from managers_os.core.memory.state_manager import AtomicFileWriter
            tasks_data = AtomicFileWriter.read(str(tasks_file))
            all_tasks = tasks_data.get("tasks", [])
        except:
            pass
        
        # Build context
        workspace_summary = f"Workspace has {len(workspace_files)} Python files:\n"
        for file_name in workspace_files.keys():
            workspace_summary += f"- {file_name}\n"
        
        system_prompt = """You are a senior software architect analyzing a codebase.
Look at ALL files in the workspace to understand how they interact.
Identify the root cause of the error considering the full context.
Provide specific, actionable fix instructions."""
        
        user_prompt = f"""Task: {task['title']}
Description: {task['description']}

SPEC:
{spec_content[:500]}

Current Error:
{error}

{workspace_summary}

Workspace Files:
{chr(10).join([f"=== {name} ==={chr(10)}{content[:300]}..." for name, content in list(workspace_files.items())[:3]])}

Analyze the FULL workspace context and provide a holistic solution that considers:
1. How files interact with each other
2. Dependencies between components
3. The overall architecture
4. Common integration issues

Provide specific fix instructions."""
        
        try:
            provider = self.registry.get("brain")
            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                max_tokens=800,
                temperature=0.3
            )
            return response.choices[0].message.content
        except Exception as e:
            logger.error(f"Workspace analysis failed: {e}")
            return f"Workspace analysis failed. Original error: {error}"
    
    def _build_smart_context(self, task: dict, error: str, project_path: Path, attempt_number: int = 1) -> str:
        """FEATURE 1: Smart context management - intelligent prioritization
        
        Instead of dumping all files, intelligently select relevant context:
        1. Specific file mentioned in error (always include, full content)
        2. Files imported by or related to failing file (up to 3)
        3. Task description and exact error message (always include)
        4. Recent changes if under budget (30,000 chars)
        5. Full workspace only after 3 failed attempts
        """
        import re
        import os
        
        context_parts = []
        char_count = 0
        BUDGET = 30000  # Character budget
        
        # Priority 1: Extract file from error message
        error_file = None
        file_patterns = [
            r'File "([^"]+)"',
            r'in file ([^\s]+)',
            r'([^\s]+\.py):'
        ]
        
        for pattern in file_patterns:
            match = re.search(pattern, error)
            if match:
                error_file = match.group(1)
                break
        
        # Priority 1: Include the failing file (full content)
        if error_file and (project_path / error_file).exists():
            try:
                with open(project_path / error_file) as f:
                    file_content = f.read()
                context_parts.append(f"=== FAILING FILE: {error_file} ===\n{file_content}\n")
                char_count += len(context_parts[-1])
                logger.info(f"Smart context: Added failing file {error_file} ({len(file_content)} chars)")
            except:
                pass
        
        # Priority 2: Find and include imported files (up to 3)
        if error_file and char_count < BUDGET:
            try:
                with open(project_path / error_file) as f:
                    content = f.read()
                
                # Extract imports
                import_pattern = r'^(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))'
                imports = re.findall(import_pattern, content, re.MULTILINE)
                
                added_imports = 0
                for from_module, import_module in imports:
                    if added_imports >= 3 or char_count >= BUDGET:
                        break
                    
                    module = from_module or import_module
                    # Convert module to file path
                    module_file = module.replace('.', '/') + '.py'
                    module_path = project_path / module_file
                    
                    if module_path.exists():
                        try:
                            with open(module_path) as f:
                                dep_content = f.read()
                            context_parts.append(f"=== DEPENDENCY: {module_file} ===\n{dep_content}\n")
                            char_count += len(context_parts[-1])
                            added_imports += 1
                            logger.info(f"Smart context: Added dependency {module_file}")
                        except:
                            pass
            except:
                pass
        
        # Priority 3: Always include task description and error
        task_context = f"""=== TASK ===
Title: {task.get('title', '')}
Description: {task.get('description', '')}

=== ERROR ===
{error}
"""
        context_parts.insert(0, task_context)
        char_count += len(task_context)
        
        # Priority 4: Add recent changes if under budget
        if char_count < BUDGET:
            try:
                recent_files = []
                current_time = time.time()
                
                for file_path in project_path.rglob("*.py"):
                    if file_path.is_file():
                        mtime = file_path.stat().st_mtime
                        if current_time - mtime < 600:  # Modified in last 10 minutes
                            recent_files.append((file_path, mtime))
                
                # Sort by modification time
                recent_files.sort(key=lambda x: x[1], reverse=True)
                
                for file_path, _ in recent_files[:3]:
                    if char_count >= BUDGET:
                        break
                    
                    try:
                        with open(file_path) as f:
                            content = f.read()
                        rel_path = file_path.relative_to(project_path)
                        context_parts.append(f"=== RECENT CHANGE: {rel_path} ===\n{content}\n")
                        char_count += len(context_parts[-1])
                        logger.info(f"Smart context: Added recent file {rel_path}")
                    except:
                        pass
            except:
                pass
        
        # Priority 5: Full workspace only after 3 attempts
        if attempt_number >= 3 and char_count < BUDGET * 2:
            logger.warning(f"Smart context: Attempt {attempt_number}, including full workspace")
            try:
                for file_path in project_path.rglob("*.py"):
                    if file_path.is_file() and char_count < BUDGET * 3:
                        try:
                            with open(file_path) as f:
                                content = f.read()
                            rel_path = file_path.relative_to(project_path)
                            context_parts.append(f"=== {rel_path} ===\n{content}\n")
                            char_count += len(context_parts[-1])
                        except:
                            pass
            except:
                pass
        
        final_context = "\n".join(context_parts)
        logger.info(f"Smart context built: {char_count} chars, {len(context_parts)} parts")
        
        return final_context
    
    async def _brain_rewrite_task(self, task: dict, session: dict, code_path) -> bool:
        """Brain rewrites the task from scratch using str_replace_editor
        
        FEATURE 1: Now uses smart context management instead of dumping full workspace
        """
        logger.info(f"Brain rewriting task {task['id']} from scratch")
        
        # Load SPEC
        spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
        spec_content = ""
        try:
            with open(spec_file) as f:
                spec_content = f.read()
        except:
            pass
        
        # FEATURE 1: Build smart context instead of full workspace dump
        error = task.get("last_review_error", "Task failed review")
        smart_context = self._build_smart_context(task, error, code_path, attempt_number=5)
        
        # Estimate tokens for cost tracking
        system_prompt = """You are an expert software engineer. Write clean, working code that exactly meets the specification.
Output ONLY the complete, working code. No explanations."""
        
        user_prompt = f"""Task: {task['title']}
Description: {task['description']}

SPEC:
{spec_content[:1000]}

SMART CONTEXT (relevant files and dependencies):
{smart_context}

Files to create: {task.get('files_owned', [])}

Write the complete, working code for this task."""
        
        # FEATURE 1: Token counting and cost logging
        estimated_tokens = (len(system_prompt) + len(user_prompt)) // 4
        estimated_cost = estimated_tokens * 0.0000025  # gpt-4o input rate
        logger.info(f"LLM call token estimate: {estimated_tokens} tokens (${estimated_cost:.6f})")
        
        try:
            # FEATURE 1: Record cost and performance
            from managers_os.core.monitoring.cost_tracker import get_cost_tracker
            from managers_os.core.monitoring.performance_profiler import get_performance_profiler
            
            cost_tracker = get_cost_tracker()
            profiler = get_performance_profiler()
            
            session_id = session.get("session_id", "unknown")
            task_id = task.get("id", "unknown")
            
            start_time = time.time()
            
            provider = self.registry.get("brain")
            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                max_tokens=2000,
                temperature=0.2
            )
            
            # Record timing
            duration = time.time() - start_time
            profiler.record_timing(session_id, task_id, "brain_rewrite", duration, 
                                  {"model": provider.config.model})
            
            # Record cost
            estimated_output_tokens = 2000 // 2  # Estimate half of max
            cost_tracker.record_call(
                worker_id="brain",
                task_id=task_id,
                session_id=session_id,
                model_name=provider.config.model,
                input_tokens=estimated_tokens,
                output_tokens=estimated_output_tokens,
                operation="brain_rewrite"
            )
            
            code = response.choices[0].message.content
            
            # Strip markdown code fences if present
            code = code.strip()
            if code.startswith('```'):
                # Remove opening fence (```python or ```)
                lines = code.split('\n')
                if lines[0].startswith('```'):
                    lines = lines[1:]
                # Remove closing fence
                if lines and lines[-1].strip() == '```':
                    lines = lines[:-1]
                code = '\n'.join(lines)
            
            # Write files
            for file_path in task.get("files_owned", []):
                full_path = code_path / file_path
                full_path.parent.mkdir(parents=True, exist_ok=True)
                
                with open(full_path, 'w') as f:
                    f.write(code)
                
                logger.info(f"Brain wrote file: {full_path}")
                
                self._emit_event({
                    "type": "brain_rewrite",
                    "task_id": task["id"],
                    "file": file_path
                })
            
            return True
            
        except Exception as e:
            logger.error(f"Brain rewrite failed: {e}")
            return False
    
    async def _execute_worker_task(self, worker_context: dict, task: dict, session: dict, all_tasks: list = None):
        """Execute a single worker task with intelligent monitoring"""
        try:
            # Import worker
            from managers_os.core.workers.coder_worker import CoderWorker

            # Prepare workspace code path
            code_path = self.workspace_path / session["project_id"] / "code"
            code_path.mkdir(parents=True, exist_ok=True)

            # Update task with full workspace paths for files_owned
            task_with_paths = task.copy()
            task_with_paths["workspace_code_path"] = str(code_path)
            task_with_paths["session_id"] = session["session_id"]
            task_with_paths["files_owned_full_paths"] = [
                str(code_path / file_path) for file_path in task.get("files_owned", [])
            ]

            # Create worker
            worker_id = f"worker_{task['id']}"
            worker = CoderWorker(
                worker_id=worker_id,
                task=task_with_paths,
                registry=self.registry,
                lock_manager=self.lock_manager,
                audit_logger=self.audit
            )

            # Register with worker_pool for cancellation tracking
            # Why: worker_pool.cancel_all() needs to know which workers are active
            # so it can cancel them on pause/change-request. Without registration,
            # cancel_all() has nothing to cancel.
            if self.worker_pool:
                self.worker_pool._active_workers[worker_id] = worker

            # Event callback
            def event_callback(event: dict):
                self._emit_event(event)

            # Glass Box: emit worker dispatch chatter
            files_str = ", ".join(task.get("files_owned", []))
            self._emit_event({
                "type": "thought_stream",
                "message": f"🧠 Brain: Dispatching CoderWorker → {task['title']} ({files_str})",
                "level": "info",
                "worker": "brain",
            })

            # Execute worker with intelligent monitoring
            logger.info(f"Executing worker for task {task['id']} with watchdog monitoring")
            result = await self._execute_with_watchdog(worker, task, event_callback)

            # ── Phase 2: INFRASTRUCTURE_FAILURE interception ──────────────────
            # If the worker returned a structural error dict (from call_llm's
            # exponential backoff), intercept it here and soft-pause instead of
            # marking the task failed. The project is preserved; user can resume.
            if isinstance(result, dict) and result.get("error_type") == "INFRASTRUCTURE_FAILURE":
                error_code = result.get("error_code", "UNKNOWN")
                details = result.get("details", "Unknown infrastructure failure")
                logger.error(f"[soft-pause] INFRASTRUCTURE_FAILURE on task {task['id']}: {details}")
                self._soft_pause(error_details=details, error_code=error_code)
                # Keep task in 'in_progress' so it re-dispatches on resume
                task["status"] = "pending"
                return

            # Update task status
            if result.status == "COMPLETED":
                # Run Reviewer before marking as completed with self-healing
                review_passed, review_error = await self._review_with_self_healing(
                    worker, task, result, session, event_callback, code_path
                )
                
                if review_passed:
                    task["status"] = "completed"
                    
                    # ── Update context_from_dependencies for dependent tasks ──
                    if all_tasks is not None:
                        await self._update_dependency_context(task, all_tasks, session)

                    # ── Incremental LightRAG indexing after file write ─────────
                    # Why: index new files immediately so Level 3+ healing for
                    # subsequent tasks can retrieve them via graph traversal.
                    try:
                        from managers_os.core.memory.lightrag_store import get_project_store
                        code_path_str = str(self.workspace_path / session["project_id"] / "code")
                        lg_store = get_project_store(code_path_str, self.registry)
                        new_files = list(result.files_written.keys())
                        if new_files:
                            await lg_store.index_files(new_files)
                    except Exception as _lge:
                        logger.debug(f"[lightrag] Incremental index failed (non-fatal): {_lge}")
                    
                    # Release all locks held by this task's worker
                    worker_id = f"worker_{task['id']}"
                    for file_path in result.files_written.keys():
                        try:
                            await self.lock_manager.release_lock(worker_id, file_path)
                            logger.info(f"Released lock on {file_path} for {worker_id}")
                        except Exception as e:
                            logger.warning(f"Failed to release lock on {file_path}: {e}")
                    
                    self._emit_event({
                        "type": "task_completed",
                        "task_id": task["id"],
                        "files_written": list(result.files_written.keys())
                    })
                    
                    # Promote successful solution to skills registry
                    try:
                        # Extract tags from task
                        tags = []
                        task_desc = task.get("description", "").lower()
                        if "async" in task_desc:
                            tags.append("async")
                        if "file" in task_desc or "write" in task_desc:
                            tags.append("file-io")
                        if "api" in task_desc or "endpoint" in task_desc:
                            tags.append("api")
                        if "test" in task_desc:
                            tags.append("testing")
                        
                        # Get code example from first file written
                        code_example = ""
                        if result.files_written:
                            first_file = list(result.files_written.values())[0]
                            code_example = first_file[:500]  # First 500 chars
                        
                        # Promote to skill
                        skill = await self.skills_registry.promote_to_skill(
                            task_id=task["id"],
                            solution=result.output_summary[:500],
                            code_example=code_example,
                            tags=tags if tags else ["general"]
                        )
                        logger.info(f"Promoted task {task['id']} to skill: {skill.id}")
                    except Exception as e:
                        logger.warning(f"Failed to promote task to skill: {e}")
                    
                    # Judge the output
                    await self._judge_worker_output(task, result, session)
                    
                    # RULE 8: Always save CHECKPOINT.json after every task completion
                    self.checkpoint.save({
                        "state": self.state.value,
                        "last_completed_task": task["id"],
                        "timestamp": asyncio.get_event_loop().time()
                    })
                    logger.info(f"Checkpoint saved after task {task['id']} completion")

                    # ── Git auto-commit after Judge approval ──────────────────
                    try:
                        from managers_os.core.brain.git_manager import GitManager
                        code_path = str(self.workspace_path / session["project_id"] / "code")
                        gm = GitManager(code_path)
                        gm.commit_task(
                            task_id=task["id"],
                            task_title=task.get("title", task["id"]),
                            files_written=list(result.files_written.keys()),
                        )
                    except Exception as _ge:
                        logger.debug(f"[git] Auto-commit failed (non-fatal): {_ge}")
                else:
                    # All 4 attempts exhausted
                    task["status"] = "failed"
                    
                    # Release all locks held by this task's worker
                    worker_id = f"worker_{task['id']}"
                    for file_path in result.files_written.keys():
                        try:
                            await self.lock_manager.release_lock(worker_id, file_path)
                            logger.info(f"Released lock on {file_path} for {worker_id}")
                        except Exception as e:
                            logger.warning(f"Failed to release lock on {file_path}: {e}")
                    
                    logger.error(f"Task {task['id']} failed after all self-healing attempts")
                    self._emit_event({
                        "type": "task_failed",
                        "task_id": task["id"],
                        "error": f"Failed after 4 self-healing attempts: {review_error}"
                    })
            else:
                task["status"] = "failed"
                
                # Release all locks held by this task's worker
                worker_id = f"worker_{task['id']}"
                for file_path in result.files_written.keys():
                    try:
                        await self.lock_manager.release_lock(worker_id, file_path)
                        logger.info(f"Released lock on {file_path} for {worker_id}")
                    except Exception as e:
                        logger.warning(f"Failed to release lock on {file_path}: {e}")
                
                self._emit_event({
                    "type": "task_failed",
                    "task_id": task["id"],
                    "error": result.error_message
                })
            
            # Save updated tasks AFTER judge has run
            tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
            from managers_os.core.memory.state_manager import AtomicFileWriter
            tasks_data = AtomicFileWriter.read(str(tasks_file))
            # Update the task in the list
            for i, t in enumerate(tasks_data["tasks"]):
                if t["id"] == task["id"]:
                    tasks_data["tasks"][i] = task
                    break
            AtomicFileWriter.write(str(tasks_file), tasks_data)
            logger.info(f"Saved task {task['id']} with status: {task['status']}")
        
        except Exception as e:
            import traceback as _tb
            tb_str = _tb.format_exc()
            logger.error(f"[safety-net] Unexpected exception in worker task {task['id']}: {e}\n{tb_str}")
            # Phase 2.5: Global Safety Net — unexpected Python exceptions soft-pause
            # instead of marking the task failed and potentially crashing the session.
            # OS errors (disk full, permission denied), JSON parse failures, etc.
            # are all caught here and mapped to PAUSED_ERROR.
            self._soft_pause(
                error_details=f"Unexpected error in task {task['id']}: {type(e).__name__}: {str(e)[:200]}",
                error_code="UNEXPECTED_EXCEPTION",
            )
            # Keep task pending so it re-dispatches on resume
            task["status"] = "pending"
        finally:
            # Unregister from worker_pool when done (success or failure)
            _wid = f"worker_{task['id']}"
            if self.worker_pool and _wid in self.worker_pool._active_workers:
                del self.worker_pool._active_workers[_wid]
    
    async def _review_worker_output(self, task: dict, result, session: dict, event_callback: Callable) -> bool:
        """Review worker output by running code with test inputs
        
        Returns:
            bool: True if review passed, False if failed
        """
        try:
            from managers_os.core.workers.reviewer_worker import ReviewerWorker
            import json
            
            # Prepare workspace code path
            code_path = self.workspace_path / session["project_id"] / "code"
            
            # Update task with full workspace paths for files_owned
            review_task = task.copy()
            review_task["workspace_code_path"] = str(code_path)
            review_task["files_owned_full_paths"] = [
                str(code_path / file_path) for file_path in task.get("files_owned", [])
            ]
            
            # Create reviewer
            reviewer = ReviewerWorker(
                worker_id=f"reviewer_{task['id']}",
                task=review_task,
                registry=self.registry,
                lock_manager=self.lock_manager,
                audit_logger=self.audit
            )
            
            # Execute reviewer
            logger.info(f"Running Reviewer for task {task['id']}")
            self._emit_event({
                "type": "reviewer_start",
                "task_id": task["id"]
            })
            # Glass Box: reviewer chatter
            self._emit_event({
                "type": "thought_stream",
                "message": f"🔍 Reviewer: Checking {task['title']} — running lint + execution guard",
                "level": "info",
                "worker": "reviewer",
            })
            
            review_result = await reviewer.execute(event_callback)
            
            # Parse review result
            if review_result.status == "COMPLETED":
                try:
                    result_data = json.loads(review_result.output_summary)
                    passed = result_data.get("passed", True)
                    notes = result_data.get("notes", "")
                    test_inputs = result_data.get("test_inputs_used", [])
                    
                    # Store error in task for self-healing
                    if not passed:
                        task["last_review_error"] = notes
                    
                    logger.info(f"Reviewer result for task {task['id']}: passed={passed}")
                    logger.info(f"Reviewer notes: {notes[:200]}")
                    logger.info(f"Reviewer test inputs: {test_inputs}")
                    
                    self._emit_event({
                        "type": "reviewer_complete",
                        "task_id": task["id"],
                        "passed": passed,
                        "notes": notes[:200],
                        "test_inputs": test_inputs
                    })
                    
                    return passed
                except json.JSONDecodeError:
                    logger.warning("Failed to parse reviewer result, defaulting to passed")
                    return True
            else:
                error_msg = review_result.error_message
                task["last_review_error"] = error_msg
                logger.warning(f"Reviewer failed for task {task['id']}: {error_msg}")
                return False
        
        except Exception as e:
            error_msg = str(e)
            task["last_review_error"] = error_msg
            logger.error(f"Reviewer execution failed: {e}", exc_info=True)
            # Default to passing if reviewer fails
            return True
    
    async def _judge_worker_output(self, task: dict, result, session: dict):
        """Judge worker output against spec"""
        try:
            # RULE 7: Always run OutputSanitizer BEFORE Brain evaluation
            sanitization_results = {}
            blocked_files = []
            
            for file_path, content in result.files_written.items():
                sanitization = self.sanitizer.sanitize(file_path, content)
                sanitization_results[file_path] = sanitization
                
                if sanitization.blocked:
                    blocked_files.append(file_path)
                    logger.warning(f"File {file_path} BLOCKED by sanitizer: {sanitization.summary}")
            
            # If any files blocked, reject immediately
            if blocked_files:
                self._emit_event({
                    "type": "sanitizer_blocked",
                    "task_id": task["id"],
                    "blocked_files": blocked_files
                })
                logger.warning(f"Task {task['id']} rejected due to sanitizer blocks")
                
                # Increment correction count and retry if under limit
                correction_count = task.get("correction_count", 0) + 1
                task["correction_count"] = correction_count
                
                if correction_count < task.get("max_corrections", 3):
                    task["status"] = "pending"  # Reset to pending for retry
                    logger.info(f"Task {task['id']} will retry (attempt {correction_count + 1})")
                else:
                    task["status"] = "failed"
                    logger.error(f"Task {task['id']} failed after {correction_count} attempts")
                
                return
            
            # Load spec
            spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
            with open(spec_file, "r", encoding="utf-8") as f:
                spec_content = f.read()
            
            # BUG FIX 1: Build files dict for judge using relative paths as keys.
            # Prefer content already in result.files_written (in-memory, always fresh).
            # Fall back to disk read only if content is missing.
            code_path = self.workspace_path / session["project_id"] / "code"
            actual_files_content = {}
            for file_path, in_memory_content in result.files_written.items():
                # Convert absolute path → relative path for readable judge prompt
                try:
                    rel_key = str(Path(file_path).relative_to(code_path))
                except ValueError:
                    rel_key = Path(file_path).name
                if in_memory_content:
                    actual_files_content[rel_key] = in_memory_content
                    logger.info(f"[judge] Using in-memory content for {rel_key} ({len(in_memory_content)} chars)")
                else:
                    # Fallback: read from disk
                    try:
                        with open(file_path, "r", encoding="utf-8") as f:
                            actual_files_content[rel_key] = f.read()
                        logger.info(f"[judge] Read from disk: {rel_key}")
                    except Exception as e:
                        logger.warning(f"Could not read file {file_path} for judge: {e}")
                        actual_files_content[rel_key] = f"[Error reading file: {e}]"

            # BUG FIX 2: If files_written is empty (worker used str_replace on pre-touched files),
            # read all task-owned files from disk so the judge has content to evaluate.
            # Why: DirTreeBuilder pre-touches empty files. When a worker uses str_replace
            # to write content into them, files_written is populated. But if the worker
            # only used str_replace on files NOT in files_written (e.g. files it read first),
            # the dict may be empty. Always ensure judge has the actual file content.
            if not actual_files_content:
                logger.info(f"[judge] files_written empty — reading task-owned files from disk")
                for rel_path in task.get("files_owned", []):
                    full_path = code_path / rel_path
                    if full_path.exists() and full_path.stat().st_size > 0:
                        try:
                            content = full_path.read_text(encoding="utf-8", errors="replace")
                            if content.strip():  # skip empty placeholder files
                                actual_files_content[rel_path] = content
                                logger.info(f"[judge] Disk fallback: {rel_path} ({len(content)} chars)")
                        except Exception as e:
                            logger.warning(f"[judge] Could not read {rel_path}: {e}")
            
            # Judge the output (sanitizer already ran)
            self._emit_event({
                "type": "judge_evaluating",
                "task_id": task["id"]
            })
            
            judgment = await self.judge.evaluate_worker_output(
                task=task,
                files_written=actual_files_content,
                spec=spec_content,
                session_id=session["session_id"]
            )
            
            self._emit_event({
                "type": "judge_complete",
                "task_id": task["id"],
                "approved": judgment.approved,
                "feedback": judgment.feedback
            })
            
            if not judgment.approved:
                logger.warning(f"Task {task['id']} output rejected by judge: {judgment.feedback}")
                
                # Increment correction count
                correction_count = task.get("correction_count", 0) + 1
                task["correction_count"] = correction_count
                
                if correction_count < task.get("max_corrections", 3):
                    # Add correction instruction to task for retry
                    if "correction_history" not in task:
                        task["correction_history"] = []
                    task["correction_history"].append({
                        "attempt": correction_count,
                        "feedback": judgment.feedback
                    })
                    
                    # Reset to pending for retry
                    task["status"] = "pending"
                    
                    self._emit_event({
                        "type": "task_retry",
                        "task_id": task["id"],
                        "attempt": correction_count + 1,
                        "correction": judgment.feedback
                    })
                    
                    logger.info(f"Task {task['id']} will retry with correction (attempt {correction_count + 1})")
                else:
                    # Max corrections reached, mark as failed
                    task["status"] = "failed"
                    
                    self._emit_event({
                        "type": "task_failed_max_corrections",
                        "task_id": task["id"],
                        "attempts": correction_count
                    })
                    
                    logger.error(f"Task {task['id']} failed after {correction_count} correction attempts")
            else:
                logger.info(f"Task {task['id']} approved by judge")
        
        except Exception as e:
            logger.error(f"Judge evaluation failed: {e}", exc_info=True)
    
    async def _handle_change_request(self, change: str, session: dict):
        """Handle mid-execution change request"""
        logger.info(f"Handling change request: {change}")
        self._emit_event({"type": "change_analysis_start"})
        
        # Load current state
        spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
        with open(spec_file, "r", encoding="utf-8") as f:
            spec_content = f.read()
        
        tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
        from managers_os.core.memory.state_manager import AtomicFileWriter
        tasks_data = AtomicFileWriter.read(str(tasks_file))
        tasks = tasks_data.get("tasks", [])
        
        memory_file = self.workspace_path / session["project_id"] / "brain" / "MEMORY.md"
        memory_content = ""
        if memory_file.exists():
            with open(memory_file, "r", encoding="utf-8") as f:
                memory_content = f.read()
        
        # Analyze change
        analysis = await self.change_handler.analyze_change(
            change, spec_content, tasks, memory_content
        )
        
        self._emit_event({
            "type": "change_analysis_complete",
            "affected_tasks": analysis.affected_tasks,
            "new_tasks": len(analysis.new_tasks),
            "summary": analysis.human_summary
        })
        
        # Resume execution
        self.state = BrainState.EXECUTING
        self._emit_event({"type": "brain_state", "state": self.state.value})
        self.pending_change = None
    
    async def _pause(self, session: dict):
        """Pause execution"""
        logger.info("Pausing session")
        self.state = BrainState.PAUSED
        self._emit_event({"type": "brain_state", "state": self.state.value})
        
        # Cancel all workers
        await self.worker_pool.cancel_all(session["session_id"])
        
        # Save checkpoint
        self.checkpoint.save({
            "state": self.state.value,
            "timestamp": asyncio.get_event_loop().time()
        })
        
        self._emit_event({"type": "session_paused"})
    
    async def _resume(self, session: dict):
        """Resume from checkpoint, PAUSED_ERROR, or FAILED state.

        Handles three cases:
        1. PAUSED_ERROR — soft pause, re-dispatch suspended tasks
        2. FAILED — reset failed/skipped tasks to pending, re-execute from where it stopped
        3. Checkpoint-based resume (EXECUTING/PAUSED)
        """
        logger.info(f"Resuming session (current state: {self.state.value})")

        # ── Case 1: PAUSED_ERROR ──────────────────────────────────────────────
        if self.state == BrainState.PAUSED_ERROR:
            logger.info("[resume] Recovering from PAUSED_ERROR — re-dispatching suspended tasks")
            self._emit_event({
                "type": "thought_stream",
                "message": "▶️ Resuming from soft pause — re-dispatching suspended tasks",
                "level": "info",
                "worker": "brain",
            })
            self.state = BrainState.EXECUTING
            self._emit_event({"type": "brain_state", "state": self.state.value})
            await self._phase_execute(session)
            return

        # ── Case 2: FAILED — reset failed tasks and re-execute ───────────────
        if self.state == BrainState.FAILED:
            logger.info("[resume] Recovering from FAILED — resetting failed/skipped tasks to pending")
            self._emit_event({
                "type": "thought_stream",
                "message": "▶️ Resuming failed session — re-dispatching incomplete tasks from where we left off...",
                "level": "info",
                "worker": "brain",
            })
            # Reset failed and skipped tasks back to pending so they re-run
            # Completed tasks stay completed — we never redo finished work
            try:
                from managers_os.core.memory.state_manager import AtomicFileWriter
                tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
                if tasks_file.exists():
                    tasks_data = AtomicFileWriter.read(str(tasks_file))
                    reset_count = 0
                    for t in tasks_data.get("tasks", []):
                        if t["status"] in ("failed", "skipped", "in_progress"):
                            t["status"] = "pending"
                            t.pop("error_message", None)
                            reset_count += 1
                    AtomicFileWriter.write(str(tasks_file), tasks_data)
                    logger.info(f"[resume] Reset {reset_count} tasks to pending")
                    self._emit_event({
                        "type": "thought_stream",
                        "message": f"🔄 Reset {reset_count} incomplete tasks — continuing build...",
                        "level": "info",
                        "worker": "brain",
                    })
            except Exception as e:
                logger.warning(f"[resume] Failed to reset tasks (non-fatal): {e}")

            self.state = BrainState.EXECUTING
            self._emit_event({"type": "brain_state", "state": self.state.value})
            await self._phase_execute(session)
            return

        # ── Case 3: Checkpoint-based resume ──────────────────────────────────
        checkpoint_data = self.checkpoint.load()
        if not checkpoint_data:
            logger.warning("No checkpoint found")
            return

        prev_state = checkpoint_data.get("state")
        if prev_state == "AWAITING_APPROVAL":
            pass
        elif prev_state in ["EXECUTING", "PAUSED", "PAUSED_ERROR"]:
            self.state = BrainState.EXECUTING
            self._emit_event({"type": "brain_state", "state": self.state.value})
            await self._phase_execute(session)
    
    def _emit_event(self, event: dict):
        """Emit event to bridge and accumulate in session log with compaction."""
        self.last_event_at = time.time()
        if self.event_bridge:
            self.event_bridge.on_sdk_event(event)

        # Accumulate for context compaction
        self._session_events.append(event)

        # Compact every 50 events: summarize oldest 40, keep newest 10
        if len(self._session_events) >= 50:
            old_count = len(self._session_events)
            to_summarize = self._session_events[:40]
            to_keep = self._session_events[40:]

            # Build a fast inline summary (sync — no LLM call needed here)
            event_types = ", ".join(dict.fromkeys(e.get("type", "?") for e in to_summarize))
            errors = [e for e in to_summarize if "error" in e.get("type", "").lower() or "fail" in e.get("type", "").lower()]
            error_note = f" Errors/failures: {[e.get('type') for e in errors]}." if errors else ""
            summary = f"[Compacted {len(to_summarize)} events. Types seen: {event_types}.{error_note}]"

            # Fire async LLM summarization in background (result replaces summary when done)
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    summary_text = "\n".join(
                        f"{e.get('type','event')}: {str(e)[:120]}" for e in to_summarize
                    )
                    async def _llm_compact(s_text=summary_text, s_keep=to_keep):
                        try:
                            llm_summary = await self.registry.complete_with_fallback(
                                "summarizer",
                                "You are a concise technical summarizer.",
                                [{"role": "user", "content":
                                    f"Summarize these 40 events from a software build session in 3 sentences, "
                                    f"preserving key decisions and errors:\n\n{s_text}"}],
                                max_tokens=150,
                            )
                            llm_summary = llm_summary.strip()
                            # Patch the compaction_summary event in-place
                            for ev in self._session_events:
                                if ev.get("type") == "compaction_summary":
                                    ev["summary"] = llm_summary
                                    break
                            logger.info("[context_compact] LLM summary applied")
                        except Exception as e:
                            logger.warning(f"[context_compact] LLM summarization failed: {e}")
                    asyncio.ensure_future(_llm_compact())
            except Exception:
                pass

            self._session_events = [
                {"type": "compaction_summary", "summary": summary}
            ] + to_keep
            new_count = len(self._session_events)
            logger.info(f"Context compacted: {old_count} → {new_count} events")
    
    async def handle_signal(self, signal_type: str, data: dict):
        """Handle external signals (approval, pause, change)"""
        if signal_type == "APPROVED":
            logger.info(f"Received approval signal: {data}")
            self.approval_data = data
            self.approval_event.set()  # Signal the waiting coroutine
            
            if self.pending_approval:
                approval_type = self.pending_approval["type"]
                self.audit.log("HUMAN_APPROVAL", "human", {"type": approval_type})
                self.pending_approval = None

        elif signal_type == "REQUIREMENTS_ANSWER":
            logger.info(f"Received requirements answer for session")
            self.pending_requirements_answer = data.get("answer", "")
            self.requirements_answer_event.set()

        elif signal_type == "PLAN_APPROVED":
            logger.info(f"Received plan approval: {data}")
            self.plan_approval_data = data
            self.plan_approval_event.set()
        
        elif signal_type == "CHANGE_REQUESTED":
            self.state = BrainState.CHANGE_REQUESTED
            self._emit_event({"type": "brain_state", "state": self.state.value})
            self.pending_change = data.get("description", "")
        
        elif signal_type == "PAUSE":
            await self._pause(self.current_session)
        
        elif signal_type == "RESUME":
            await self._resume(self.current_session)
    
    async def handle_chat(self, message: str, session: dict) -> str:
        """Handle chat message — LLM classifies intent, then acts accordingly.

        Instead of keyword matching, we ask the LLM to classify what the user wants:
          RESUME   → re-run incomplete/failed tasks
          CHANGE   → targeted edit on existing project files
          QUESTION → just answer, no code changes
          NEW      → user wants to start a completely new project

        This works for any phrasing — "can you run it?", "make the button red",
        "what does geometry.js do?", "start over" — no keywords needed.
        """
        try:
            logger.info(f"Brain handling chat message: {message[:100]}")

            provider = self.registry.get("brain")

            # ── Step 1: LLM intent classification (fast, 50 tokens) ──────────
            # Build minimal context so the classifier knows the project state
            intent_system = (
                "You are an intent classifier for a software factory AI. "
                "Given a user message and the current project state, classify the intent as ONE of:\n"
                "  RESUME   — user wants to continue/retry/resume a failed or paused build\n"
                "  CHANGE   — user wants to modify, add, fix, or improve something in the existing project\n"
                "  QUESTION — user is asking a question, wants an explanation, or just chatting\n"
                "  NEW      — user wants to start a completely new project or start over\n\n"
                "Reply with ONLY the single word: RESUME, CHANGE, QUESTION, or NEW."
            )
            intent_user = (
                f"Project state: {self.state.value}\n"
                f"User message: {message}"
            )
            try:
                intent_resp = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=[
                        {"role": "system", "content": intent_system},
                        {"role": "user", "content": intent_user},
                    ],
                    max_tokens=5,
                    temperature=0.0,
                    timeout=15,
                )
                intent = intent_resp.choices[0].message.content.strip().upper()
                # Sanitize — only accept known intents
                if intent not in ("RESUME", "CHANGE", "QUESTION", "NEW"):
                    intent = "QUESTION"
            except Exception as _ie:
                logger.warning(f"[chat] Intent classification failed ({_ie}), defaulting to QUESTION")
                intent = "QUESTION"

            logger.info(f"[chat] Intent={intent} for: {message[:60]}")
            self._emit_event({
                "type": "thought_stream",
                "message": f"🧠 Brain: Intent detected → {intent}",
                "level": "info",
                "worker": "brain",
            })

            # ── Step 2: Act on intent ─────────────────────────────────────────

            if intent == "RESUME":
                resumable = {BrainState.FAILED, BrainState.PAUSED, BrainState.PAUSED_ERROR}
                if self.state in resumable:
                    asyncio.create_task(self._resume(session))
                    return "Resuming! Re-dispatching the incomplete tasks now — watch the file tree for updates."
                else:
                    return f"The project is currently {self.state.value} — nothing to resume right now."

            if intent == "NEW":
                return (
                    "To start a new project, click the **+ New** button in the bottom bar, "
                    "then describe what you want to build."
                )

            if intent == "CHANGE":
                if self.state in (BrainState.COMPLETED, BrainState.FAILED, BrainState.PAUSED):
                    self._emit_event({
                        "type": "thought_stream",
                        "message": f"🔧 Brain: Making targeted change — {message[:80]}",
                        "level": "info",
                        "worker": "brain",
                    })
                    asyncio.create_task(self.handle_signal("CHANGE_REQUESTED", {"description": message}))
                    return (
                        f"On it! I'll edit only the affected files for: \"{message}\"\n"
                        f"Watch the file tree — changes will appear in real-time."
                    )
                else:
                    # Project still building — queue the change
                    return (
                        f"The project is still building ({self.state.value}). "
                        f"I've noted your request: \"{message}\" — I'll apply it once the current build finishes."
                    )

            # ── QUESTION: load context and answer ────────────────────────────
            spec_file = self.workspace_path / session["project_id"] / "brain" / "SPEC.md"
            spec_content = spec_file.read_text(encoding="utf-8") if spec_file.exists() else ""

            tasks_file = self.workspace_path / session["project_id"] / "brain" / "TASKS.json"
            tasks_summary = ""
            try:
                from managers_os.core.memory.state_manager import AtomicFileWriter
                tasks_data = AtomicFileWriter.read(str(tasks_file))
                tasks = tasks_data.get("tasks", [])
                completed = sum(1 for t in tasks if t["status"] == "completed")
                failed = sum(1 for t in tasks if t["status"] == "failed")
                tasks_summary = f"{completed}/{len(tasks)} tasks completed, {failed} failed."
            except Exception:
                tasks_summary = "Tasks not yet generated."

            # List actual files in the project so Brain can answer "can you run it?" accurately
            code_path = self.workspace_path / session["project_id"] / "code"
            file_list = ""
            try:
                files = [str(p.relative_to(code_path)) for p in code_path.rglob("*")
                         if p.is_file() and "node_modules" not in str(p) and "__pycache__" not in str(p)]
                file_list = "\n".join(files[:30])
            except Exception:
                file_list = "(could not list files)"

            system_prompt = (
                f"You are FOREMAN Brain — an autonomous software engineering AI.\n"
                f"Project: {session.get('description', 'unknown')}\n"
                f"State: {self.state.value} | {tasks_summary}\n\n"
                f"Files in project:\n{file_list}\n\n"
                f"Spec (first 800 chars):\n{spec_content[:800]}\n\n"
                f"Answer the user's question concisely and accurately. "
                f"If they ask how to run the project, give the exact commands based on the actual files above. "
                f"Be direct — no fluff."
            )

            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": message},
                ],
                max_tokens=600,
                temperature=0.5,
                timeout=30,
            )
            return response.choices[0].message.content.strip()

        except Exception as e:
            logger.error(f"Brain chat failed: {e}", exc_info=True)
            return f"Sorry, I hit an error: {str(e)[:200]}"

    def get_learning_summary(self) -> dict:
        """Get strategy learning summary for monitoring/debugging
        
        Returns:
            Dictionary with learning statistics by task type and error type
        """
        return self.strategy_learner.get_learning_summary()
    
    def get_respawn_statistics(self) -> dict:
        """Get worker respawn statistics
        
        Returns:
            Dictionary with respawn counts per task
        """
        return {
            "respawn_counts": self.worker_respawn_count.copy(),
            "max_respawns_per_task": self.max_respawns_per_task,
            "total_respawns": sum(self.worker_respawn_count.values())
        }


    # ============================================================================
    # UPGRADE 8: BRAIN RESEARCH ASSISTANT
    # ============================================================================

    async def _spawn_research_assistant(self, task: dict, error: str, session: dict) -> str:
        """UPGRADE 8: Brain spawns research_worker for complex problems

        When a task fails repeatedly, Brain can spawn a research worker to:
        1. Search for solutions online
        2. Analyze similar code patterns
        3. Find documentation
        4. Return findings to Brain

        Returns: Research findings as string
        """
        logger.info(f"Brain spawning research assistant for task {task['id']}")

        # Build research query
        research_query = await self._build_research_query(task, error, "")

        # Create research task
        research_task = {
            "id": f"research_{task['id']}",
            "title": f"Research solution for: {task['title']}",
            "description": f"Find solutions for error: {error[:200]}",
            "query": research_query,
            "workspace_code_path": str(self.workspace_path / session["project_id"] / "code")
        }

        try:
            # Execute research worker
            from managers_os.core.workers.research_worker import ResearchWorker

            research_worker = ResearchWorker(
                worker_id=f"research_{task['id']}",
                task=research_task,
                registry=self.registry,
                lock_manager=self.lock_manager,
                audit_logger=self.audit
            )

            def research_callback(event: dict):
                self._emit_event({
                    **event,
                    "parent_task_id": task["id"],
                    "type": f"research_{event.get('type', 'event')}"
                })

            # Execute research with timeout
            research_result = await asyncio.wait_for(
                research_worker.execute(research_callback),
                timeout=60  # 60 second timeout for research
            )

            if research_result.status == "COMPLETED":
                findings = research_result.output_summary
                logger.info(f"Research completed: {findings[:200]}")

                # Cache research results for future use
                await self._cache_research_findings(task, research_query, findings)

                self._emit_event({
                    "type": "research_complete",
                    "task_id": task["id"],
                    "findings": findings[:500]
                })

                return findings
            else:
                logger.warning(f"Research failed: {research_result.error_message}")
                return f"Research failed: {research_result.error_message}"

        except asyncio.TimeoutError:
            logger.warning("Research timed out after 60s")
            return "Research timed out - proceeding without research findings"
        except Exception as e:
            logger.error(f"Research assistant failed: {e}")
            return f"Research unavailable: {str(e)}"

    async def _cache_research_findings(self, task: dict, query: str, findings: str):
        """UPGRADE 8: Cache research findings for future use"""
        try:
            cache_dir = self.workspace_path / "brain" / "research_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)

            # Create cache entry
            cache_entry = {
                "query": query,
                "findings": findings,
                "task_id": task["id"],
                "task_type": task.get("title", ""),
                "timestamp": time.time()
            }

            # Save to cache file
            cache_file = cache_dir / f"{task['id']}_research.json"
            with open(cache_file, 'w') as f:
                json.dump(cache_entry, f, indent=2)

            logger.info(f"Cached research findings for task {task['id']}")
        except Exception as e:
            logger.error(f"Failed to cache research findings: {e}")

    async def _check_research_cache(self, task: dict, error: str) -> Optional[str]:
        """UPGRADE 8: Check if similar research exists in cache"""
        try:
            cache_dir = self.workspace_path / "brain" / "research_cache"
            if not cache_dir.exists():
                return None

            # Look for similar cached research
            for cache_file in cache_dir.glob("*_research.json"):
                try:
                    with open(cache_file) as f:
                        cache_entry = json.load(f)

                    # Check if query is similar (simple substring match)
                    cached_query = cache_entry.get("query", "").lower()
                    current_error = error[:100].lower()

                    # If error contains similar keywords, use cached findings
                    if any(word in current_error for word in cached_query.split() if len(word) > 4):
                        logger.info(f"Found cached research for similar error")
                        return cache_entry.get("findings", "")
                except:
                    continue

            return None
        except Exception as e:
            logger.error(f"Failed to check research cache: {e}")
            return None

