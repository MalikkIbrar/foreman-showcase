"""QAWorker — runs pytest with coverage and iteratively improves test coverage.

Pipeline:
1. Find all Python source files in the project code directory
2. Run pytest --cov to get coverage report
3. Parse coverage: extract overall % and uncovered lines per file
4. If coverage < 80%: ask LLM to write tests for uncovered code
5. Write new test file, re-run pytest
6. Loop max 5 iterations until 80% coverage or max reached

Why 80%: industry standard for "good enough" coverage. 100% is often
counterproductive (tests for trivial getters/setters). 80% catches the
important paths without wasting tokens on boilerplate.
"""

import logging
import re
import subprocess
import json
from pathlib import Path
from typing import Callable, Optional
from managers_os.core.workers.base_worker import CancellableWorker, WorkerResult, WorkerCancelled

logger = logging.getLogger(__name__)

_COVERAGE_TARGET = 80.0
_MAX_ITERATIONS = 5


def _run_pytest_coverage(code_path: str, test_file: Optional[str] = None) -> dict:
    """Run pytest with coverage and return parsed results.

    Returns:
        {
          "passed": bool,
          "coverage_pct": float,
          "uncovered": {file: [line_numbers]},
          "output": str,
          "returncode": int,
        }
    """
    import os
    env = os.environ.copy()
    env["PYTHONPATH"] = code_path

    cmd = [
        "python3", "-m", "pytest",
        "--cov=" + code_path,
        "--cov-report=json:/tmp/foreman_coverage.json",
        "--cov-report=term-missing",
        "--tb=short",
        "-q",
    ]
    if test_file:
        cmd.append(test_file)
    else:
        cmd.append(code_path)

    try:
        result = subprocess.run(
            cmd,
            cwd=code_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = result.stdout + result.stderr

        # Parse JSON coverage report
        coverage_pct = 0.0
        uncovered: dict[str, list[int]] = {}
        try:
            cov_data = json.loads(Path("/tmp/foreman_coverage.json").read_text())
            totals = cov_data.get("totals", {})
            covered = totals.get("covered_lines", 0)
            total = totals.get("num_statements", 1)
            coverage_pct = (covered / total * 100) if total > 0 else 0.0

            for file_path, file_data in cov_data.get("files", {}).items():
                missing = file_data.get("missing_lines", [])
                if missing:
                    rel = Path(file_path).name
                    uncovered[rel] = missing
        except Exception as e:
            logger.warning(f"[qa] Could not parse coverage JSON: {e}")
            # Try to extract from text output
            m = re.search(r"TOTAL\s+\d+\s+\d+\s+(\d+)%", output)
            if m:
                coverage_pct = float(m.group(1))

        return {
            "passed": result.returncode == 0,
            "coverage_pct": coverage_pct,
            "uncovered": uncovered,
            "output": output[:3000],
            "returncode": result.returncode,
        }

    except subprocess.TimeoutExpired:
        return {"passed": False, "coverage_pct": 0.0, "uncovered": {}, "output": "pytest timed out", "returncode": -1}
    except Exception as e:
        return {"passed": False, "coverage_pct": 0.0, "uncovered": {}, "output": str(e), "returncode": -1}


def _find_source_files(code_path: str) -> list[str]:
    """Find Python source files (not test files) in the project."""
    path = Path(code_path)
    return [
        str(f) for f in path.rglob("*.py")
        if f.is_file()
        and not f.name.startswith("test_")
        and not f.name.endswith("_test.py")
        and "__pycache__" not in str(f)
    ]


def _find_test_files(code_path: str) -> list[str]:
    """Find existing test files."""
    path = Path(code_path)
    return [
        str(f) for f in path.rglob("*.py")
        if f.is_file()
        and (f.name.startswith("test_") or f.name.endswith("_test.py"))
    ]


class QAWorker(CancellableWorker):
    """Worker that runs pytest with coverage and iteratively improves test coverage."""

    async def execute(self, event_callback: Callable) -> WorkerResult:
        """Execute QA: run coverage, generate tests if needed, loop until 80%."""
        try:
            event_callback({"type": "worker_start", "worker_id": self.worker_id, "task": self.task["title"]})

            code_path = self.task.get("workspace_code_path", "")
            if not code_path or not Path(code_path).exists():
                logger.warning(f"[qa] No code path available: {code_path}")
                return WorkerResult(
                    status="COMPLETED",
                    files_written={},
                    sanitization_warnings={},
                    output_summary="QA skipped — no code path available",
                )

            source_files = _find_source_files(code_path)
            if not source_files:
                return WorkerResult(
                    status="COMPLETED",
                    files_written={},
                    sanitization_warnings={},
                    output_summary="QA skipped — no Python source files found",
                )

            # Check if pytest is available
            try:
                subprocess.run(["python3", "-m", "pytest", "--version"], capture_output=True, timeout=10)
            except Exception:
                return WorkerResult(
                    status="COMPLETED",
                    files_written={},
                    sanitization_warnings={},
                    output_summary="QA skipped — pytest not available",
                )

            files_written = {}
            final_coverage = 0.0
            final_passed = False

            for iteration in range(1, _MAX_ITERATIONS + 1):
                self.check_cancellation()
                logger.info(f"[qa] Iteration {iteration}/{_MAX_ITERATIONS}")
                event_callback({
                    "type": "qa_iteration",
                    "worker_id": self.worker_id,
                    "iteration": iteration,
                })

                cov_result = _run_pytest_coverage(code_path)
                final_coverage = cov_result["coverage_pct"]
                final_passed = cov_result["passed"]

                logger.info(f"[qa] Coverage: {final_coverage:.1f}% (target: {_COVERAGE_TARGET}%)")
                event_callback({
                    "type": "qa_coverage",
                    "worker_id": self.worker_id,
                    "coverage_pct": final_coverage,
                    "passed": final_passed,
                })

                if final_coverage >= _COVERAGE_TARGET:
                    logger.info(f"[qa] Coverage target reached: {final_coverage:.1f}% ✓")
                    break

                if iteration == _MAX_ITERATIONS:
                    logger.warning(f"[qa] Max iterations reached, coverage: {final_coverage:.1f}%")
                    break

                # Generate additional tests for uncovered code
                test_content = await self._generate_tests(
                    source_files=source_files,
                    uncovered=cov_result["uncovered"],
                    existing_output=cov_result["output"],
                    code_path=code_path,
                    iteration=iteration,
                )

                if test_content:
                    test_file_path = Path(code_path) / f"test_qa_generated_{iteration}.py"
                    test_file_path.write_text(test_content, encoding="utf-8")
                    files_written[str(test_file_path)] = test_content
                    logger.info(f"[qa] Wrote test file: {test_file_path.name}")
                else:
                    logger.warning("[qa] LLM returned no test content — stopping iterations")
                    break

            summary = (
                f"QA complete: {final_coverage:.1f}% coverage "
                f"({'PASSED' if final_coverage >= _COVERAGE_TARGET else 'BELOW TARGET'}), "
                f"{len(files_written)} test file(s) generated"
            )
            logger.info(f"[qa] {summary}")
            event_callback({"type": "qa_complete", "worker_id": self.worker_id, "summary": summary})

            return WorkerResult(
                status="COMPLETED",
                files_written=files_written,
                sanitization_warnings={},
                output_summary=summary,
            )

        except WorkerCancelled:
            event_callback({"type": "worker_cancelled", "worker_id": self.worker_id})
            return WorkerResult(status="CANCELLED", files_written={}, sanitization_warnings={}, partial=True)

        except Exception as e:
            logger.error(f"[qa] QAWorker failed: {e}", exc_info=True)
            return WorkerResult(
                status="FAILED",
                files_written={},
                sanitization_warnings={},
                error_message=str(e),
            )

    async def _generate_tests(
        self,
        source_files: list[str],
        uncovered: dict[str, list[int]],
        existing_output: str,
        code_path: str,
        iteration: int,
    ) -> str:
        """Ask LLM to write pytest tests for uncovered code."""
        # Build context: show source files with uncovered lines highlighted
        file_contexts = []
        for src_file in source_files[:5]:  # cap to avoid token bloat
            try:
                content = Path(src_file).read_text(encoding="utf-8", errors="replace")
                rel_name = Path(src_file).name
                missing_lines = uncovered.get(rel_name, [])
                if missing_lines:
                    # Annotate uncovered lines
                    lines = content.splitlines()
                    annotated = []
                    for i, line in enumerate(lines, 1):
                        marker = " # ← UNCOVERED" if i in missing_lines else ""
                        annotated.append(f"{i:4}: {line}{marker}")
                    file_contexts.append(
                        f"### {rel_name} (uncovered lines: {missing_lines[:20]})\n"
                        + "\n".join(annotated[:80])
                    )
                else:
                    file_contexts.append(f"### {rel_name}\n{content[:500]}")
            except Exception:
                pass

        system = (
            "You are a senior QA engineer writing pytest tests. "
            "Write tests that cover the UNCOVERED lines marked with '← UNCOVERED'. "
            "Use pytest fixtures, parametrize where appropriate. "
            "Return ONLY valid Python code — no markdown fences, no explanation. "
            "Start with 'import pytest' and necessary imports."
        )

        user = (
            f"Iteration {iteration}: Current coverage is below {_COVERAGE_TARGET}%.\n\n"
            f"Source files with uncovered lines:\n\n"
            + "\n\n".join(file_contexts)
            + f"\n\nPrevious test output:\n{existing_output[:500]}\n\n"
            "Write pytest tests to cover the uncovered lines. "
            "Return only the Python test code."
        )

        try:
            response = await self.call_llm(system, [{"role": "user", "content": user}], max_tokens=2000)
            # Strip markdown fences if present
            response = re.sub(r"^```(?:python)?\s*", "", response.strip())
            response = re.sub(r"\s*```$", "", response)
            return response.strip()
        except Exception as e:
            logger.warning(f"[qa] Test generation failed: {e}")
            return ""
