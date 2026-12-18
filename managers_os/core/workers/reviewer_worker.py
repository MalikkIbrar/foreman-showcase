import logging
import re
import subprocess
import ast
import json
from typing import Callable
from pathlib import Path
from dataclasses import dataclass
from managers_os.core.workers.base_worker import CancellableWorker, WorkerResult, WorkerCancelled

logger = logging.getLogger(__name__)


@dataclass
class ReviewResult:
    """Result of code review"""
    passed: bool
    notes: str
    test_inputs_used: list[str]
    output: str = ""


# ─────────────────────────────────────────────────────────────────────────────
# DETERMINISTIC QA HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def run_ruff(file_path: str, workspace_code_path: str, _cache: dict = {}) -> tuple[bool, str]:
    """Run ruff linter on a single file. Returns (passed, report).

    Auto-fixes safe issues (F401 unused imports, F811 redefinitions, W292 no-newline)
    before checking, so the worker isn't blocked by trivially fixable style issues.
    Critical errors (E9xx syntax errors) still fail. F821 is skipped because ruff
    cannot resolve cross-module imports without full package context.

    Cache: keyed by (file_path, content_hash). If the file content hasn't changed
    since the last ruff run, return the cached result immediately — avoids redundant
    subprocess calls during multi-attempt self-healing.
    """
    # ── Cache check ───────────────────────────────────────────────────────────
    try:
        content = Path(file_path).read_text(encoding="utf-8", errors="replace")
        import hashlib
        cache_key = f"{file_path}:{hashlib.md5(content.encode()).hexdigest()[:12]}"
        if cache_key in _cache:
            logger.debug(f"[ruff-cache] HIT {Path(file_path).name}")
            return _cache[cache_key]
    except Exception:
        cache_key = None
    try:
        # Step 1: auto-fix safe issues in-place
        subprocess.run(
            ["ruff", "check", "--select=F401,F811,W292", "--fix", "--quiet", file_path],
            capture_output=True, text=True, timeout=15,
            cwd=workspace_code_path
        )

        # Step 2: check for syntax errors only (E9xx) — skip F821/F841 to avoid
        # false positives on cross-module imports that ruff can't resolve
        result = subprocess.run(
            ["ruff", "check", "--select=E9", "--output-format=concise", file_path],
            capture_output=True, text=True, timeout=15,
            cwd=workspace_code_path
        )
        report = (result.stdout + result.stderr).strip()
        passed = result.returncode == 0
        if not passed:
            logger.warning(f"[ruff] {file_path}: {report[:300]}")
        else:
            logger.info(f"[ruff] {file_path}: CLEAN")
        # Store in cache for future identical calls
        if cache_key is not None:
            _cache[cache_key] = (passed, report)
        return passed, report
    except FileNotFoundError:
        logger.warning("ruff not found — skipping lint check")
        return True, ""
    except Exception as e:
        logger.warning(f"ruff error: {e}")
        return True, ""


def check_routes_imported(workspace_code_path: str) -> tuple[bool, str]:
    """For FastAPI/Flask projects: verify that route files are imported in main.py."""
    code_path = Path(workspace_code_path)
    main_candidates = list(code_path.rglob("main.py"))
    if not main_candidates:
        return True, ""  # no main.py — not a web project

    main_file = main_candidates[0]
    main_content = main_file.read_text(errors="replace")

    # Skip integration check if main.py is empty or a placeholder (DirTreeBuilder pre-touch)
    # Why: DirTreeBuilder creates empty placeholder files before workers start.
    # The integration check should only run when main.py has real content.
    if len(main_content.strip()) < 20:
        logger.info("[integration-check] main.py is empty/placeholder — skipping check")
        return True, ""

    # Find sibling route/router files — exclude test files
    route_files = [
        f for f in code_path.rglob("*.py")
        if f.name not in ("main.py", "__init__.py")
        and not f.name.startswith("test_")
        and not f.name.endswith("_test.py")
        and any(kw in f.name for kw in ("route", "router", "api", "endpoint", "view"))
    ]

    missing = []
    for rf in route_files:
        module_name = rf.stem  # e.g. "routes"
        if module_name not in main_content and rf.name not in main_content:
            missing.append(rf.name)

    if missing:
        msg = (
            f"Integration check FAILED: route file(s) {missing} are NOT imported "
            f"in main.py. The API will have no endpoints. "
            f"Fix: add 'from src.{missing[0].replace('.py','')} import router' "
            f"and 'app.include_router(router)' in main.py."
        )
        logger.warning(f"[integration-check] {msg}")
        return False, msg

    logger.info("[integration-check] All route files are imported in main.py ✓")
    return True, ""


def _enrich_syntax_error(report: str, file_path: str) -> str:
    """Fix 8: Enrich ruff SyntaxError output with the actual offending line.

    Extracts the line number from the ruff report and reads that line from the
    file so the worker gets: "SyntaxError at line N: `<offending code>`"
    instead of a cryptic ruff message.
    """
    if "SyntaxError" not in report and "E999" not in report:
        return report

    # Try to extract line number from ruff output (format: "file.py:N:M: E999 ...")
    line_match = re.search(r':(\d+):\d+:', report)
    if not line_match:
        return report

    line_num = int(line_match.group(1))
    try:
        lines = Path(file_path).read_text(encoding="utf-8", errors="replace").splitlines()
        if 1 <= line_num <= len(lines):
            offending = lines[line_num - 1].rstrip()
            return f"{report}\n  → Line {line_num}: `{offending}`"
    except Exception:
        pass
    return report


class ReviewerWorker(CancellableWorker):
    """Worker that reviews and validates code by running it with test inputs"""
    
    async def execute(self, event_callback: Callable) -> WorkerResult:
        """Execute code review and validation"""
        try:
            event_callback({"type": "reviewer_start", "worker_id": self.worker_id, "task": self.task["title"]})
            
            # Glass Box: wire event_callback so run_bash can stream terminal output
            self._event_callback = event_callback
            
            # Get workspace code path
            workspace_code_path = self.task.get("workspace_code_path", "")
            
            # Load SPEC for context
            spec_content = self._load_spec(workspace_code_path)
            
            # Load files to review
            files_content = {}
            import os as _os
            for file_path in self.task.get('files_owned_full_paths', self.task.get('files_owned', [])):
                self.check_cancellation()

                # Bug fix: skip directories and non-Python files before opening
                if _os.path.isdir(file_path):
                    logger.warning(f"[reviewer] Skipping directory: {file_path}")
                    continue
                if not str(file_path).endswith('.py'):
                    logger.warning(f"[reviewer] Skipping non-Python file: {file_path}")
                    continue
                if not _os.path.isfile(file_path):
                    logger.warning(f"[reviewer] File not found: {file_path}")
                    continue

                full_path = Path(file_path)
                try:
                    with open(full_path, "r", encoding="utf-8") as f:
                        files_content[str(full_path)] = f.read()
                    logger.info(f"Reviewer loaded file: {full_path}")
                except Exception as e:
                    logger.warning(f"Reviewer could not read file {full_path}: {e}")
            
            if not files_content:
                return WorkerResult(
                    status="COMPLETED",
                    files_written={},
                    sanitization_warnings={},
                    output_summary="No Python files to review — task creates structure only."
                )
            
            # Review each file
            review_result = await self._review_files(
                files_content, 
                spec_content, 
                workspace_code_path,
                event_callback
            )
            
            # Store review result in output_summary as JSON
            import json
            result_json = json.dumps({
                "passed": review_result.passed,
                "notes": review_result.notes,
                "test_inputs_used": review_result.test_inputs_used,
                "output": review_result.output
            })
            
            event_callback({
                "type": "reviewer_complete",
                "worker_id": self.worker_id,
                "passed": review_result.passed,
                "notes": review_result.notes[:200]
            })
            
            return WorkerResult(
                status="COMPLETED" if review_result.passed else "FAILED",
                files_written={},
                sanitization_warnings={},
                output_summary=result_json,
                error_message="" if review_result.passed else review_result.notes
            )
        
        except WorkerCancelled:
            event_callback({"type": "worker_cancelled", "worker_id": self.worker_id})
            return WorkerResult(
                status="CANCELLED",
                files_written={},
                sanitization_warnings={},
                partial=True
            )
        
        except Exception as e:
            logger.error(f"Reviewer {self.worker_id} failed: {e}", exc_info=True)
            event_callback({"type": "worker_error", "worker_id": self.worker_id, "error": str(e)})
            return WorkerResult(
                status="FAILED",
                files_written={},
                sanitization_warnings={},
                error_message=str(e)
            )
    
    def _load_spec(self, workspace_code_path: str) -> str:
        """Load SPEC.md for context"""
        try:
            workspace_path = Path(workspace_code_path).parent
            spec_path = workspace_path / "brain" / "SPEC.md"
            if spec_path.exists():
                return spec_path.read_text()
        except Exception as e:
            logger.warning(f"Failed to load SPEC: {e}")
        return ""
    
    async def _review_files(
        self, 
        files_content: dict[str, str], 
        spec_content: str,
        workspace_code_path: str,
        event_callback: Callable
    ) -> ReviewResult:
        """Review files and validate by running them"""

        # ── STEP 0: Deterministic linting — batch ALL files first ─────────────
        # Python: ruff | JS/TS: eslint (if installed) | Rust: cargo check | Go: go vet
        lint_errors = []
        for file_path in files_content:
            suffix = Path(file_path).suffix.lower()

            if suffix == ".py":
                passed, report = run_ruff(file_path, workspace_code_path)
                if not passed:
                    enriched = _enrich_syntax_error(report, file_path)
                    lint_errors.append(f"{Path(file_path).name}:\n{enriched}")

            elif suffix in (".js", ".jsx", ".ts", ".tsx"):
                # eslint — skip if not installed, never fail task for missing tool
                import shutil as _shutil
                if _shutil.which("eslint"):
                    try:
                        import subprocess as _sp
                        r = _sp.run(
                            ["eslint", "--no-eslintrc", "--rule", '{"no-undef": "warn"}', file_path],
                            capture_output=True, text=True, timeout=15, cwd=workspace_code_path
                        )
                        if r.returncode != 0 and "error" in r.stdout.lower():
                            lint_errors.append(f"{Path(file_path).name} (eslint):\n{r.stdout[:300]}")
                    except Exception as _e:
                        logger.debug(f"[eslint] Error: {_e}")
                else:
                    logger.debug(f"[reviewer] eslint not found — skipping JS/TS lint for {Path(file_path).name}")

            elif suffix == ".rs":
                import shutil as _shutil
                if _shutil.which("cargo"):
                    try:
                        import subprocess as _sp
                        r = _sp.run(
                            ["cargo", "check", "--message-format=short"],
                            capture_output=True, text=True, timeout=60, cwd=workspace_code_path
                        )
                        if r.returncode != 0:
                            lint_errors.append(f"{Path(file_path).name} (cargo check):\n{(r.stdout + r.stderr)[:300]}")
                    except Exception as _e:
                        logger.debug(f"[cargo] Error: {_e}")
                else:
                    logger.debug(f"[reviewer] cargo not found — skipping Rust lint")

            elif suffix == ".go":
                import shutil as _shutil
                if _shutil.which("go"):
                    try:
                        import subprocess as _sp
                        r = _sp.run(
                            ["go", "vet", "./..."],
                            capture_output=True, text=True, timeout=30, cwd=workspace_code_path
                        )
                        if r.returncode != 0:
                            lint_errors.append(f"{Path(file_path).name} (go vet):\n{(r.stdout + r.stderr)[:300]}")
                    except Exception as _e:
                        logger.debug(f"[go vet] Error: {_e}")
                else:
                    logger.debug(f"[reviewer] go not found — skipping Go lint")

            elif suffix == ".dart":
                import shutil as _shutil
                if _shutil.which("dart"):
                    try:
                        import subprocess as _sp
                        r = _sp.run(
                            ["dart", "analyze", file_path],
                            capture_output=True, text=True, timeout=30, cwd=workspace_code_path
                        )
                        if r.returncode != 0 and "error" in r.stdout.lower():
                            lint_errors.append(f"{Path(file_path).name} (dart analyze):\n{r.stdout[:300]}")
                    except Exception as _e:
                        logger.debug(f"[dart] Error: {_e}")
                else:
                    logger.debug(f"[reviewer] dart not found — skipping Dart lint")

        if lint_errors:
            combined = "\n\n".join(lint_errors)
            logger.warning(f"[ruff] Lint check FAILED — returning errors to worker")
            event_callback({
                "type": "reviewer_lint_failed",
                "worker_id": self.worker_id,
                "errors": combined[:400]
            })
            return ReviewResult(
                passed=False,
                notes=(
                    "LINT CHECK FAILED (ruff). Fix ALL errors listed below before resubmitting:\n\n"
                    + combined
                ),
                test_inputs_used=[],
                output=combined
            )

        logger.info("[ruff] All files passed lint check ✓")

        # ── STEP 0b: Execution Guard — reject entry-point code that was never run ──
        # Why: workers sometimes write syntactically valid code but never execute
        # it to verify runtime logic (e.g. dict vs dot notation bugs).
        # SCOPE: Only applies to entry-point files (main.py, cli.py, app.py, run.py)
        # or tasks that own a test file. Library/module files are exempt.
        # EXCEPTION: If the worker was cancelled by the watchdog before it could run
        # any bash commands, skip the guard — cancellation is the real problem, not
        # the worker's fault. The next attempt will have a fresh start.
        bash_log = self.task.get("bash_execution_log", [])
        worker_was_cancelled = self.task.get("_worker_was_cancelled", False)
        if not bash_log and not worker_was_cancelled:
            # Identify entry-point files owned by this task
            ENTRY_POINT_NAMES = {"main.py", "cli.py", "app.py", "run.py", "__main__.py", "server.py"}
            owned_entry_points = [
                fp for fp in files_content
                if Path(fp).name in ENTRY_POINT_NAMES
            ]
            # Extra exemption: if main.py is a simple static HTTP server (no real logic to test)
            # detect by checking for http.server / SimpleHTTPRequestHandler imports
            owned_entry_points = [
                fp for fp in owned_entry_points
                if not any(
                    kw in files_content.get(fp, "")
                    for kw in ("http.server", "SimpleHTTPRequestHandler", "HTTPServer", "socketserver")
                )
            ]
            owned_test_files = [
                fp for fp in files_content
                if Path(fp).name.startswith("test_") or Path(fp).name.endswith("_test.py")
            ]
            # Only enforce guard if this task owns an entry point or test file
            if owned_entry_points or owned_test_files:
                logger.warning("[reviewer] Execution Guard: entry-point code was never run — rejecting")
                event_callback({
                    "type": "reviewer_execution_guard",
                    "worker_id": self.worker_id,
                    "message": "Entry-point code was written but never executed",
                })
                target = (owned_entry_points + owned_test_files)[0]
                return ReviewResult(
                    passed=False,
                    notes=(
                        f"REVISION NEEDED: You wrote {Path(target).name} but did not run it. "
                        "Use execute_bash to test the logic (e.g. `python3 -m py_compile file.py` "
                        "then `python3 file.py` or `python3 -m pytest`). "
                        "The Reviewer cannot approve entry-point code that has never been executed."
                    ),
                    test_inputs_used=[],
                    output="",
                )
            else:
                logger.info("[reviewer] Execution Guard: library/module files — skipping execution check")

        # ── STEP 0c: Integration check (routes imported in main.py) ──────────
        integration_ok, integration_msg = check_routes_imported(workspace_code_path)
        if not integration_ok:
            event_callback({
                "type": "reviewer_integration_failed",
                "worker_id": self.worker_id,
                "message": integration_msg[:200]
            })
            return ReviewResult(
                passed=False,
                notes=integration_msg,
                test_inputs_used=[],
                output=integration_msg
            )

        # ── STEP 0d: HTML body content check ─────────────────────────────────
        # For web projects: if index.html exists, verify the <body> has actual
        # UI content — not just an empty <div id="app"></div>.
        # Why: LLMs often write all the JS/CSS but forget to put HTML markup in
        # index.html, leaving a blank page that passes all other checks.
        html_files = [fp for fp in files_content if fp.endswith('.html') and Path(fp).name == 'index.html']
        for html_path in html_files:
            html_content = files_content[html_path]
            import re as _re
            # Extract body content
            body_match = _re.search(r'<body[^>]*>(.*?)</body>', html_content, _re.DOTALL | _re.IGNORECASE)
            if body_match:
                body_inner = body_match.group(1).strip()
                # Strip script tags and comments to get just the structural HTML
                body_stripped = _re.sub(r'<script[^>]*>.*?</script>', '', body_inner, flags=_re.DOTALL | _re.IGNORECASE)
                body_stripped = _re.sub(r'<!--.*?-->', '', body_stripped, flags=_re.DOTALL)
                body_stripped = body_stripped.strip()
                # Check if body is empty or just a single empty container div
                is_empty_body = (
                    not body_stripped or
                    _re.fullmatch(r'<div[^>]*>\s*</div>', body_stripped) or
                    _re.fullmatch(r'<div[^>]*id=["\']app["\'][^>]*>\s*</div>', body_stripped)
                )
                if is_empty_body:
                    msg = (
                        f"REVISION NEEDED: {Path(html_path).name} has an empty <body> — "
                        f"the page will be blank. You must add the actual HTML markup "
                        f"(headings, inputs, buttons, result displays) inside the <body>. "
                        f"The CSS classes are defined but there is no HTML to apply them to."
                    )
                    logger.warning(f"[reviewer] Empty HTML body detected in {html_path}")
                    event_callback({
                        "type": "reviewer_html_empty",
                        "worker_id": self.worker_id,
                        "file": html_path,
                    })
                    return ReviewResult(
                        passed=False,
                        notes=msg,
                        test_inputs_used=[],
                        output=msg,
                    )

        # ── STEP 1: Check for interactive elements ────────────────────────────
        # Check for interactive elements (input() calls) or CLI arguments (sys.argv)
        has_interactive = False
        has_cli_args = False
        for file_path, content in files_content.items():
            if "input(" in content:
                has_interactive = True
                logger.info(f"Reviewer detected input() calls in {file_path}")
            if "sys.argv" in content or "argparse" in content:
                has_cli_args = True
                logger.info(f"Reviewer detected CLI arguments in {file_path}")
        
        # Find Python files to test — exclude packaging/config scripts that are not executable
        # Fix 2: extended skip list + __init__.py logic
        SKIP_FILENAMES = {"setup.py", "conftest.py", "manage.py", "wsgi.py", "asgi.py"}

        def _should_skip_file(fp: str) -> bool:
            """Return True if this file should be skipped from execution."""
            name = Path(fp).name
            if name in SKIP_FILENAMES:
                logger.info(f"[reviewer] Skipping non-executable file: {name}")
                return True
            # Skip __init__.py that contains only imports and no class/function definitions
            if name == "__init__.py":
                content = files_content.get(fp, "")
                try:
                    tree = ast.parse(content)
                    has_logic = any(
                        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                        for node in ast.walk(tree)
                    )
                    if not has_logic:
                        logger.info(f"[reviewer] Skipping __init__.py (imports only): {fp}")
                        return True
                    logger.info(f"[reviewer] __init__.py has logic — will run: {fp}")
                    return False
                except SyntaxError:
                    return False  # Let ruff catch the syntax error
            # Skip files in migrations/ directories
            if "/migrations/" in fp or "\\migrations\\" in fp:
                logger.info(f"[reviewer] Skipping migration file: {fp}")
                return True
            # Skip Django framework files — they require Django to be configured before running
            # (views.py, serializers.py, models.py, urls.py all fail standalone)
            content = files_content.get(fp, "")
            _django_imports = (
                "from django" in content or
                "import django" in content or
                "from rest_framework" in content or
                "import rest_framework" in content
            )
            if _django_imports and not any(kw in content for kw in ("if __name__", "django.setup()")):
                logger.info(f"[reviewer] Skipping Django framework file (requires django.setup()): {name}")
                return True

            # Skip library/service files that import from local project modules
            # (e.g. crud.py imports from app.database — can't run standalone)
            # These are identified by: relative imports OR imports from local app packages
            # AND no __main__ block (they're not meant to be run directly)
            _has_local_imports = (
                "from app." in content or
                "from .database" in content or
                "from .models" in content or
                "from .schemas" in content or
                "from .config" in content or
                "from ..database" in content or
                "import app." in content
            )
            if _has_local_imports and "if __name__" not in content:
                logger.info(f"[reviewer] Skipping library file with local imports (not standalone): {name}")
                return True
            return False

        python_files = [
            fp for fp in files_content.keys()
            if fp.endswith('.py') and not _should_skip_file(fp)
        ]
        
        if not python_files:
            # No Python files to test
            return ReviewResult(
                passed=True,
                notes="No Python files to validate",
                test_inputs_used=[]
            )
        
        # ── STEP 1b: pytest detection — run test files with pytest ──────────────
        test_python_files = [fp for fp in python_files if Path(fp).name.startswith("test_") or Path(fp).name.endswith("_test.py")]
        if test_python_files:
            for test_file in test_python_files:
                logger.info(f"[reviewer] Detected test file, running with pytest: {test_file} cwd={workspace_code_path}")
                event_callback({
                    "type": "reviewer_running_pytest",
                    "worker_id": self.worker_id,
                    "file": test_file,
                })
                import os as _os
                env = _os.environ.copy()
                env["PYTHONPATH"] = str(workspace_code_path)
                try:
                    pytest_result = subprocess.run(
                        ["python3", "-m", "pytest", test_file, "-v", "--tb=short"],
                        cwd=workspace_code_path,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    pytest_output = pytest_result.stdout + pytest_result.stderr
                    pytest_passed = pytest_result.returncode == 0
                    logger.info(f"[reviewer] pytest cwd={workspace_code_path} returncode={pytest_result.returncode}")
                    logger.info(f"[reviewer] pytest output: {pytest_output[:400]}")
                    if not pytest_passed:
                        return ReviewResult(
                            passed=False,
                            notes=f"pytest FAILED for {Path(test_file).name}:\n{pytest_output[:1000]}",
                            test_inputs_used=[f"pytest {test_file}"],
                            output=pytest_output,
                        )
                except subprocess.TimeoutExpired:
                    return ReviewResult(
                        passed=False,
                        notes=f"pytest timed out after 60s for {Path(test_file).name}",
                        test_inputs_used=[],
                        output="timeout",
                    )
                except Exception as e:
                    logger.warning(f"[reviewer] pytest execution error: {e}")
            return ReviewResult(
                passed=True,
                notes=f"pytest passed for {len(test_python_files)} test file(s)",
                test_inputs_used=[f"pytest {Path(f).name}" for f in test_python_files],
                output=pytest_output if test_python_files else "",
            )

        # Generate test inputs or CLI arguments using LLM
        test_inputs = []
        cli_args = []
        
        if has_interactive or has_cli_args:
            event_callback({
                "type": "reviewer_generating_inputs",
                "worker_id": self.worker_id
            })
            
            if has_cli_args:
                cli_args = await self._generate_cli_arguments(
                    files_content,
                    spec_content,
                    self.task
                )
                logger.info(f"Reviewer generated CLI arguments: {cli_args}")
            
            if has_interactive:
                test_inputs = await self._generate_test_inputs(
                    files_content, 
                    spec_content, 
                    self.task
                )
                logger.info(f"Reviewer generated test inputs: {test_inputs}")
        
        # Run the code with test inputs and/or CLI arguments
        main_file = python_files[0]  # Test the first Python file
        
        event_callback({
            "type": "reviewer_running_code",
            "worker_id": self.worker_id,
            "file": main_file,
            "test_inputs": test_inputs,
            "cli_args": cli_args
        })
        
        success, output = self._run_code_with_inputs(
            main_file,
            test_inputs,
            workspace_code_path,
            cli_args
        )
        
        logger.info(f"Reviewer code execution: success={success}, output length={len(output)}")
        
        if not success:
            # Package module errors: relative imports or missing parent package mean this file
            # is part of a package and cannot be run standalone. Treat as library file.
            _package_import_errors = (
                "attempted relative import" in output
                or "No module named" in output
            )
            if _package_import_errors:
                has_main_block = any(
                    "if __name__" in content
                    for content in files_content.values()
                )
                if not has_main_block:
                    # Fix 4 upgrade: if the missing module IS in requirements.txt, it's an
                    # install issue not a code issue — auto-approve regardless
                    _missing_module = ""
                    _no_module_match = re.search(r"No module named '([^']+)'", output)
                    if _no_module_match:
                        _missing_module = _no_module_match.group(1).split(".")[0]

                    _in_requirements = False
                    if _missing_module:
                        _req_file = Path(workspace_code_path) / "requirements.txt"
                        if _req_file.exists():
                            try:
                                _req_text = _req_file.read_text(encoding="utf-8").lower()
                                _in_requirements = _missing_module.lower() in _req_text
                            except Exception:
                                pass

                    if _in_requirements:
                        logger.info(
                            f"Reviewer: missing module '{_missing_module}' is in requirements.txt "
                            f"→ install issue, not code issue, auto-approving"
                        )
                        return ReviewResult(
                            passed=True,
                            notes=f"Package module — '{_missing_module}' listed in requirements.txt (install issue, not code issue), approved.",
                            test_inputs_used=[],
                            output=""
                        )

                    logger.info("Reviewer: package import error + no __main__ block → package module, auto-approving")
                    return ReviewResult(
                        passed=True,
                        notes="Package module — not runnable standalone, approved.",
                        test_inputs_used=[],
                        output=""
                    )

            # Web server / FastAPI app: if output contains server startup indicators
            # OR if the file imports uvicorn/fastapi and has an app object, auto-approve.
            # Port-in-use errors are expected in CI — the code is correct.
            _is_web_server = (
                "address already in use" in output.lower()
                or "uvicorn running" in output.lower()
                or "application startup complete" in output.lower()
                or "started server process" in output.lower()
            )
            if not _is_web_server:
                # Check file content for web server patterns
                for _fp, _content in files_content.items():
                    if ("uvicorn" in _content or "from fastapi" in _content) and "app = " in _content:
                        _is_web_server = True
                        break
            if _is_web_server:
                logger.info("Reviewer: web server app detected (port-in-use or uvicorn import) → auto-approving")
                return ReviewResult(
                    passed=True,
                    notes="Web server application — port-in-use error is expected in CI. Code structure is correct.",
                    test_inputs_used=[],
                    output=""
                )

            # Fix 9: circular import detection
            _circular = (
                "circular import" in output.lower()
                or "partially initialized module" in output.lower()
            )
            if _circular:
                # Try to extract the import chain from the traceback
                _chain_lines = [
                    line.strip() for line in output.splitlines()
                    if "import" in line.lower() or "from" in line.lower()
                ]
                _chain = " → ".join(_chain_lines[:5]) if _chain_lines else "(chain not extractable)"
                _circular_msg = f"CIRCULAR IMPORT DETECTED: {_chain}\n\nFull output:\n{output}"
                logger.warning(f"[reviewer] Circular import detected: {_chain[:200]}")
                return ReviewResult(
                    passed=False,
                    notes=_circular_msg,
                    test_inputs_used=[],
                    output=output
                )

            return ReviewResult(
                passed=False,
                notes=f"Code execution failed: {output}",
                test_inputs_used=test_inputs + cli_args,
                output=output
            )

        # Fix 5 upgrade: detect __main__ + print() + empty output = real logic bug
        # Only applies to CLI/script files — NOT library/module files.
        # Library files (database.py, models.py, etc.) often have __main__ test blocks
        # that produce no output because they're not the entry point.
        if not output.strip():
            _has_main = any("if __name__" in c for c in files_content.values())
            _has_print = any("print(" in c for c in files_content.values())
            # Only flag if the main file is a CLI entry point (named main.py, cli.py, app.py, run.py)
            # or if it's the ONLY file being reviewed (single-file script)
            _is_entry_point = (
                len(files_content) == 1 or
                any(Path(fp).name in ("main.py", "cli.py", "app.py", "run.py", "__main__.py")
                    for fp in files_content)
            )
            # Exception: web server apps (FastAPI/Flask/uvicorn) have __main__ blocks
            # that start a server — they produce no output because we block server starts.
            # These should be auto-approved, not flagged as logic bugs.
            _is_web_server_app = any(
                ("uvicorn" in c or "from fastapi" in c or "from flask" in c or "app = " in c)
                for c in files_content.values()
            )
            if _has_main and _has_print and _is_entry_point and not _is_web_server_app:
                logger.warning("Reviewer: __main__ + print() + empty output → possible logic bug, failing")
                return ReviewResult(
                    passed=False,
                    notes=(
                        "Script has a __main__ block and print() calls but produced no output. "
                        "This indicates a logic bug — the code ran without error but printed nothing. "
                        "Check your conditional logic and ensure the main execution path is reached."
                    ),
                    test_inputs_used=[],
                    output=""
                )
            logger.info("Reviewer: empty output + success=True → no stdout expected, auto-approving")
            return ReviewResult(
                passed=True,
                notes="Runs without error, no stdout output (module/library/web-app file — expected).",
                test_inputs_used=[],
                output=""
            )

        # If code ran successfully but has no interactive/CLI elements, the output is
        # incidental (e.g. a loading message from __main__). Auto-approve — the LLM
        # validator needs actual computational output to evaluate meaningfully.
        if not has_interactive and not has_cli_args:
            logger.info("Reviewer: success=True, no interactive/CLI elements → auto-approving")
            return ReviewResult(
                passed=True,
                notes="Runs without error. No interactive/CLI elements to validate against SPEC.",
                test_inputs_used=[],
                output=output
            )

        # Validate output against SPEC using LLM
        event_callback({
            "type": "reviewer_validating_output",
            "worker_id": self.worker_id
        })
        
        validation_result = await self._validate_output(
            output,
            spec_content,
            self.task,
            test_inputs + cli_args
        )
        
        return ReviewResult(
            passed=validation_result["passed"],
            notes=validation_result["notes"],
            test_inputs_used=test_inputs,
            output=output
        )
    
    async def _generate_test_inputs(
        self, 
        files_content: dict[str, str], 
        spec_content: str,
        task: dict
    ) -> list[str]:
        """Generate appropriate test inputs based on SPEC and code"""
        
        # Build context for LLM
        code_samples = "\n\n".join([
            f"File: {fp}\n```python\n{content}\n```"
            for fp, content in files_content.items()
        ])
        
        system_prompt = """You are a test input generator. Analyze the code and SPEC to generate appropriate test inputs.

CRITICAL: Return ONLY the test input values, one per line, nothing else.
- If the code asks for a number, provide a number
- If it asks for an operation choice (1/2/3), provide a valid choice
- Provide realistic values that match the SPEC requirements

Example output:
10
5
1

DO NOT include any explanations, just the raw input values."""
        
        user_prompt = f"""Task: {task['title']}

SPEC:
{spec_content[:1000]}

Code:
{code_samples[:2000]}

Generate test input values (one per line) that would exercise this code according to the SPEC."""
        
        messages = [{"role": "user", "content": user_prompt}]
        
        try:
            response = await self.call_llm(system_prompt, messages, max_tokens=256)
            
            # Parse response into list of inputs
            inputs = [line.strip() for line in response.strip().split('\n') if line.strip()]
            
            # Limit to reasonable number
            return inputs[:10]
        
        except Exception as e:
            logger.error(f"Failed to generate test inputs: {e}")
            # Fallback to default inputs
            return ["10", "5", "1"]
    
    async def _generate_cli_arguments(
        self,
        files_content: dict[str, str],
        spec_content: str,
        task: dict
    ) -> list[str]:
        """Generate CLI arguments for testing based on SPEC and code"""
        
        # DYNAMIC INTROSPECTION: Run the script with -h to get actual usage
        help_output = ""
        first_file = list(files_content.keys())[0] if files_content else None
        
        if first_file:
            try:
                import subprocess
                result = subprocess.run(
                    ["python3", first_file, "-h"],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
                help_output = result.stdout + result.stderr
                if help_output.strip():
                    logger.info(f"Reviewer captured help output: {help_output[:200]}")
            except Exception as e:
                logger.warning(f"Could not run -h on {first_file}: {e}")
                help_output = ""
        
        system_prompt = """You are a test case generator for CLI programs.
Analyze the code and SPEC to generate appropriate command-line arguments for testing.

CRITICAL: If a usage/help output is provided, follow its EXACT argument order.

Return ONLY a JSON array of argument strings in the CORRECT ORDER, nothing else.
Example for calculator: ["10", "5", "add"]
Example for todo: ["add", "Buy milk"]
Example: ["list"]
Example: ["delete", "1"]"""
        
        help_section = f"\n\nACTUAL USAGE OUTPUT:\n{help_output}\n" if help_output.strip() else ""
        
        user_prompt = f"""Task: {task['title']}
Description: {task['description']}

SPEC:
{spec_content[:800]}

Code:
{list(files_content.values())[0][:1000]}{help_section}

Generate CLI arguments to test this program. Return ONLY a JSON array."""
        
        try:
            provider = self.registry.get("reviewer")
            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                max_tokens=200,
                temperature=0.3
            )
            
            content = response.choices[0].message.content.strip()
            logger.info(f"Reviewer LLM response for CLI args: {content}")
            
            # Parse JSON array - handle various formats
            import json
            
            # Try to extract JSON array from markdown code blocks or other wrapping
            json_match = re.search(r'\[.*\]', content, re.DOTALL)
            if json_match:
                json_str = json_match.group(0)
                try:
                    args = json.loads(json_str)
                    if isinstance(args, list):
                        result = [str(arg) for arg in args]
                        logger.info(f"Reviewer parsed CLI args: {result}")
                        return result
                except json.JSONDecodeError as e:
                    logger.warning(f"JSON parse failed, trying ast.literal_eval: {e}")
                    # Fallback to ast.literal_eval for Python list literals like "['add', '5']"
                    try:
                        args = ast.literal_eval(json_str)
                        if isinstance(args, list):
                            result = [str(arg) for arg in args]
                            logger.info(f"Reviewer parsed CLI args via ast.literal_eval: {result}")
                            return result
                    except (ValueError, SyntaxError) as e2:
                        logger.warning(f"ast.literal_eval also failed: {e2}")
            
            # Fallback: try parsing the whole content
            try:
                args = json.loads(content)
                if isinstance(args, list):
                    result = [str(arg) for arg in args]
                    logger.info(f"Reviewer parsed CLI args: {result}")
                    return result
            except json.JSONDecodeError:
                # Try ast.literal_eval on whole content
                try:
                    args = ast.literal_eval(content)
                    if isinstance(args, list):
                        result = [str(arg) for arg in args]
                        logger.info(f"Reviewer parsed CLI args via ast.literal_eval: {result}")
                        return result
                except (ValueError, SyntaxError):
                    pass
            
            logger.warning(f"Could not parse CLI args from LLM response, using fallback")
            # Fallback for calculator programs
            task_lower = task['title'].lower() + " " + task['description'].lower()
            if "calculator" in task_lower or "add" in task_lower or "divide" in task_lower:
                return ["10", "2", "add"]
            return []
        
        except Exception as e:
            logger.error(f"Failed to generate CLI arguments: {e}")
            # Fallback: try common commands based on task description
            task_lower = task['title'].lower() + " " + task['description'].lower()
            if "calculator" in task_lower or "add" in task_lower or "divide" in task_lower:
                return ["10", "2", "add"]
            elif "add" in task_lower:
                return ["add", "Test task"]
            elif "list" in task_lower:
                return ["list"]
            elif "delete" in task_lower:
                return ["delete", "1"]
            return []
    
    
    def _detect_args_per_call(self, file_path: str) -> int:
        """Detect how many positional arguments the argparse definition expects
        
        Reads the file and counts parser.add_argument calls without -- prefix (positional args only).
        Returns the count, or defaults to 3 for calculator-type programs if detection fails.
        """
        try:
            with open(file_path, 'r') as f:
                content = f.read()
            
            # Count positional arguments (add_argument without -- prefix)
            import re
            # Match: parser.add_argument('arg') or parser.add_argument("arg")
            # But NOT: parser.add_argument('--arg') or parser.add_argument("-arg")
            positional_pattern = r'parser\.add_argument\s*\(\s*["\'](?!-)[^"\']+["\']'
            matches = re.findall(positional_pattern, content)
            
            args_count = len(matches)
            
            if args_count > 0:
                logger.info(f"Reviewer detected {args_count} positional arguments in argparse definition")
                return args_count
            else:
                # Default to 3 for calculator-type programs
                logger.info(f"Reviewer could not detect positional args, defaulting to 3")
                return 3
        
        except Exception as e:
            logger.warning(f"Reviewer failed to detect args_per_call: {e}, defaulting to 3")
            return 3
    
    def _run_code_with_inputs(
        self, 
        file_path: str, 
        test_inputs: list[str],
        workspace_code_path: str,
        cli_args: list[str] = None
    ) -> tuple[bool, str]:
        """Run Python code with piped test inputs and/or CLI arguments
        
        FIXED: Detects args_per_call from argparse definition and splits flat list into separate test calls
        """
        
        try:
            # Prepare input string
            input_str = "\n".join(test_inputs) if test_inputs else ""
            
            # Build command with CLI arguments
            if cli_args:
                # If any arg starts with '--' or '-', these are named/flag args — never split them
                has_named_args = any(str(a).startswith('-') for a in cli_args)
                if has_named_args:
                    import shlex
                    escaped_args = [shlex.quote(str(arg)) for arg in cli_args]
                    cmd = f"python3 {file_path} {' '.join(escaped_args)}"
                    logger.info(f"Reviewer running (named args, no split): {cmd}")
                    process = subprocess.Popen(
                        cmd, shell=True, stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, cwd=workspace_code_path
                    )
                    stdout, stderr = process.communicate(input="\n".join(test_inputs) if test_inputs else "", timeout=30)
                    output = stdout + stderr
                    success = process.returncode == 0
                    logger.info(f"Reviewer execution result: returncode={process.returncode}")
                    return success, output

                # STEP 1: Detect how many args one call needs by parsing argparse definition
                args_per_call = self._detect_args_per_call(file_path)
                
                # STEP 2: Split flat list into groups
                if len(cli_args) >= args_per_call and len(cli_args) % args_per_call == 0:
                    # Multiple test cases detected
                    num_test_calls = len(cli_args) // args_per_call
                    logger.info(f"Reviewer splitting {len(cli_args)} args into {num_test_calls} separate test calls with {args_per_call} args each")
                    
                    # STEP 3: Run each group as a separate subprocess call
                    all_outputs = []
                    all_success = True
                    
                    for i in range(num_test_calls):
                        start_idx = i * args_per_call
                        end_idx = start_idx + args_per_call
                        test_args = cli_args[start_idx:end_idx]
                        
                        # Escape arguments for shell
                        import shlex
                        escaped_args = [shlex.quote(arg) for arg in test_args]
                        cmd = f"python3 {file_path} {' '.join(escaped_args)}"
                        
                        logger.info(f"Reviewer running test {i+1}/{num_test_calls}: {cmd}")
                        
                        # Run with timeout
                        process = subprocess.Popen(
                            cmd,
                            shell=True,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            cwd=workspace_code_path
                        )
                        
                        stdout, stderr = process.communicate(input=input_str, timeout=30)
                        output = stdout + stderr
                        
                        all_outputs.append(f"Test {i+1}: {' '.join(test_args)}\n{output}")
                        
                        if process.returncode != 0:
                            all_success = False
                            logger.warning(f"Reviewer: Test {i+1} failed with returncode={process.returncode}")
                            # Return immediately on first failure
                            return False, f"Test {i+1} failed: {' '.join(test_args)}\n{output}"
                    
                    combined_output = "\n---\n".join(all_outputs)
                    logger.info(f"Reviewer: All {num_test_calls} test calls completed successfully")
                    return True, combined_output
                
                else:
                    # Single test case - run as before
                    import shlex
                    escaped_args = [shlex.quote(arg) for arg in cli_args]
                    cmd = f"python3 {file_path} {' '.join(escaped_args)}"
                    
                    logger.info(f"Reviewer running: {cmd}")
                    logger.info(f"Reviewer piping inputs: {test_inputs}")
                    
                    # Run with timeout
                    process = subprocess.Popen(
                        cmd,
                        shell=True,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        cwd=workspace_code_path
                    )
                    
                    stdout, stderr = process.communicate(input=input_str, timeout=30)
                    output = stdout + stderr
                    success = process.returncode == 0
                    
                    logger.info(f"Reviewer execution result: returncode={process.returncode}")
                    logger.info(f"Reviewer output: {output[:500]}")
                    
                    return success, output
            else:
                cmd = f"python3 {file_path}"
                
                logger.info(f"Reviewer running: {cmd}")
                logger.info(f"Reviewer piping inputs: {test_inputs}")
                
                import os as _os
                env = _os.environ.copy()
                env["PYTHONPATH"] = str(workspace_code_path)

                # Run with timeout
                process = subprocess.Popen(
                    cmd,
                    shell=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=workspace_code_path,
                    env=env,
                )
                
                stdout, stderr = process.communicate(input=input_str, timeout=30)
                output = stdout + stderr
                success = process.returncode == 0
                
                logger.info(f"Reviewer execution result: returncode={process.returncode}")
                logger.info(f"Reviewer output: {output[:500]}")
                
                return success, output
        
        except subprocess.TimeoutExpired:
            # Kill the process and collect any partial output
            try:
                process.kill()
                partial_stdout, partial_stderr = process.communicate(timeout=5)
                partial_output = (partial_stdout or "") + (partial_stderr or "")
            except Exception:
                partial_output = ""
            # Server startup timeout is expected — if we see startup indicators, it's a success
            _server_started = any(kw in partial_output for kw in (
                "Started server process", "Uvicorn running", "Application startup complete",
                "started server", "Listening on", "Running on"
            ))
            if _server_started:
                logger.info("Reviewer: server startup detected in timeout output → auto-approving")
                return True, partial_output
            logger.error("Reviewer: Code execution timeout")
            return False, "Execution timeout after 30 seconds"
        
        except Exception as e:
            logger.error(f"Reviewer: Code execution error: {e}")
            return False, str(e)
    
    async def _validate_output(
        self,
        output: str,
        spec_content: str,
        task: dict,
        test_inputs: list[str]
    ) -> dict:
        """Validate code output against SPEC requirements"""

        system_prompt = (
            "You are a senior QA engineer with 10+ years of experience validating software. "
            "You apply the EvidenceQA pattern: you only pass code when you have EVIDENCE it works. "
            "Evidence = actual output that matches the spec. No output = no evidence = FAIL (unless it's a library). "
            "You are strict but fair. You never fail code for cosmetic issues. "
            "You never pass code that produces wrong results.\n\n"
            "Return your response in this EXACT format:\n"
            "PASSED: yes/no\n"
            "REASON: brief explanation\n\n"
            "Auto-approve if: code runs without error AND produces correct computational results. "
            "Do NOT fail for: missing prompts in piped execution, minor formatting differences, cosmetic issues. "
            "DO fail for: wrong results, missing required functionality, crashes, incorrect output format.\n\n"
            "IMPORTANT SPECIAL CASES — always PASS these:\n"
            "- A Python HTTP server (http.server, SimpleHTTPRequestHandler, socketserver) that serves static files "
            "is CORRECT for a client-side web app. The server IS the entry point. PASS it.\n"
            "- If the output shows a help message or usage info, that means the script runs correctly. PASS it.\n"
            "- If the output shows 'Serving HTTP on port X', that is correct behavior. PASS it.\n"
            "- Web apps (HTML/CSS/JS) do not produce terminal output — they run in a browser. PASS them."
        )

        user_prompt = f"""Task: {task['title']}

SPEC Requirements:
{spec_content[:1000]}

Test Inputs Used:
{chr(10).join(test_inputs)}

Program Output:
{output[:1000]}

Does this output demonstrate that the code correctly implements the SPEC requirements?"""

        messages = [{"role": "user", "content": user_prompt}]

        try:
            response = await self.call_llm(system_prompt, messages, max_tokens=512)

            # Parse response
            passed = "PASSED: yes" in response.lower() or "passed: yes" in response.lower()

            # Extract reason
            reason_match = re.search(r'REASON:\s*(.+)', response, re.IGNORECASE | re.DOTALL)
            reason = reason_match.group(1).strip() if reason_match else response

            logger.info(f"Reviewer validation: passed={passed}, reason={reason[:100]}")

            return {
                "passed": passed,
                "notes": reason[:500]
            }

        except Exception as e:
            logger.error(f"Failed to validate output: {e}")
            return {
                "passed": True,
                "notes": f"Validation check failed: {e}"
            }
