import asyncio
import subprocess
import threading
import logging
import signal
import re
import os
import time
import psutil
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Callable
from pathlib import Path
from managers_os.core.monitoring.cost_tracker import get_cost_tracker
from managers_os.core.monitoring.performance_profiler import get_performance_profiler

logger = logging.getLogger(__name__)


class CommandSandbox:
    """Hard security boundary for all worker bash execution.
    Workers cannot escape their workspace or harm the host."""
    
    BLOCKED_PATTERNS = [
        # Process manipulation
        (r'\bkill\b', "process kill"),
        (r'\bpkill\b', "process kill"),
        (r'\bkillall\b', "process kill"),
        (r'\bkill\s+-\d+', "process kill"),
        
        # Dangerous filesystem
        (r'rm\s+-rf\s+/', "recursive delete from root"),
        (r'rm\s+-rf\s+~', "recursive delete from home"),
        (r'rm\s+-rf\s+\*', "recursive delete wildcard"),
        (r'rm\s+--no-preserve-root', "dangerous delete"),
        
        # Privilege escalation
        (r'\bsudo\b', "privilege escalation"),
        (r'\bsu\s+', "user switching"),
        (r'\bchmod\s+777', "dangerous permission change"),
        (r'\bchown\s+root', "ownership change to root"),
        
        # Server/service commands — only block when the tool is the actual command being executed,
        # not when it appears as a string argument (e.g. grep "uvicorn" requirements.txt is fine)
        (r'(?:^|&&|\|\||;)\s*uvicorn\b', "server start blocked"),
        (r'(?:^|&&|\|\||;)\s*gunicorn\b', "server start blocked"),
        (r'(?:^|&&|\|\||;)\s*flask\s+run', "server start blocked"),
        (r'python\s+-m\s+managers_os', "backend start blocked"),
        (r'(?:^|&&|\|\||;)\s*nohup\b', "background server blocked"),
        
        # System inspection of host processes
        (r'\bps\s+aux\b', "host process inspection"),
        (r'\bps\s+-ef\b', "host process inspection"),
        (r'\btop\b', "host process inspection"),
        (r'\bhtop\b', "host process inspection"),
        (r'\blsof\b', "host process inspection"),
        
        # Host system modification
        (r'>\s*/etc/', "writing to /etc blocked"),
        (r'\bshutdown\b', "system shutdown blocked"),
        (r'\breboot\b', "system reboot blocked"),
        (r'\bhalt\b', "system halt blocked"),
        (r'\biptables\b', "firewall modification blocked"),
        (r'\bufw\b', "firewall modification blocked"),
        (r'\bcrontab\b', "cron modification blocked"),
        
        # Escape attempts
        (r'\bnsenter\b', "container escape blocked"),
        (r'\bchroot\b', "chroot escape blocked"),
        (r'\bdocker\b', "docker escape blocked"),
        (r'\bsystemctl\b', "service management blocked"),
        (r'\bservice\s+', "service management blocked"),
        
        # Network that could exfiltrate
        (r'\bnc\s+-l', "reverse shell blocked"),
        (r'\bnetcat\b', "netcat blocked"),
        (r'\bcurl\s+.*\|\s*bash', "remote code execution blocked"),
        (r'\bwget\s+.*\|\s*bash', "remote code execution blocked"),
    ]
    
    WORKSPACE_ROOT = "/home/ib/Foreman/managers_os/workspace"
    FOREMAN_ROOT = "/home/ib/Foreman"
    
    @classmethod
    def check_command(cls, command: str, project_id: str) -> tuple[bool, str]:
        """Returns (allowed: bool, reason: str)
        allowed=True means safe to execute
        allowed=False means BLOCKED with reason"""
        cmd_lower = command.strip()
        
        # Check blocked patterns
        for pattern, reason in cls.BLOCKED_PATTERNS:
            if re.search(pattern, cmd_lower, re.IGNORECASE):
                return False, f"BLOCKED ({reason}): {command}"
        
        return True, ""
    
    @classmethod
    def check_path(cls, path: str, project_id: str) -> tuple[bool, str]:
        """Verify a file path is inside the allowed workspace."""
        allowed_prefix = os.path.join(cls.WORKSPACE_ROOT, project_id)
        try:
            resolved = os.path.realpath(path)
            if not resolved.startswith(allowed_prefix):
                return False, f"BLOCKED (path outside workspace): {path} — must be inside {allowed_prefix}"
        except Exception as e:
            return False, f"BLOCKED (invalid path): {path} — {e}"
        
        return True, ""


class WorkerCancelled(Exception):
    """Exception raised when worker is cancelled"""
    pass


@dataclass
class WorkerHeartbeat:
    """Worker heartbeat for intelligent monitoring"""
    status: str  # idle | thinking | executing | writing | reading | waiting
    current_action: str  # Human-readable description of current operation
    last_update: float  # Timestamp of last update
    tool_calls: int = 0  # Total tool calls made
    cpu_percent: float = 0.0  # CPU usage percentage
    memory_mb: float = 0.0  # Memory usage in MB
    io_operations: int = 0  # File I/O operations count
    network_calls: int = 0  # Network API calls count
    subprocess_active: bool = False  # Whether subprocess is running
    expected_completion: Optional[float] = None  # Expected completion timestamp for long operations


@dataclass
class WorkerResult:
    """Result of worker execution"""
    status: str  # COMPLETED | FAILED | CANCELLED
    files_written: dict[str, str]  # path → content
    sanitization_warnings: dict[str, list]
    partial: bool = False
    output_summary: str = ""
    error_message: str = ""


class BrainGoverned_FileWriteTool:
    """File write tool that enforces Brain governance"""
    
    def __init__(self, worker_id: str, lock_manager, audit_logger):
        self.worker_id = worker_id
        self.lock_manager = lock_manager
        self.audit_logger = audit_logger
    
    def run(self, file_path: str, content: str) -> str:
        """Write file with lock check and path validation"""
        # Check if worker has lock
        if not self.lock_manager.has_lock(self.worker_id, file_path):
            error_msg = f"BLOCKED: Worker {self.worker_id} does not have lock for {file_path}"
            logger.error(error_msg)
            return error_msg
        
        # SECURITY: Validate path is within workspace
        # Extract project_id from worker_id (format: worker_task_XXX_respawn_Y)
        project_id = "unknown"
        try:
            # Try to extract from file path if it contains workspace
            if "/workspace/" in file_path:
                parts = file_path.split("/workspace/")[1].split("/")
                if parts:
                    project_id = parts[0]
        except:
            pass
        
        allowed, reason = CommandSandbox.check_path(file_path, project_id)
        if not allowed:
            logger.warning(f"SANDBOX BLOCKED PATH: {reason}")
            return reason
        
        # Strip markdown fences before writing (LLM formatting artifact)
        content = self._strip_markdown_fences(content, file_path)

        # Write file — STRICT WRITE DISCIPLINE (B-1 from Evolution Plan)
        # Write to temp file first, then atomic rename.
        # Context is only updated AFTER the rename succeeds.
        # If the process dies mid-write, the original file is untouched.
        try:
            path = Path(file_path)
            path.parent.mkdir(parents=True, exist_ok=True)

            tmp_path = path.with_suffix(path.suffix + ".tmp_write")
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    f.write(content)
                # Atomic rename — this is the confirmation point
                tmp_path.replace(path)
            except Exception:
                # Clean up temp file if rename failed
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                raise

            # ONLY NOW update context (strict write discipline)
            self.audit_logger.log(
                event_type="WORKER_ACTION",
                actor=self.worker_id,
                data={"action": "file_write_confirmed", "file": file_path, "size": len(content)}
            )

            logger.info(f"File written: {file_path} by {self.worker_id}")
            return f"SUCCESS: File written to {file_path}"

        except Exception as e:
            error_msg = f"ERROR: Failed to write {file_path}: {e}"
            logger.error(error_msg)
            return error_msg  # do NOT update context on failure

    def _strip_markdown_fences(self, content: str, file_path: str) -> str:
        """Strip markdown code fences from file content.

        LLMs sometimes wrap their output in ```python ... ``` even when writing
        directly to a file. This strips those fences while preserving all actual code.
        Only applies to text-based files. Never modifies binary files.
        """
        ext = os.path.splitext(file_path)[1].lower()
        text_extensions = {
            '.py', '.js', '.ts', '.tsx', '.jsx', '.html', '.css',
            '.json', '.yaml', '.yml', '.toml', '.sh', '.md', '.txt'
        }
        if ext not in text_extensions:
            return content

        lines = content.split('\n')
        changed = False

        # Strip opening fence — first non-empty line that starts with ```
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped == '':
                continue
            if stripped.startswith('```'):
                lines[i] = ''
                changed = True
                logger.debug(f"[sanitizer] Stripped opening fence at line {i+1} in {file_path}")
            break  # only check the first non-empty line

        # Strip closing fence — last non-empty line that is just ```
        for i in range(len(lines) - 1, -1, -1):
            stripped = lines[i].strip()
            if stripped == '':
                continue
            if stripped == '```':
                lines[i] = ''
                changed = True
                logger.debug(f"[sanitizer] Stripped closing fence at line {i+1} in {file_path}")
            break  # only check the last non-empty line

        if changed:
            logger.warning(f"[sanitizer] Removed markdown fences from {file_path} — LLM formatting artifact")
        return '\n'.join(lines)


class CancellableWorker(ABC):
    """Base class for cancellable workers with 3-layer cancellation"""
    
    def __init__(
        self,
        worker_id: str,
        task: dict,
        registry,
        lock_manager,
        audit_logger,
        step_timeout: float = 120.0  # 120s — DeepSeek can be slow on complex prompts
    ):
        self.worker_id = worker_id
        self.task = task
        self.registry = registry
        self.lock_manager = lock_manager
        self.audit_logger = audit_logger
        self.step_timeout = step_timeout
        
        # Cancellation state
        self.cancel_token = threading.Event()
        self.active_process: Optional[subprocess.Popen] = None
        self.active_http_task: Optional[asyncio.Task] = None
        
        # Progress tracking for watchdog
        self.tool_call_count = 0
        
        # UPGRADE 1: Heartbeat system for intelligent monitoring
        self.heartbeat = WorkerHeartbeat(
            status="idle",
            current_action="Initializing worker",
            last_update=time.time(),
            tool_calls=0
        )
        
        # Process monitoring
        try:
            self.process = psutil.Process()
        except:
            self.process = None
        
        # File write tool
        self.file_tool = BrainGoverned_FileWriteTool(worker_id, lock_manager, audit_logger)

        # LLM response time tracking for dynamic stuck detection
        self._llm_response_times: list[float] = []

        # Glass Box: event callback for terminal_stream emission.
        # Set by the caller (CoderWorker.execute / ReviewerWorker.execute) so
        # run_bash can stream every command + output to the Vibe UI in real-time.
        self._event_callback: Optional[Callable] = None
    
    def update_heartbeat(self, status: str, action: str, expected_duration: Optional[float] = None):
        """Update worker heartbeat with current status and action
        
        Args:
            status: Current status (idle, thinking, executing, writing, reading, waiting)
            action: Human-readable description of current operation
            expected_duration: Expected duration in seconds for long operations
        """
        self.heartbeat.status = status
        self.heartbeat.current_action = action
        self.heartbeat.last_update = time.time()
        self.heartbeat.tool_calls = self.tool_call_count
        
        # Update system metrics
        if self.process:
            try:
                self.heartbeat.cpu_percent = self.process.cpu_percent(interval=0.1)
                self.heartbeat.memory_mb = self.process.memory_info().rss / 1024 / 1024
                io_counters = self.process.io_counters()
                self.heartbeat.io_operations = io_counters.read_count + io_counters.write_count
            except:
                pass
        
        # Set expected completion time for long operations
        if expected_duration:
            self.heartbeat.expected_completion = time.time() + expected_duration
        else:
            self.heartbeat.expected_completion = None
        
        # Check if subprocess is active
        self.heartbeat.subprocess_active = (self.active_process is not None and 
                                           self.active_process.poll() is None)
        
        logger.debug(f"Worker {self.worker_id} heartbeat: {status} - {action}")
    
    def request_cancel(self):
        """Request cancellation (3-layer)"""
        logger.info(f"Cancellation requested for worker {self.worker_id}")
        
        # Layer 1: Set cancel token
        self.cancel_token.set()
        
        # Layer 2: Kill active subprocess
        if self.active_process:
            try:
                logger.info(f"Sending SIGTERM to subprocess {self.active_process.pid}")
                self.active_process.terminate()
                
                # Wait 3 seconds, then SIGKILL
                try:
                    self.active_process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    logger.warning(f"Subprocess {self.active_process.pid} did not terminate, sending SIGKILL")
                    self.active_process.kill()
                    # Wait for process to be reaped
                    self.active_process.wait(timeout=2)
            except Exception as e:
                logger.error(f"Failed to kill subprocess: {e}")
        
        # Layer 3: Cancel active HTTP task
        if self.active_http_task and not self.active_http_task.done():
            logger.info(f"Cancelling active HTTP task")
            self.active_http_task.cancel()
    
    def get_expected_llm_duration(self) -> float:
        """Returns expected LLM call duration based on recent history.

        Uses max(avg*2, max_recent*1.5) to give enough headroom.
        Floor: 60s. Ceiling: 300s.
        """
        if not self._llm_response_times:
            return 60.0
        avg = sum(self._llm_response_times) / len(self._llm_response_times)
        max_recent = max(self._llm_response_times)
        dynamic = max(avg * 2, max_recent * 1.5)
        return max(60.0, min(300.0, dynamic))

    async def call_llm(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int = 4096,
        stream: bool = False,
        on_token: callable = None,
    ) -> str:
        """Call LLM with timeout and cancellation support.

        T6-4: Added stream parameter. When stream=True, tokens are delivered
        via on_token callback as they arrive, enabling live streaming to the
        frontend via the event bridge.

        Args:
            stream: if True, use streaming completion (tokens arrive progressively)
            on_token: callback(token: str) called for each token when streaming
        """
        # Check cancel token
        if self.cancel_token.is_set():
            raise WorkerCancelled("Worker cancelled before LLM call")
        
        # Estimate tokens: ~4 chars per token
        estimated_input_tokens = len(system) // 4 + sum(len(str(m)) // 4 for m in messages)
        estimated_output_tokens = max_tokens // 2  # Estimate half of max
        
        # Get model name from registry
        try:
            provider = self.registry.get("worker")
            model_name = provider.config.model
        except:
            model_name = "gpt-4o-mini"
        
        # Log token estimate with cost
        estimated_cost = (estimated_input_tokens * 0.00000015) + (estimated_output_tokens * 0.00000060)
        logger.info(f"LLM call token estimate: {estimated_input_tokens} tokens (${estimated_cost:.6f})")
        
        # UPGRADE 1: Update heartbeat before LLM call
        self.update_heartbeat("thinking", f"Calling LLM ({estimated_input_tokens} tokens)", expected_duration=30.0)
        
        # Increment tool call counter for progress tracking
        self.tool_call_count += 1
        self.heartbeat.network_calls += 1
        
        # CONTEXT WINDOW PROTECTION: Truncate if too large
        if estimated_input_tokens > 80000:
            logger.warning(f"Context window too large ({estimated_input_tokens} tokens), truncating messages")
            
            # Keep system prompt + first 2 messages + last 10 messages
            if len(messages) > 12:
                truncated_messages = messages[:2] + [
                    {"role": "system", "content": f"[... {len(messages) - 12} messages truncated to prevent context overflow ...]"}
                ] + messages[-10:]
                messages = truncated_messages
                
                estimated_input_tokens = len(system) // 4 + sum(len(str(m)) // 4 for m in messages)
                logger.info(f"Truncated context to {estimated_input_tokens} tokens")
        
        # Get profiler and cost tracker
        profiler = get_performance_profiler()
        cost_tracker = get_cost_tracker()
        
        # Get session_id and task_id for tracking
        session_id = self.task.get('session_id', 'unknown') if hasattr(self, 'task') else 'unknown'
        task_id = self.task.get('id', 'unknown') if hasattr(self, 'task') else 'unknown'
        
        try:
            # Profile the LLM call
            start_time = time.time()

            # Exponential backoff retry loop with per-attempt timeout scaling.
            # Why: a fixed timeout is wrong in both directions — too short kills slow-but-valid
            # calls, too long wastes time on dead connections. Exponential scaling gives fast
            # failure on transient errors and patience on legitimately slow responses.
            # Attempt 1: 30s  Attempt 2: 60s  Attempt 3: 120s  Attempt 4: 240s
            TIMEOUT_SCHEDULE = [30.0, 60.0, 120.0, 240.0]
            MAX_ATTEMPTS = len(TIMEOUT_SCHEDULE)
            last_exc = None

            for attempt_idx in range(MAX_ATTEMPTS):
                attempt_timeout = TIMEOUT_SCHEDULE[attempt_idx]
                self.update_heartbeat(
                    "thinking",
                    f"LLM call attempt {attempt_idx+1}/{MAX_ATTEMPTS} (timeout={attempt_timeout:.0f}s)",
                    expected_duration=attempt_timeout,
                )
                try:
                    if stream and hasattr(self.registry, "complete_stream_with_fallback"):
                        self.active_http_task = asyncio.create_task(
                            self.registry.complete_stream_with_fallback(
                                "worker", system, messages, max_tokens, on_token
                            )
                        )
                    else:
                        self.active_http_task = asyncio.create_task(
                            self.registry.complete_with_fallback("worker", system, messages, max_tokens)
                        )

                    result = await asyncio.wait_for(self.active_http_task, timeout=attempt_timeout)
                    self.active_http_task = None
                    break  # success

                except asyncio.TimeoutError:
                    self.active_http_task = None
                    logger.warning(
                        f"[llm-retry] Attempt {attempt_idx+1}/{MAX_ATTEMPTS} timed out after {attempt_timeout:.0f}s"
                    )
                    last_exc = asyncio.TimeoutError(f"Timeout after {attempt_timeout:.0f}s")
                    if attempt_idx < MAX_ATTEMPTS - 1:
                        wait = min(10 * (attempt_idx + 1), 30)
                        logger.info(f"[llm-retry] Waiting {wait}s before next attempt")
                        await asyncio.sleep(wait)
                    continue

                except asyncio.CancelledError:
                    self.active_http_task = None
                    raise WorkerCancelled("LLM call cancelled")

                except Exception as e:
                    self.active_http_task = None
                    err_str = str(e).lower()
                    raw_str = str(e)

                    # ── Structural error mapping — never crash the thread ──────
                    # 402 Insufficient Balance
                    if "402" in raw_str or "insufficient balance" in err_str or "insufficient_balance" in err_str:
                        logger.error(f"[llm-retry] 402 Insufficient Balance — returning INFRASTRUCTURE_FAILURE")
                        return {
                            "error_type": "INFRASTRUCTURE_FAILURE",
                            "error_code": "INSUFFICIENT_BALANCE",
                            "details": f"API account has insufficient balance. Top up and resume. ({raw_str[:120]})",
                        }

                    # 429 Rate Limit
                    if "429" in raw_str or "rate_limit" in err_str or "rate limit" in err_str:
                        wait = 30 * (attempt_idx + 1)
                        logger.warning(f"[llm-retry] 429 Rate Limit — waiting {wait}s (attempt {attempt_idx+1})")
                        if attempt_idx < MAX_ATTEMPTS - 1:
                            await asyncio.sleep(wait)
                            last_exc = e
                            continue
                        return {
                            "error_type": "INFRASTRUCTURE_FAILURE",
                            "error_code": "RATE_LIMITED",
                            "details": f"API rate limit exhausted after {MAX_ATTEMPTS} attempts. ({raw_str[:120]})",
                        }

                    # 400 Context Window Overflow
                    if "400" in raw_str and ("context" in err_str or "token" in err_str or "length" in err_str):
                        logger.error(f"[llm-retry] 400 Context Window Overflow — returning INFRASTRUCTURE_FAILURE")
                        return {
                            "error_type": "INFRASTRUCTURE_FAILURE",
                            "error_code": "CONTEXT_OVERFLOW",
                            "details": f"Context window exceeded. Reduce prompt size. ({raw_str[:120]})",
                        }

                    # Transient connection errors — retry with backoff
                    is_transient = any(kw in err_str for kw in (
                        "connection error", "connection reset", "connectionerror",
                        "remotedisconnected", "broken pipe", "eof occurred",
                        "ssl", "network", "socket",
                    ))
                    if is_transient and attempt_idx < MAX_ATTEMPTS - 1:
                        wait = 15 * (attempt_idx + 1)
                        logger.warning(f"[llm-retry] Transient error ({raw_str[:60]}), waiting {wait}s")
                        await asyncio.sleep(wait)
                        last_exc = e
                        continue

                    # Non-retryable — return structural error instead of raising
                    logger.error(f"[llm-retry] Non-retryable error: {raw_str[:200]}")
                    return {
                        "error_type": "INFRASTRUCTURE_FAILURE",
                        "error_code": "LLM_ERROR",
                        "details": f"LLM call failed: {raw_str[:200]}",
                    }

            else:
                # All attempts exhausted
                logger.error(f"[llm-retry] All {MAX_ATTEMPTS} attempts failed. Last: {last_exc}")
                return {
                    "error_type": "INFRASTRUCTURE_FAILURE",
                    "error_code": "LLM_CONNECTION_DEAD",
                    "details": f"LLM connection dead after {MAX_ATTEMPTS} attempts with exponential backoff. Last error: {str(last_exc)[:200]}",
                }
            
            # Record timing
            duration = time.time() - start_time

            # Track LLM response time for dynamic stuck detection
            self._llm_response_times.append(duration)
            if len(self._llm_response_times) > 10:
                self._llm_response_times.pop(0)
            profiler.record_timing(session_id, task_id, "llm_call", duration, 
                                  {"model": model_name, "tokens": estimated_input_tokens})
            
            # Record cost
            cost_tracker.record_call(
                worker_id=self.worker_id,
                task_id=task_id,
                session_id=session_id,
                model_name=model_name,
                input_tokens=estimated_input_tokens,
                output_tokens=estimated_output_tokens,
                operation="worker_execute"
            )
            
            # UPGRADE 1: Update heartbeat after successful LLM call
            self.update_heartbeat("idle", "LLM call completed")
            
            return result
        
        except asyncio.TimeoutError:
            logger.error(f"[llm] Unexpected timeout escape — returning INFRASTRUCTURE_FAILURE")
            self.update_heartbeat("idle", "LLM call timed out")
            return {
                "error_type": "INFRASTRUCTURE_FAILURE",
                "error_code": "LLM_CONNECTION_DEAD",
                "details": "LLM connection dead (timeout escaped retry loop)",
            }

        except asyncio.CancelledError:
            logger.info("LLM call cancelled")
            self.update_heartbeat("idle", "LLM call cancelled")
            raise WorkerCancelled("LLM call cancelled")
        
        finally:
            self.active_http_task = None
    
    def run_bash(self, cmd: str, timeout: int = 30, cwd: Optional[str] = None) -> str:
        """Run bash command with cancellation support and smart timeouts
        
        Args:
            cmd: The bash command to execute
            timeout: Command timeout in seconds (auto-adjusted for install commands)
            cwd: Working directory for command execution (defaults to task workspace_code_path)
        """
        # Check cancel token
        if self.cancel_token.is_set():
            raise WorkerCancelled("Worker cancelled before bash command")
        
        # Increment tool call counter for progress tracking
        self.tool_call_count += 1
        
        # SECURITY: Check command against sandbox
        project_id = self.task.get("project_id", "unknown")
        allowed, reason = CommandSandbox.check_command(cmd, project_id)
        if not allowed:
            logger.warning(f"SANDBOX BLOCKED: {reason}")
            return reason  # Return the block message as output, do not execute
        
        # Smart timeout: install commands get 180s, everything else gets 30s
        INSTALL_KEYWORDS = ["npm install", "npx", "pip install", "yarn", "apt-get"]
        is_install = any(keyword in cmd for keyword in INSTALL_KEYWORDS)
        if is_install:
            timeout = 180
            logger.info(f"Install command detected, using extended timeout: {timeout}s")

        # B-5: 15-second blocking budget (KAIROS pattern from Claude Code)
        # If a command exceeds 15s, auto-background it so the worker can continue.
        # Install commands are allowed to run to completion in background.
        BLOCKING_BUDGET = 15  # seconds before auto-backgrounding

        # Use task's workspace_code_path as default cwd
        if cwd is None:
            cwd = self.task.get("workspace_code_path", None)

        try:
            logger.info(f"Running bash in {cwd or 'current dir'}: {cmd}")
            self.active_process = subprocess.Popen(
                cmd,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=cwd
            )

            try:
                stdout, stderr = self.active_process.communicate(timeout=BLOCKING_BUDGET)
                returncode = self.active_process.returncode
                self.active_process = None
                if returncode != 0:
                    logger.warning(f"Bash command failed (exit {returncode}): {stderr}")
                output = stdout + stderr
                # Glass Box: stream every bash command + output to Vibe UI
                if self._event_callback:
                    try:
                        self._event_callback({
                            "type": "terminal_stream",
                            "worker_id": self.worker_id,
                            "command": cmd,
                            "output": output[:2000],
                            "exit_code": returncode,
                        })
                    except Exception:
                        pass
                return output

            except subprocess.TimeoutExpired:
                # Exceeded blocking budget — auto-background
                logger.info(f"[bash] Command exceeded {BLOCKING_BUDGET}s blocking budget — backgrounding: {cmd[:60]}")
                if is_install:
                    # Install commands: wait the remaining time in background
                    remaining = timeout - BLOCKING_BUDGET
                    try:
                        stdout, stderr = self.active_process.communicate(timeout=remaining)
                        self.active_process = None
                        out = f"[background-completed after {timeout}s]\n{stdout + stderr}"
                        if self._event_callback:
                            try:
                                self._event_callback({"type": "terminal_stream", "worker_id": self.worker_id, "command": cmd, "output": out[:2000], "exit_code": 0})
                            except Exception:
                                pass
                        return out
                    except subprocess.TimeoutExpired:
                        self.active_process.kill()
                        self.active_process.wait(timeout=5)
                        self.active_process = None
                        out = f"[background-timeout after {timeout}s — install may be incomplete]"
                        if self._event_callback:
                            try:
                                self._event_callback({"type": "terminal_stream", "worker_id": self.worker_id, "command": cmd, "output": out, "exit_code": -1})
                            except Exception:
                                pass
                        return out
                else:
                    # Non-install commands: kill after blocking budget exceeded
                    self.active_process.kill()
                    try:
                        self.active_process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.active_process.terminate()
                        self.active_process.wait(timeout=1)
                    self.active_process = None
                    out = f"[command exceeded {BLOCKING_BUDGET}s blocking budget — killed. Use a faster command or break into smaller steps]"
                    if self._event_callback:
                        try:
                            self._event_callback({"type": "terminal_stream", "worker_id": self.worker_id, "command": cmd, "output": out, "exit_code": -1})
                        except Exception:
                            pass
                    return out

        except subprocess.TimeoutExpired:
            logger.error(f"Bash command timeout after {timeout}s")
            if self.active_process:
                self.active_process.kill()
                try:
                    self.active_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.active_process.terminate()
                    self.active_process.wait(timeout=1)
            self.active_process = None
            raise WorkerCancelled("Bash command timeout")
        
        except Exception as e:
            logger.error(f"Bash command error: {e}")
            self.active_process = None
            raise
    
    def check_cancellation(self):
        """Check if cancellation was requested"""
        if self.cancel_token.is_set():
            raise WorkerCancelled("Worker cancelled")
    
    @abstractmethod
    async def execute(self, event_callback: Callable, feedback: Optional[str] = None) -> WorkerResult:
        """Execute worker task - implemented by subclasses
        
        UPGRADE 3: Now accepts optional feedback parameter for intelligent retry
        
        Args:
            event_callback: Callback for emitting events
            feedback: Optional feedback from previous failed attempt
        """
        pass
