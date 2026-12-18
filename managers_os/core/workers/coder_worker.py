import logging
import json
import os
from typing import Callable, Optional
from pathlib import Path
from managers_os.core.workers.base_worker import CancellableWorker, WorkerResult, WorkerCancelled

logger = logging.getLogger(__name__)


class CoderWorker(CancellableWorker):
    """Worker that executes tasks using OpenHands SDK tools"""
    
    async def execute(self, event_callback: Callable, feedback: Optional[str] = None) -> WorkerResult:
        """Execute coding task using LLM function calling with OpenHands tools
        
        UPGRADE 3: Now accepts feedback parameter for intelligent retry
        """
        try:
            event_callback({"type": "worker_start", "worker_id": self.worker_id, "task": self.task["title"]})
            
            # Glass Box: wire event_callback so run_bash can stream terminal output
            self._event_callback = event_callback

            # UPGRADE 3: Store feedback for use in system prompt
            self.retry_feedback = feedback
            
            # Get workspace code path
            workspace_code_path = self.task.get("workspace_code_path", "")
            
            # Build OpenHands tool definitions in OpenAI function calling format
            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "execute_bash",
                        "description": "Execute a bash command in the terminal. Use this to run commands, install packages, test code, etc.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "command": {
                                    "type": "string",
                                    "description": "The bash command to execute"
                                }
                            },
                            "required": ["command"]
                        }
                    }
                },
                {
                    "type": "function",
                    "function": {
                        "name": "str_replace_editor",
                        "description": "Custom editing tool for viewing, creating and editing files. Use this to write code files.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "command": {
                                    "type": "string",
                                    "enum": ["view", "create", "str_replace", "insert"],
                                    "description": "The command to run: view (read file), create (new file), str_replace (edit file), insert (add at line)"
                                },
                                "path": {
                                    "type": "string",
                                    "description": "Absolute path to the file"
                                },
                                "file_text": {
                                    "type": "string",
                                    "description": "Required for 'create' command - the full content of the new file"
                                },
                                "old_str": {
                                    "type": "string",
                                    "description": "Required for 'str_replace' - the exact string to find and replace"
                                },
                                "new_str": {
                                    "type": "string",
                                    "description": "Required for 'str_replace' and 'insert' - the new string to insert"
                                },
                                "insert_line": {
                                    "type": "integer",
                                    "description": "Required for 'insert' - the line number to insert at"
                                }
                            },
                            "required": ["command", "path"]
                        }
                    }
                },
                {
                    "type": "function",
                    "function": {
                        "name": "request_cross_file_update",
                        "description": "Use this tool when you create a module, component, or function that needs to be imported, registered, or wired into another file that you do NOT own. This queues an update for the Brain to process after all tasks complete. Example: after creating a router, call this to wire it into main.py.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "target_file": {
                                    "type": "string",
                                    "description": "Relative path to the file that needs to be updated (e.g. 'app/main.py')"
                                },
                                "update_instruction": {
                                    "type": "string",
                                    "description": "Exact instruction for what to add/change in the target file. Be specific: include the exact import line and registration call."
                                }
                            },
                            "required": ["target_file", "update_instruction"]
                        }
                    }
                }
            ]
            
            # Build system prompt
            system_prompt = self._build_system_prompt(workspace_code_path)
            
            # Initialize conversation
            messages = [{"role": "user", "content": self._build_task_context()}]
            
            # Track files written and bash outputs
            files_written = {}
            bash_outputs = []
            
            # Iterative tool calling loop
            max_iterations = 20
            iteration = 0
            
            while iteration < max_iterations:
                self.check_cancellation()
                iteration += 1
                
                event_callback({"type": "worker_thinking", "worker_id": self.worker_id, "iteration": iteration})
                
                # Call LLM with tools
                response = await self._call_llm_with_tools(system_prompt, messages, tools)
                
                # Check if LLM wants to use tools
                if not response.get("tool_calls"):
                    # No more tool calls - task complete
                    logger.info(f"Worker {self.worker_id} finished (no more tool calls)")
                    break
                
                # Execute tool calls
                tool_results = []
                for tool_call in response["tool_calls"]:
                    self.check_cancellation()

                    tool_name = tool_call["function"]["name"]
                    # Handle truncated JSON from LLM (Unterminated string error)
                    # Why: DeepSeek occasionally truncates tool call arguments mid-JSON.
                    # Rather than crashing the worker, we skip the malformed call and
                    # let the LLM retry on the next iteration.
                    raw_args = tool_call["function"]["arguments"]
                    try:
                        tool_args = json.loads(raw_args)
                    except json.JSONDecodeError as _je:
                        logger.warning(f"[coder] Truncated tool call JSON for {tool_name}: {_je} — skipping call")
                        # Inject a message telling the LLM its response was truncated
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tool_call.get("id", "unknown"),
                            "content": f"ERROR: Your tool call arguments were truncated (JSON parse error: {_je}). Please retry with complete, valid JSON arguments.",
                        })
                        continue
                    tool_id = tool_call["id"]
                    
                    logger.info(f"Executing tool: {tool_name} with args: {tool_args}")
                    event_callback({
                        "type": "tool_call",
                        "worker_id": self.worker_id,
                        "tool": tool_name,
                        "args": tool_args
                    })
                    
                    # Execute the tool
                    if tool_name == "execute_bash":
                        result = await self._execute_bash_tool(tool_args, event_callback)
                        bash_outputs.append(result)
                        
                        # Check if this was a timeout on running a Python file directly
                        command = tool_args.get("command", "")
                        if "Bash command timeout" in result and "python3 " in command and ".py" in command and "py_compile" not in command:
                            # Inject warning to prevent infinite retry loop
                            result += "\n\nWARNING: This file requires interactive input — do NOT run it directly. Only use python3 -m py_compile to verify syntax. The Reviewer will handle execution."
                    elif tool_name == "str_replace_editor":
                        result = await self._execute_str_replace_tool(
                            tool_args, workspace_code_path, files_written, event_callback
                        )
                    elif tool_name == "request_cross_file_update":
                        result = await self._execute_cross_file_update_tool(tool_args)
                    else:
                        result = f"Unknown tool: {tool_name}"
                    
                    # UPGRADE 5: Continuous monitoring - verify after each tool call
                    is_valid, correction_msg = await self._verify_after_tool_call(
                        tool_name, tool_args, result, files_written
                    )
                    
                    if not is_valid:
                        # Inject correction feedback into result
                        result = f"{result}\n\n⚠️ VALIDATION FAILED: {correction_msg}\nPlease fix this issue before proceeding."
                        logger.warning(f"Tool validation failed: {correction_msg}")
                        event_callback({
                            "type": "validation_failed",
                            "worker_id": self.worker_id,
                            "tool": tool_name,
                            "issue": correction_msg
                        })
                    
                    tool_results.append({
                        "tool_call_id": tool_id,
                        "role": "tool",
                        "name": tool_name,
                        "content": result
                    })
                
                # Add assistant message and tool results to conversation
                messages.append({
                    "role": "assistant",
                    "content": response.get("content") or "",
                    "tool_calls": response["tool_calls"]
                })
                messages.extend(tool_results)

                # C-4: Enhanced Ghost Linter — mid-session speculative validation
                # After every 3 iterations, run ghost lint on all accumulated Python files.
                # Why: catches syntax errors early in the ReAct loop before the worker
                # has written 10 more tool calls on top of broken code.
                if iteration % 3 == 0 and files_written:
                    _lint_warnings = []
                    for _fp, _content in files_written.items():
                        if _fp.endswith(".py") and _content.strip():
                            _lint_result = self._ghost_lint(_fp, _content, event_callback)
                            if _lint_result:
                                _lint_warnings.append(_lint_result)
                    if _lint_warnings:
                        # Inject lint warnings into the conversation so the worker fixes them
                        _warning_msg = (
                            "⚠️ MID-SESSION GHOST LINTER ALERT:\n"
                            + "\n".join(_lint_warnings[:3])
                            + "\nFix these syntax errors before continuing."
                        )
                        messages.append({
                            "role": "user",
                            "content": _warning_msg,
                        })
                        logger.warning(f"[ghost-lint] Mid-session: {len(_lint_warnings)} syntax error(s) detected")
                        event_callback({
                            "type": "thought_stream",
                            "message": f"Ghost Linter (mid-session): {len(_lint_warnings)} syntax error(s) detected — injecting fix request",
                            "level": "warning",
                        })
            
            # Release locks
            for file_path in files_written.keys():
                await self.lock_manager.release_lock(self.worker_id, file_path)
            
            event_callback({"type": "worker_complete", "worker_id": self.worker_id})
            
            return WorkerResult(
                status="COMPLETED",
                files_written=files_written,
                sanitization_warnings={},
                output_summary=f"Generated {len(files_written)} files, ran {len(bash_outputs)} bash commands"
            )
        
        except WorkerCancelled:
            event_callback({"type": "worker_cancelled", "worker_id": self.worker_id})
            return WorkerResult(
                status="CANCELLED",
                files_written=files_written if 'files_written' in locals() else {},
                sanitization_warnings={},
                partial=True,
                output_summary="Worker cancelled, partial work saved"
            )
        
        except Exception as e:
            logger.error(f"Worker {self.worker_id} failed: {e}", exc_info=True)
            event_callback({"type": "worker_error", "worker_id": self.worker_id, "error": str(e)})
            return WorkerResult(
                status="FAILED",
                files_written={},
                sanitization_warnings={},
                error_message=str(e)
            )
    
    def _ghost_lint(self, file_path: str, content: str, event_callback) -> str:
        """C-3: Ghost Linter — speculative syntax validation before writing to disk.

        Runs py_compile on the file content in memory. If a syntax error is detected,
        emits a thought_stream alert and returns an error string to the worker.
        The worker receives the error immediately and can fix it before writing.

        Why this saves a full healing cycle: without ghost linting, the flow is:
          write broken file → reviewer runs ruff → reviewer fails → healing Level 1
          → worker fixes → write again → reviewer passes
        With ghost linting:
          ghost lint fails → worker fixes inline → write correct file → reviewer passes

        Only applies to Python files (.py). Other file types pass through.

        Returns: error string if syntax error found, empty string if clean.
        """
        if not file_path.endswith(".py"):
            return ""  # only lint Python files
        if not content.strip():
            return ""  # empty files are fine

        import py_compile
        import tempfile
        import os

        try:
            # Write to a temp file and compile it
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".py", delete=False, encoding="utf-8"
            ) as tmp:
                tmp.write(content)
                tmp_path = tmp.name

            try:
                py_compile.compile(tmp_path, doraise=True)
                return ""  # clean — no error
            except py_compile.PyCompileError as e:
                # Extract line number and message
                error_msg = str(e)
                # Format: "File ..., line N\n  <code>\nSyntaxError: ..."
                import re
                line_match = re.search(r"line (\d+)", error_msg)
                line_num = line_match.group(1) if line_match else "?"

                # Get the offending line
                lines = content.splitlines()
                try:
                    offending = lines[int(line_num) - 1].strip() if line_num != "?" else ""
                except (ValueError, IndexError):
                    offending = ""

                alert = (
                    f"GHOST LINTER: Syntax error detected in {Path(file_path).name} "
                    f"at line {line_num}: `{offending}`. "
                    f"Fix the syntax error before writing. Full error: {error_msg[:200]}"
                )

                logger.warning(f"[ghost-lint] {alert}")
                event_callback({
                    "type": "thought_stream",
                    "message": f"Ghost Linter caught syntax error in {Path(file_path).name} line {line_num}: {offending[:60]}",
                    "level": "warning",
                })
                event_callback({
                    "type": "ghost_lint_failure",
                    "worker_id": self.worker_id,
                    "file": file_path,
                    "line": line_num,
                    "error": error_msg[:300],
                })
                return alert
            finally:
                os.unlink(tmp_path)

        except Exception as e:
            logger.debug(f"[ghost-lint] Linting failed (non-fatal): {e}")
            return ""  # never block on ghost lint failure

    def _build_system_context(self, workspace_code_path: str, 
                              project_id: str,
                              project_description: str,
                              brain_instructions: str = "") -> str:
        """Build complete system context for worker.
        Brain decides what additional instructions to inject.
        Worker only sees what Brain approves.
        
        FIX 3: Only include the specific file this task is supposed to edit.
        """
        
        # Parse which file is relevant from task description
        task_desc = self.task.get('description', '').lower()
        task_title = self.task.get('title', '').lower()
        
        # Read existing files in workspace
        workspace_path = Path(workspace_code_path)
        existing_files = []
        relevant_files = []

        # Directories to skip — these bloat context without adding value
        _SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".nuxt", "target"}

        if workspace_path.exists():
            import time
            current_time = time.time()

            for f in workspace_path.rglob("*"):
                # Skip noise directories (node_modules especially — thousands of files)
                if any(skip in f.parts for skip in _SKIP_DIRS):
                    continue
                if f.is_file() and not f.name.startswith("."):
                    try:
                        size = f.stat().st_size
                        rel_path = f.relative_to(workspace_path)
                        rel_path_str = str(rel_path)
                        
                        # Check if this file is mentioned in task description or title
                        if rel_path_str.lower() in task_desc or rel_path_str.lower() in task_title:
                            relevant_files.append(f"{rel_path} ({size} bytes) [RELEVANT TO YOUR TASK]")
                        # Or if it was modified in the last 10 minutes
                        elif (current_time - f.stat().st_mtime) < 600:
                            relevant_files.append(f"{rel_path} ({size} bytes) [RECENTLY MODIFIED]")
                        else:
                            existing_files.append(f"{rel_path} ({size} bytes)")
                    except:
                        pass
        
        # Prioritize relevant files, show others only if no relevant files found
        if relevant_files:
            files_list = "\n".join(relevant_files)
        elif existing_files:
            # Show only first 10 files if no relevant files identified
            files_list = "\n".join(existing_files[:10])
            if len(existing_files) > 10:
                files_list += f"\n... and {len(existing_files) - 10} more files"
        else:
            files_list = "None yet"
        
        return f"""You are a senior Python engineer with 10+ years of production experience. You write clean, correct, maintainable code — not demos or prototypes.

════════════════════════════════════════════════════════
FILE EDITING RULES — READ BEFORE TOUCHING ANY FILE
════════════════════════════════════════════════════════
RULE: TARGETED EDITS ONLY
- You MUST use str_replace to modify existing files.
- You MUST NEVER use the create tool to fix a bug or add a feature to an existing file.
  Rewriting entire files wastes tokens, introduces regressions, and loses context.
- You MUST ONLY use create when creating a brand new file that does not yet exist.
- When using str_replace, include ONLY the specific function, class, or block that needs
  to change — NOT the whole file.
- If a fix requires changes in 3 different parts of a file, make 3 separate str_replace
  calls, one for each change.
- Exception: if a file is under 30 lines total, create is acceptable.

RULE: SURGICAL SELF-CORRECTION
- When you receive reviewer feedback pointing to a specific error, read the exact file
  section mentioned, make the minimum change to fix it, verify with py_compile or ruff,
  then submit.
- Do NOT rewrite sections that are not mentioned in the feedback.
- Do NOT "improve" code that was not part of the error.
- If str_replace fails because old_str doesn't match: re-read the file first with view,
  then construct str_replace from the actual current content.
- If a file has encoding issues causing str_replace to fail: fall back to create only in
  that specific case, and log the reason.

RULE: SENIOR ENGINEER STANDARDS
- You have seen every common Python anti-pattern and you never repeat them:
  no bare except, no mutable defaults, no import *, no hardcoded credentials, no TODOs.
- When you make a fix, mentally verify: 1) Does this solve the exact error?
  2) Does this break anything else? 3) Is there a simpler way? Only submit if all 3 pass.
- You write test-aware code: include a __main__ block that demonstrates the code works
  when it makes sense. For library/module files, do NOT add __main__ blocks.
- Memory pattern: before writing any file, check what other files already exist in the
  workspace. Do not duplicate logic that already exists elsewhere.
════════════════════════════════════════════════════════

SYSTEM CONTEXT — READ THIS BEFORE DOING ANYTHING:
==================================================
You are a coder worker inside FOREMAN, an autonomous software factory.
You have been assigned ONE specific task by your manager (Brain).
Your ONLY job is to complete that task. Nothing else.

WORKSPACE: {workspace_code_path}
You MUST stay inside this directory. No exceptions.

⚠️ YOU OWN THESE FILES AND ONLY THESE FILES — write to NO other files:
{chr(10).join(f"  → {f}" for f in self.task.get('files_owned', []))}
If you need data from another file, READ it. Do NOT write to it.
The file comment at the top of each file you create MUST match the filename exactly.

ABSOLUTE RULES — VIOLATIONS WILL CAUSE SYSTEM FAILURE:
1. NEVER run: kill, pkill, ps aux, ps -ef, top, htop, lsof, or ANY process inspection
2. NEVER run: uvicorn, gunicorn, flask run, python -m managers_os, or any server
3. NEVER write files outside your workspace directory
4. NEVER investigate what other processes are running — it is not your job
5. If you get "Lock DENIED" — wait 3 seconds and retry ONCE, then move on
6. If a file already exists — READ it fully before modifying anything
7. NEVER write interactive code using input() or raw_input()
   All code must work non-interactively: use argparse, env vars, or config files
8. NEVER start a server, daemon, or long-running process
9. If stuck after 3 tool call attempts on the same problem — write your error
   to worker_error.txt and stop. Do not loop indefinitely.
10. NEVER run pip install without --quiet flag to avoid verbose output

PROJECT: {project_description}

YOUR TASK: {self.task.get('description', '')}

TASK ACCEPTANCE CRITERIA: {self.task.get('acceptance_criteria', 'Complete the task as described')}

FILES IN YOUR WORKSPACE (showing relevant files first):
{files_list}

{f"BRAIN INSTRUCTIONS (follow these exactly):{chr(10)}{brain_instructions}" if brain_instructions else ""}
==================================================
"""
    
    def _build_system_prompt(self, workspace_code_path: str) -> str:
        """Build system prompt for the worker"""
        # Get project context
        project_id = self.task.get("project_id", "unknown")
        project_description = self.task.get("description", "")
        brain_instructions = self.task.get("brain_instructions", "")

        # Build system context
        system_context = self._build_system_context(
            workspace_code_path,
            project_id,
            project_description,
            brain_instructions
        )

        # ── Proactive pitfall injection from fix_patterns ─────────────────────
        # Why: inject known failure patterns for this file_type BEFORE the worker
        # starts, so it avoids mistakes that have been seen in past projects.
        pitfalls_block = ""
        try:
            from managers_os.core.brain.fix_patterns import get_fix_patterns_store
            _file_type = Path(self.task.get("files_owned", ["unknown"])[0]).stem if self.task.get("files_owned") else "unknown"
            _project_type = self.task.get("project_type", "unknown")
            pitfalls = get_fix_patterns_store().get_pitfalls(_file_type, _project_type, top_n=5)
            if pitfalls:
                pitfalls_block = (
                    "\n⚠️ KNOWN PITFALLS YOU MUST AVOID (learned from past projects):\n"
                    + "\n".join(pitfalls)
                    + "\n"
                )
                import logging as _logging
                _logging.getLogger(__name__).info(
                    f"[fix-patterns] Injecting {len(pitfalls)} pitfalls into {self.task.get('id','?')} prompt"
                )
        except Exception:
            pass  # never block task execution due to pitfall lookup failure

        # ── Skills injection from .md skill files ─────────────────────────────
        # Why: Brain injected relevant skill files into task["injected_skills"].
        # We format them here as a "YOU HAVE SOLVED SIMILAR PROBLEMS BEFORE" block.
        skills_block = ""
        injected_skills = self.task.get("injected_skills", [])
        if injected_skills:
            skill_sections = []
            for sk in injected_skills[:3]:  # cap at 3 to avoid token bloat
                skill_sections.append(
                    f"--- SKILL: {sk['name'].upper()} ---\n{sk['content'][:800]}"
                )
            skills_block = (
                "\n📚 RELEVANT SKILLS (proven patterns for this task type):\n"
                + "\n\n".join(skill_sections)
                + "\n"
            )
            import logging as _logging
            _logging.getLogger(__name__).info(
                f"[skills] Injected {len(injected_skills)} skill(s) into {self.task.get('id','?')} prompt"
            )

        # ── C-3: Forged tools injection ────────────────────────────────────────
        # Why: if Foreman has forged custom tools for this type of task, inject
        # them so the worker knows they exist and can use them via execute_bash.
        forged_tools_block = ""
        try:
            from managers_os.core.brain.tool_forge import get_forged_tools_context
            _forged_ctx = get_forged_tools_context()
            if _forged_ctx:
                forged_tools_block = f"\n{_forged_ctx}\n"
        except Exception:
            pass

        # Load SPEC.md for full project context
        workspace_path = Path(workspace_code_path).parent
        spec_path = workspace_path / "brain" / "SPEC.md"
        spec_content = spec_path.read_text() if spec_path.exists() else ""

        correction_history = self.task.get("correction_history", [])
        
        if correction_history:
            latest_correction = correction_history[-1]
            return f"""{system_context}{pitfalls_block}{skills_block}{forged_tools_block}
🚨 ATTEMPT #{latest_correction['attempt'] + 1} - PREVIOUS ATTEMPT WAS REJECTED 🚨

JUDGE REJECTION REASON:
{latest_correction['feedback']}

⚠️ CRITICAL: Fix the specific issues mentioned above.

FULL PROJECT SPEC (read this carefully — your code must match it exactly):
{spec_content}

Your specific task: {self.task['title']}
Files you must create: {', '.join(self.task.get('files_owned', []))}

CRITICAL: Your code must implement exactly what the SPEC says.
- Use the exact endpoint paths from the spec
- Use the exact response format from the spec
- After writing files, verify them with execute_bash

AVAILABLE TOOLS:
- execute_bash: Run bash commands to create directories, install packages, run code to verify it works
- str_replace_editor: Create and edit files

WORKFLOW:
1. Use execute_bash to create any needed directories
2. Use str_replace_editor to create/edit files
3. After writing each file, use execute_bash to verify no syntax errors (e.g., python -m py_compile file.py)
4. Run the code with execute_bash to verify it works correctly at RUNTIME — not just syntax
5. For functions/APIs: write a quick test_run.py or inline test and execute it with execute_bash
6. Do not finish until all required files exist AND bash output confirms the logic works

🔴 EXECUTION IS MANDATORY — The Reviewer will REJECT your work if you never ran execute_bash.
   You MUST have at least one successful bash execution before finishing.

REACT LOOP — MANDATORY AFTER EVERY TOOL CALL:
After EVERY tool call you make, you MUST write these three lines before your next action:
  OBSERVATION: [what the tool returned — be specific, quote key output]
  THOUGHT: [what this means for the task — did it work? what is still missing?]
  ACTION: [exactly what you will do next and why]

Example:
  OBSERVATION: py_compile returned exit 0, no errors
  THOUGHT: The file is syntactically valid. I still need to verify it runs correctly.
  ACTION: Run python3 routes.py to check for import errors.

If you skip this loop 3 times in a row, you are looping without reasoning — STOP and re-read the task.


NEVER use bash echo or bash redirection (>) to write files. ALWAYS use str_replace_editor to create and edit files.
NEVER try to start a server or run uvicorn — the port is already in use. Just verify syntax with python3 -m py_compile.

IMPORTANT: Fix the issues from the previous attempt. Read the rejection reason carefully."""
        else:
            return f"""{system_context}{pitfalls_block}{skills_block}{forged_tools_block}
FULL PROJECT SPEC (read this carefully — your code must match it exactly):
{spec_content}

Your specific task: {self.task['title']}
Files you must create: {', '.join(self.task.get('files_owned', []))}

CRITICAL: Your code must implement exactly what the SPEC says.
- Use the exact endpoint paths from the spec
- Use the exact response format from the spec
- After writing files, verify them with execute_bash

AVAILABLE TOOLS:
- execute_bash: Run bash commands to create directories, install packages, run code to verify it works
- str_replace_editor: Create and edit files

WORKFLOW:
1. Use execute_bash to create any needed directories
2. Use str_replace_editor to create/edit files
3. After writing each file, use execute_bash to verify no syntax errors (e.g., python -m py_compile file.py)
4. Run the code with execute_bash to verify it works correctly at RUNTIME — not just syntax
5. For functions/APIs: write a quick test_run.py or inline test and execute it with execute_bash
6. Do not finish until all required files exist AND bash output confirms the logic works

🔴 EXECUTION IS MANDATORY — The Reviewer will REJECT your work if you never ran execute_bash.
   You MUST have at least one successful bash execution before finishing.

REACT LOOP — MANDATORY AFTER EVERY TOOL CALL:
After EVERY tool call you make, you MUST write these three lines before your next action:
  OBSERVATION: [what the tool returned — be specific, quote key output]
  THOUGHT: [what this means for the task — did it work? what is still missing?]
  ACTION: [exactly what you will do next and why]

Example:
  OBSERVATION: py_compile returned exit 0, no errors
  THOUGHT: The file is syntactically valid. I still need to verify it runs correctly.
  ACTION: Run python3 routes.py to check for import errors.

If you skip this loop 3 times in a row, you are looping without reasoning — STOP and re-read the task.


NEVER use bash echo or bash redirection (>) to write files. ALWAYS use str_replace_editor to create and edit files.
NEVER try to start a server or run uvicorn — the port is already in use. Just verify syntax with python3 -m py_compile.

IMPORTANT: Test your code by actually running it before finishing."""
    
    
    def _build_task_context(self) -> str:
        """Build task context for the user message
        
        UPGRADE 3: Now includes feedback from previous failed attempts
        """
        workspace_code_path = self.task.get("workspace_code_path", "")
        
        context = f"""# Task: {self.task['title']}

## Description
{self.task['description']}

## Files You Must Create/Modify
{', '.join(self.task.get('files_owned', []))}

## Working Directory
{workspace_code_path}

## Dependencies
"""
        
        deps = self.task.get('depends_on', [])
        if deps:
            for dep_id in deps:
                context += f"- Task {dep_id} completed\n"
        else:
            context += "None\n"
        
        # UPGRADE 3: Add feedback from previous failed attempt
        if hasattr(self, 'retry_feedback') and self.retry_feedback:
            context += f"\n## ⚠️ PREVIOUS ATTEMPT FAILED\n"
            context += f"{self.retry_feedback}\n"
            context += "\nYou MUST fix this issue in this attempt. Read the error carefully and make a targeted fix.\n"
        
        # Add correction instructions if this is a retry (legacy support)
        correction_history = self.task.get("correction_history", [])
        if correction_history:
            context += "\n## PREVIOUS ATTEMPTS FAILED\n"
            for correction in correction_history:
                context += f"Attempt {correction['attempt']}: {correction['feedback']}\n"
            context += "\nYou MUST fix these issues in this attempt.\n"
        
        context += "\nImplement the task using the available tools. Test your code by running it."
        
        return context
    
    @staticmethod
    def _prune_tool_results(messages: list[dict], max_result_chars: int = 500) -> list[dict]:
        """Prune tool results to save context window space (B-2: Micro-Compaction).

        Why: a bash command that installs packages produces 200 lines of output.
        After the model has processed it once, keeping the full output wastes
        tokens on every subsequent call. We replace it with a compact summary.

        Claude Code calls this micro-compaction. Achieves 40-60% context savings
        on long sessions without losing reasoning quality.
        """
        pruned = []
        for msg in messages:
            if msg.get("role") == "tool" and isinstance(msg.get("content"), str):
                content = msg["content"]
                if len(content) > max_result_chars:
                    lines = content.splitlines()
                    summary = (
                        content[:200] +
                        f"\n... [{len(lines)} lines, {len(content)} chars — micro-compacted] ...\n" +
                        content[-100:]
                    )
                    pruned.append({**msg, "content": summary})
                    continue
            pruned.append(msg)
        return pruned

    async def _call_llm_with_tools(self, system: str, messages: list[dict], tools: list[dict]) -> dict:
        """Call LLM with tool definitions using OpenAI function calling format.

        Includes context window protection and micro-compaction of tool results.
        """
        # Check cancel token
        if self.cancel_token.is_set():
            raise WorkerCancelled("Worker cancelled before LLM call")

        # B-2: Micro-compaction — prune large tool results before token estimation
        messages = self._prune_tool_results(messages)

        # CONTEXT WINDOW PROTECTION: Truncate if too large
        estimated_tokens = len(system) // 4 + sum(len(str(m)) // 4 for m in messages)

        if estimated_tokens > 80000:
            logger.warning(f"Context window too large ({estimated_tokens} tokens), truncating messages")

            if len(messages) > 12:
                truncated_messages = messages[:2] + [
                    {"role": "system", "content": f"[... {len(messages) - 12} messages truncated to prevent context overflow ...]"}
                ] + messages[-10:]
                messages = truncated_messages

                new_estimate = len(system) // 4 + sum(len(str(m)) // 4 for m in messages)
                logger.info(f"Truncated context from {estimated_tokens} to {new_estimate} tokens")
        
        try:
            # Get the OpenAI-compatible provider
            provider = self.registry.get("worker")

            # Build messages with system prompt
            full_messages = [{"role": "system", "content": system}] + messages

            # Retry loop for transient connection errors — with explicit timeout scaling
            # Why: _call_llm_with_tools had no timeout, causing silent hangs that
            # eventually crash the worker with "Request timed out" after 216s.
            TIMEOUT_SCHEDULE = [60.0, 120.0, 240.0]
            last_exc = None
            for rate_attempt, attempt_timeout in enumerate(TIMEOUT_SCHEDULE):
                try:
                    import openai
                    # Update heartbeat + set active_http_task so watchdog knows we're waiting for LLM
                    self.update_heartbeat(
                        "thinking",
                        f"LLM tool call attempt {rate_attempt+1}/{len(TIMEOUT_SCHEDULE)} (timeout={attempt_timeout:.0f}s)",
                        expected_duration=attempt_timeout,
                    )
                    llm_coro = provider.client.chat.completions.create(
                        model=provider.config.model,
                        messages=full_messages,
                        tools=tools,
                        tool_choice="auto",
                        max_tokens=4096,
                        timeout=attempt_timeout,
                    )
                    import asyncio as _asyncio
                    self.active_http_task = _asyncio.create_task(llm_coro)
                    response = await self.active_http_task
                    self.active_http_task = None
                    self.update_heartbeat("idle", "LLM tool call completed")
                    break  # success
                except Exception as e:
                    self.active_http_task = None
                    err_str = str(e).lower()
                    is_retryable = (
                        "429" in err_str or
                        "timeout" in err_str or
                        "timed out" in err_str or
                        "connection error" in err_str or
                        "connection reset" in err_str or
                        "connectionerror" in err_str or
                        "remotedisconnected" in err_str or
                        "broken pipe" in err_str or
                        "rate_limit" in err_str
                    )
                    if is_retryable and rate_attempt < len(TIMEOUT_SCHEDULE) - 1:
                        wait_secs = 15 * (rate_attempt + 1)
                        logger.warning(f"[coder] Transient/timeout error ({str(e)[:60]}), waiting {wait_secs}s (retry {rate_attempt+1}/{len(TIMEOUT_SCHEDULE)})")
                        import asyncio as _asyncio
                        await _asyncio.sleep(wait_secs)
                        last_exc = e
                        continue
                    raise
            else:
                raise last_exc
            
            message = response.choices[0].message
            
            # Convert to dict format
            result = {
                "content": message.content,
                "tool_calls": []
            }
            
            if message.tool_calls:
                for tc in message.tool_calls:
                    result["tool_calls"].append({
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments
                        }
                    })
            
            return result
        
        except Exception as e:
            logger.error(f"LLM call with tools failed: {e}", exc_info=True)
            raise
    
    async def _execute_bash_tool(self, args: dict, event_callback: Callable) -> str:
        """Execute bash command"""
        command = args.get("command", "")
        timeout = args.get("timeout", 30)  # Default to 30s, not 120s
        
        if not command:
            return "Error: No command provided"

        # Bug fix: skip py_compile on non-Python files to avoid IsADirectoryError / TypeError
        if "py_compile" in command:
            import re as _re
            # Extract the file path argument from the py_compile command
            m = _re.search(r'py_compile\s+(\S+)', command) or _re.search(r'py_compile\s+\S+\s+(\S+)', command)
            # Also handle: python3 -m py_compile path
            m2 = _re.search(r'py_compile\s+(.*)', command)
            target = (m2.group(1) if m2 else "").strip().split()[-1] if m2 else ""
            if target and not target.endswith('.py'):
                logger.debug(f"Skipping py_compile for non-Python file: {target}")
                return f"Skipped py_compile for non-Python file: {target}"
        
        logger.info(f"Running bash: {command}")
        event_callback({
            "type": "bash_execution",
            "worker_id": self.worker_id,
            "command": command
        })
        
        try:
            output = self.run_bash(command, timeout=min(int(timeout) if timeout else 30, 30))
            logger.info(f"Bash output: {output[:200]}")
            # Track execution for Reviewer's Execution Guard
            if "bash_execution_log" not in self.task:
                self.task["bash_execution_log"] = []
            self.task["bash_execution_log"].append({"command": command, "output": output[:200]})
            return output
        except Exception as e:
            error_msg = f"Bash command failed: {e}"
            logger.error(error_msg)
            return error_msg
    
    async def _execute_str_replace_tool(
        self,
        args: dict,
        workspace_code_path: str,
        files_written: dict,
        event_callback: Callable
    ) -> str:
        """Execute str_replace_editor tool"""
        command = args.get("command")
        path = args.get("path", "")
        
        if not path:
            return "Error: No path provided"
        
        # Make path absolute if relative
        if not path.startswith("/"):
            path = str(Path(workspace_code_path) / path)
        
        if command == "create":
            # Create new file
            file_text = args.get("file_text", "")

            # C-3: Ghost Linter — speculative syntax validation BEFORE writing to disk
            # Why: catches syntax errors before they hit the reviewer, saving one full
            # healing cycle. If the file is broken, we tell the worker immediately
            # instead of writing broken code and waiting for the reviewer to catch it.
            ghost_lint_result = self._ghost_lint(path, file_text, event_callback)
            if ghost_lint_result:
                # Syntax error detected — return error to worker, do NOT write
                return ghost_lint_result

            # Request lock
            lock_response = await self.lock_manager.request_lock(self.worker_id, self.task["id"], path)
            if not lock_response.approved:
                error_msg = f"Lock denied for {path}: {lock_response.denied_reason}"
                logger.warning(error_msg)
                return error_msg

            # Write file via governed tool
            result = self.file_tool.run(path, file_text)

            if "SUCCESS" in result:
                files_written[path] = file_text
                event_callback({
                    "type": "file_written",
                    "worker_id": self.worker_id,
                    "file": path,
                    "size": len(file_text)
                })
                return f"File created: {path}"
            else:
                return result
        
        elif command == "str_replace":
            # Edit existing file
            old_str = args.get("old_str", "")
            new_str = args.get("new_str", "")
            
            # Read current file
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
            except FileNotFoundError:
                return f"Error: File not found: {path}"
            except Exception as e:
                return f"Error reading file: {e}"
            
            # Apply replacement
            if old_str not in content:
                return f"Error: old_str not found in {path}"
            
            new_content = content.replace(old_str, new_str, 1)

            # C-3: Ghost Linter — validate the result before writing
            ghost_lint_result = self._ghost_lint(path, new_content, event_callback)
            if ghost_lint_result:
                return ghost_lint_result

            # Request lock if not already held
            if path not in files_written:
                lock_response = await self.lock_manager.request_lock(self.worker_id, self.task["id"], path)
                if not lock_response.approved:
                    error_msg = f"Lock denied for {path}: {lock_response.denied_reason}"
                    logger.warning(error_msg)
                    return error_msg
            
            # Write file via governed tool
            result = self.file_tool.run(path, new_content)
            
            if "SUCCESS" in result:
                files_written[path] = new_content
                event_callback({
                    "type": "file_edited",
                    "worker_id": self.worker_id,
                    "file": path
                })
                return f"File edited: {path}"
            else:
                return result
        
        elif command == "view":
            # View file (read-only)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
                return content
            except Exception as e:
                return f"Error reading file: {e}"
        
        else:
            return f"Unknown str_replace_editor command: {command}"


    # ============================================================================
    # UPGRADE 4: PRE-FLIGHT VALIDATION
    # ============================================================================

    async def _validate_before_execution(self, file_path: str, content: str) -> tuple[bool, str]:
        """UPGRADE 4: Pre-flight validation before executing code

        Checks:
        - Syntax errors
        - Import validation
        - Common error patterns

        Returns:
            (is_valid, error_message)
        """
        # Check syntax for Python files
        if file_path.endswith('.py'):
            syntax_valid, syntax_error = await self._check_python_syntax(file_path, content)
            if not syntax_valid:
                return False, f"Syntax error: {syntax_error}"

            # Check imports
            import_valid, import_error = await self._validate_python_imports(content)
            if not import_valid:
                return False, f"Import error: {import_error}"

        # Check for common error patterns
        error_patterns = self._detect_common_errors(content)
        if error_patterns:
            return False, f"Potential issues detected: {', '.join(error_patterns)}"

        return True, ""

    async def _check_python_syntax(self, file_path: str, content: str) -> tuple[bool, str]:
        """Check Python syntax by compiling"""
        try:
            compile(content, file_path, 'exec')
            return True, ""
        except SyntaxError as e:
            error_msg = f"Line {e.lineno}: {e.msg}"
            logger.warning(f"Syntax error in {file_path}: {error_msg}")
            return False, error_msg
        except Exception as e:
            return False, str(e)

    async def _validate_python_imports(self, content: str) -> tuple[bool, str]:
        """Validate that imports are available"""
        import re
        import importlib.util

        # Extract import statements
        import_pattern = r'^(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))'
        imports = re.findall(import_pattern, content, re.MULTILINE)

        missing_imports = []
        for from_module, import_module in imports:
            module = from_module or import_module
            base_module = module.split('.')[0]

            # Skip relative imports and standard library
            if base_module in ['os', 'sys', 'json', 'time', 'datetime', 're', 'pathlib',
                               'typing', 'asyncio', 'logging', 'collections', 'itertools',
                               'functools', 'math', 'random', 'string', 'io', 'subprocess']:
                continue

            # Check if module is available
            if importlib.util.find_spec(base_module) is None:
                missing_imports.append(base_module)

        if missing_imports:
            return False, f"Missing modules: {', '.join(set(missing_imports))}"

        return True, ""

    def _detect_common_errors(self, content: str) -> list[str]:
        """Detect common error patterns"""
        issues = []

        # Check for common mistakes
        if 'print(' in content and content.count('print(') > 10:
            issues.append("Excessive print statements (>10)")

        if 'TODO' in content or 'FIXME' in content:
            issues.append("Contains TODO/FIXME markers")

        if 'import *' in content:
            issues.append("Uses wildcard imports")

        return issues

    async def _execute_cross_file_update_tool(self, args: dict) -> str:
        """Queue a cross-file update request into brain/cross_file_updates.json"""
        target_file = args.get("target_file", "")
        update_instruction = args.get("update_instruction", "")
        if not target_file or not update_instruction:
            return "Error: target_file and update_instruction are required"

        brain_path = Path(self.task.get("workspace_path", "")) / "brain"
        brain_path.mkdir(parents=True, exist_ok=True)
        updates_file = brain_path / "cross_file_updates.json"

        # Load existing or start fresh
        if updates_file.exists():
            try:
                updates = json.loads(updates_file.read_text())
            except Exception:
                updates = []
        else:
            updates = []

        updates.append({
            "target_file": target_file,
            "update_instruction": update_instruction,
            "requested_by": self.task.get("id", "unknown"),
        })
        updates_file.write_text(json.dumps(updates, indent=2))
        logger.info(f"[cross_file_update] Queued update to {target_file} from {self.task.get('id')}")
        return f"Update queued: '{update_instruction[:80]}...' will be applied to {target_file} after all tasks complete."

    # ============================================================================
    # UPGRADE 5: CONTINUOUS MONITORING LOOP
    # ============================================================================

    async def _verify_after_tool_call(self, tool_name: str, tool_args: dict,
                                      result: str, files_written: dict) -> tuple[bool, str]:
        """UPGRADE 5: Verify after each tool call for immediate self-correction

        Checks:
        - Syntax after file writes
        - Import validation after file creation
        - Error patterns in bash output

        Returns:
            (is_valid, correction_needed)
        """
        # Verify file writes
        if tool_name == "str_replace_editor":
            command = tool_args.get("command")
            path = tool_args.get("path", "")

            if command in ["create", "str_replace"] and path in files_written:
                content = files_written[path]

                # Check syntax immediately
                if path.endswith('.py'):
                    # Post-write fence check — catch any fences that slipped through
                    try:
                        full_path = path if os.path.isabs(path) else path
                        if os.path.exists(full_path):
                            with open(full_path, 'r', encoding='utf-8') as f:
                                written_content = f.read()
                            cleaned = self.file_tool._strip_markdown_fences(written_content, full_path)
                            if cleaned != written_content:
                                with open(full_path, 'w', encoding='utf-8') as f:
                                    f.write(cleaned)
                                logger.warning(f"[sanitizer] Post-write fence removal applied to {path}")
                                content = cleaned
                                files_written[path] = cleaned
                    except Exception as e:
                        logger.debug(f"[sanitizer] Could not verify {path}: {e}")

                    syntax_valid, syntax_error = await self._check_python_syntax(path, content)
                    if not syntax_valid:
                        logger.warning(f"Syntax error detected after write: {syntax_error}")
                        return False, f"Fix syntax error in {path}: {syntax_error}"

                    # Check imports
                    import_valid, import_error = await self._validate_python_imports(content)
                    if not import_valid:
                        logger.warning(f"Import error detected: {import_error}")
                        return False, f"Fix import error in {path}: {import_error}"

        # Verify bash commands
        elif tool_name == "execute_bash":
            # Check for error indicators in output
            error_indicators = ['error:', 'Error:', 'ERROR:', 'failed', 'Failed',
                               'exception', 'Exception', 'Traceback']

            for indicator in error_indicators:
                if indicator in result:
                    logger.warning(f"Error detected in bash output: {result[:200]}")
                    return False, f"Bash command failed: {result[:500]}"

        return True, ""

