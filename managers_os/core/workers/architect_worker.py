import logging
import json
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class ArchitectWorker:
    """Produces REQUIREMENTS.md, SPEC.md, DESIGN.md, and TASKS.json from a requirements summary.

    This is a private worker — it has NO access to task dispatch, Reviewer, or Judge.
    It is called directly by the Brain and returns a structured result dict.
    """

    def __init__(self, registry, requirements_text: str, project_path: Path, emit_event=None):
        self.registry = registry
        self.requirements_text = requirements_text
        self.project_path = Path(project_path)
        self._emit = emit_event or (lambda e: None)  # no-op if not provided

    async def execute(self, feedback: Optional[str] = None) -> dict:
        """Run the architect pipeline and write all 4 documents.

        Args:
            feedback: Optional revision feedback from Brain review loop.

        Returns:
            {"success": bool, "files_created": [...], "tasks_count": int, "error": str|None}
        """
        brain_dir = self.project_path / "brain"
        brain_dir.mkdir(parents=True, exist_ok=True)

        try:
            provider = self.registry.get("brain")

            feedback_section = ""
            if feedback:
                feedback_section = f"\n\n## REVISION FEEDBACK (apply these changes)\n{feedback}\n"

            # ── Step 1: REQUIREMENTS.md ──────────────────────────────────────
            self._emit({"type": "thought_stream", "message": "📋 Architect: Writing REQUIREMENTS.md...", "level": "info", "worker": "brain"})
            req_content = await self._generate_requirements(provider, feedback_section)
            (brain_dir / "REQUIREMENTS.md").write_text(req_content, encoding="utf-8")
            logger.info("[architect] Wrote REQUIREMENTS.md")
            self._emit({"type": "thought_stream", "message": "✅ Architect: REQUIREMENTS.md done", "level": "info", "worker": "brain"})

            # ── Step 2: SPEC.md ──────────────────────────────────────────────
            self._emit({"type": "thought_stream", "message": "📐 Architect: Writing SPEC.md (API endpoints, data models)...", "level": "info", "worker": "brain"})
            spec_content = await self._generate_spec(provider, req_content, feedback_section)
            (brain_dir / "SPEC.md").write_text(spec_content, encoding="utf-8")
            logger.info("[architect] Wrote SPEC.md")
            self._emit({"type": "thought_stream", "message": "✅ Architect: SPEC.md done", "level": "info", "worker": "brain"})

            # ── Step 3: DESIGN.md ────────────────────────────────────────────
            self._emit({"type": "thought_stream", "message": "🏗️ Architect: Writing DESIGN.md (architecture & data flow)...", "level": "info", "worker": "brain"})
            design_content = await self._generate_design(provider, req_content, spec_content, feedback_section)
            (brain_dir / "DESIGN.md").write_text(design_content, encoding="utf-8")
            logger.info("[architect] Wrote DESIGN.md")
            self._emit({"type": "thought_stream", "message": "✅ Architect: DESIGN.md done", "level": "info", "worker": "brain"})

            # ── Step 4: TASKS.json ───────────────────────────────────────────
            self._emit({"type": "thought_stream", "message": "📝 Architect: Decomposing into tasks (TASKS.json)...", "level": "info", "worker": "brain"})
            tasks = await self._generate_tasks(provider, req_content, spec_content, design_content, feedback_section)
            tasks_data = {"tasks": tasks}
            (brain_dir / "TASKS.json").write_text(json.dumps(tasks_data, indent=2), encoding="utf-8")
            logger.info(f"[architect] Wrote TASKS.json ({len(tasks)} tasks)")
            self._emit({"type": "thought_stream", "message": f"✅ Architect: Plan ready — {len(tasks)} tasks decomposed", "level": "info", "worker": "brain"})

            return {
                "success": True,
                "files_created": [
                    str(brain_dir / "REQUIREMENTS.md"),
                    str(brain_dir / "SPEC.md"),
                    str(brain_dir / "DESIGN.md"),
                    str(brain_dir / "TASKS.json"),
                ],
                "tasks_count": len(tasks),
                "error": None,
            }

        except Exception as e:
            logger.error(f"[architect] Failed: {e}", exc_info=True)
            return {"success": False, "files_created": [], "tasks_count": 0, "error": str(e)}

    # ── Private generation helpers ───────────────────────────────────────────

    async def _generate_requirements(self, provider, feedback_section: str) -> str:
        system = (
            "You are a senior software architect with 15+ years of experience. "
            "You prioritize maintainability, separation of concerns, and explicit contracts. "
            "You name exact files, classes, and functions — never vague descriptions. "
            "You identify integration points upfront so workers never have to guess. "
            "Produce a clear, structured REQUIREMENTS.md from the user's requirements summary. "
            "Include: Overview, Functional Requirements (numbered), Non-Functional Requirements, "
            "Constraints, and Out of Scope sections."
        )
        user = f"Requirements summary:\n\n{self.requirements_text}{feedback_section}"
        return await self._call(provider, system, user, max_tokens=1500)

    async def _generate_spec(self, provider, requirements: str, feedback_section: str) -> str:
        system = (
            "You are a senior software architect. "
            "Produce a detailed SPEC.md from the requirements. "
            "Include: Tech Stack, API Endpoints (with request/response schemas), "
            "Data Models, File Structure, and explicit Constraints (especially what NOT to use). "
            "Preserve all negative constraints verbatim (e.g. 'Do NOT use SQLAlchemy')."
        )
        user = f"Requirements:\n\n{requirements}{feedback_section}"
        return await self._call(provider, system, user, max_tokens=2000)

    async def _generate_design(self, provider, requirements: str, spec: str, feedback_section: str) -> str:
        system = (
            "You are a senior software architect. "
            "Produce a DESIGN.md covering: Architecture Diagram (ASCII), "
            "Component Responsibilities, Data Flow, Error Handling Strategy, "
            "and Testing Strategy.\n\n"
            "INTERFACE CONTRACTS section is MANDATORY and must contain for each file:\n"
            "- Exact Python import statement that other files must use\n"
            "- Example:\n"
            "  main.py must contain: from app.routers import books; app.include_router(books.router)\n"
            "  books.py must contain: from app.database import get_connection, execute_query\n"
            "  database.py must contain: (no imports from other project files)\n"
            "  models.py must contain: (no imports from other project files)\n"
            "These must be EXACT import lines, not descriptions."
        )
        user = f"Requirements:\n{requirements}\n\nSpec:\n{spec}{feedback_section}"
        return await self._call(provider, system, user, max_tokens=1500)

    async def _generate_tasks(
        self, provider, requirements: str, spec: str, design: str, feedback_section: str
    ) -> list[dict]:
        system = (
            "You are a senior engineering manager decomposing a project into tasks. "
            "Return ONLY a valid JSON array of task objects. No markdown, no explanation. "
            "Each task must have these exact fields:\n"
            "  id (string, e.g. 'task_1'),\n"
            "  title (string),\n"
            "  description (string — include CONSTRAINTS: lines for any negative constraints),\n"
            "  files_owned (array of relative file paths),\n"
            "  depends_on (array of task ids),\n"
            "  status (always 'pending'),\n"
            "  acceptance_criteria (string — how to verify this task is done. "
            "IMPORTANT: Never require Python stdlib modules (sqlite3, os, sys, json, etc.) in requirements.txt — they are built-in. "
            "Only require third-party packages like fastapi, uvicorn, pydantic, httpx, etc.),\n"
            "  imports_from (array of task ids this task imports code from),\n"
            "  exports_to (array of task ids that will import from this task),\n"
            "  spec_constraints (array of constraint strings, e.g. ['Do NOT use SQLAlchemy']),\n"
            "  context_from_dependencies (object mapping dep task_id -> {file, exact_names} — "
            "list the EXACT class/function names this task must use when importing from that dep. "
            "Example: {\"task_2\": {\"file\": \"app/database.py\", \"exact_names\": [\"get_connection\", \"create_tables\"]}}. "
            "Set to {} if no dependencies.)\n\n"
            "CRITICAL TASK OWNERSHIP RULES — violations cause integration failures:\n"
            "1. FILE EXCLUSIVITY: Each file must appear in exactly ONE task's files_owned. No sharing.\n"
            "2. NO CROSS-TASK MODIFICATION: A task may only write files in its own files_owned. "
            "If task_5 needs validation in models.py, then models.py must be in task_5's files_owned, not task_3's.\n"
            "3. DESIGN TASKS TO BE COMPLETE: Each task produces a complete, final version of its files. "
            "Never design 'add validation later' tasks that modify already-completed files.\n"
            "4. VALIDATION BELONGS WITH THE MODEL: If a task creates a Pydantic model, that same task adds all validators.\n"
            "5. SCHEMA NAMES ARE CONTRACTS: Once a task creates a class named BookCreate, every dependent task "
            "must use exactly BookCreate. List exact class names in context_from_dependencies.\n"
            "6. NEVER include REQUIREMENTS.md, SPEC.md, DESIGN.md, or TASKS.json in any task's files_owned — "
            "those are brain documents, not code files. Workers must NOT create or modify them.\n\n"
            "CRITICAL RULE FOR main.py / app entry point:\n"
            "EVERY project MUST have a top-level entry point file: main.py (Python), app.py (Flask/FastAPI), "
            "server.js (Node), or index.js (Node). No exceptions — even CLI tools and scripts need a main.py.\n"
            "This entry point MUST be owned by the LAST task in the dependency chain — the task that wires everything together.\n"
            "Do NOT assign main.py to task_1 (setup). Instead:\n"
            "  - task_1 should create requirements.txt and any config files only\n"
            "  - The final task owns main.py at the ROOT of the project (not inside a subdirectory)\n"
            "  - The final task imports from ALL other tasks and wires them together\n"
            "  - The final task's context_from_dependencies must list every function/class by exact name\n"
            "  - For CLI tools: main.py uses argparse and calls functions from other modules\n"
            "  - For web servers: main.py creates the app and registers all routers\n"
            "  - This ensures main.py is written AFTER all modules exist and can import them correctly\n\n"
            "Propagate spec_constraints to EVERY task. Keep tasks small (1-3 files each)."
        )
        user = (
            f"Requirements:\n{requirements}\n\n"
            f"Spec:\n{spec}\n\n"
            f"Design:\n{design}"
            f"{feedback_section}"
        )
        raw = await self._call(provider, system, user, max_tokens=6000)

        # Extract JSON array from response
        raw = raw.strip()
        # Strip markdown fences if present
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)

        try:
            tasks = json.loads(raw)
            if isinstance(tasks, dict) and "tasks" in tasks:
                tasks = tasks["tasks"]
            if not isinstance(tasks, list):
                raise ValueError("Expected a JSON array")
            tasks = self._sanitize_tasks(tasks)
            return tasks
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning(f"[architect] JSON parse failed ({e}) — attempting repair on truncated response")

            # ── JSON repair: LLM often truncates mid-object when hitting max_tokens ──
            # Strategy: find the last complete task object and close the array cleanly.
            repaired = raw

            # Try to find the last complete '}' that closes a task object
            # Walk backwards to find a valid truncation point
            last_valid_end = -1
            depth = 0
            in_string = False
            escape_next = False
            for i, ch in enumerate(repaired):
                if escape_next:
                    escape_next = False
                    continue
                if ch == '\\' and in_string:
                    escape_next = True
                    continue
                if ch == '"' and not escape_next:
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if ch == '{':
                    depth += 1
                elif ch == '}':
                    depth -= 1
                    if depth == 0:
                        last_valid_end = i  # end of a complete top-level object

            if last_valid_end > 0:
                # Truncate to last complete object and close the array
                repaired = repaired[:last_valid_end + 1]
                # Find the opening '[' and close it
                open_bracket = repaired.find('[')
                if open_bracket >= 0:
                    repaired = repaired[open_bracket:] + ']'
                else:
                    repaired = '[' + repaired + ']'

                try:
                    tasks = json.loads(repaired)
                    if isinstance(tasks, dict) and "tasks" in tasks:
                        tasks = tasks["tasks"]
                    if isinstance(tasks, list) and len(tasks) > 0:
                        logger.info(f"[architect] JSON repaired — recovered {len(tasks)} tasks from truncated response")
                        self._emit({"type": "thought_stream", "message": f"⚠️ Architect: JSON was truncated, recovered {len(tasks)} tasks — continuing", "level": "info", "worker": "brain"})
                        tasks = self._sanitize_tasks(tasks)
                        return tasks
                except Exception as repair_err:
                    logger.warning(f"[architect] JSON repair also failed: {repair_err}")

            logger.error(f"[architect] Failed to parse tasks JSON: {e}\nRaw: {raw[:500]}")
            raise ValueError(f"Architect returned invalid tasks JSON: {e}")

    def _sanitize_tasks(self, tasks: list) -> list:
        """Post-generation sanitization: strip brain docs from files_owned,
        fix duplicate file ownership, ensure main.py exists in last task."""
        # Brain docs that workers must never own
        BRAIN_DOCS = {"requirements.md", "spec.md", "design.md", "tasks.json"}

        # Strip brain docs from all tasks
        for task in tasks:
            original = task.get("files_owned", [])
            cleaned = [f for f in original if Path(f).name.lower() not in BRAIN_DOCS]
            if len(cleaned) != len(original):
                removed = set(original) - set(cleaned)
                logger.warning(f"[architect] Removed brain docs from {task['id']}.files_owned: {removed}")
                task["files_owned"] = cleaned

        # Fix duplicate file ownership — first task to claim a file wins
        seen_files: set = set()
        for task in tasks:
            unique = []
            for f in task.get("files_owned", []):
                if f not in seen_files:
                    seen_files.add(f)
                    unique.append(f)
                else:
                    logger.warning(f"[architect] Duplicate file {f!r} removed from {task['id']}.files_owned")
            task["files_owned"] = unique

        # Ensure at least one task owns main.py (or app.py)
        entry_points = {"main.py", "app.py", "server.js", "index.js"}
        has_entry = any(
            Path(f).name in entry_points
            for task in tasks
            for f in task.get("files_owned", [])
        )
        if not has_entry and tasks:
            # Add main.py to the last task
            last = tasks[-1]
            last.setdefault("files_owned", [])
            last["files_owned"].append("main.py")
            logger.warning(f"[architect] No entry point found — added main.py to {last['id']}")

        # Fix tasks with empty files_owned (skip task_1 — it may legitimately own only config)
        # Derive a filename from the task title
        for i, task in enumerate(tasks):
            if i == 0:
                continue  # skip first task (setup/config)
            if not task.get("files_owned"):
                task_id = task.get("id", f"task_{i+1}")
                title = task.get("title", f"task_{i+1}")
                # Derive folder from first non-empty files_owned in any other task
                folder = ""
                for other in tasks:
                    for f in other.get("files_owned", []):
                        parts = Path(f).parts
                        if len(parts) > 1:
                            folder = parts[0] + "/"
                            break
                    if folder:
                        break
                # Slugify title → filename
                import re as _re
                slug = title.lower().strip()
                slug = _re.sub(r"[^a-z0-9\s]", "", slug)
                slug = _re.sub(r"\s+", "_", slug).strip("_")
                # Remove common filler words to keep it short
                for word in ("implement_", "create_", "add_", "build_", "write_", "setup_"):
                    if slug.startswith(word):
                        slug = slug[len(word):]
                        break
                generated_name = f"{folder}{slug}.py"
                task["files_owned"] = [generated_name]
                logger.warning(f"[architect] task {task_id} had empty files_owned — assigned {generated_name}")

        return tasks

    async def _call(self, provider, system: str, user: str, max_tokens: int = 1500) -> str:
        timeouts = [120, 180, 300]
        last_error = None
        for attempt, timeout_seconds in enumerate(timeouts):
            try:
                logger.info(f"[architect] LLM call attempt {attempt+1}/3 with {timeout_seconds}s timeout")
                response = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    max_tokens=max_tokens,
                    temperature=0.3,
                    timeout=timeout_seconds,
                )
                return response.choices[0].message.content
            except Exception as e:
                err_str = str(e).lower()
                if "timeout" in err_str or "timed out" in err_str or "connection error" in err_str or "connectionerror" in err_str or "connection reset" in err_str:
                    last_error = e
                    logger.warning(f"[architect] Transient error on attempt {attempt+1}, retrying...")
                    continue
                raise  # non-retryable error, raise immediately
        raise last_error  # all 3 attempts timed out
