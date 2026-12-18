"""GitManager — auto-commits project code after each Judge-approved task.

Why: gives users a clean git history of how the project was built, one commit
per task. Also enables rollback if a later task breaks something that worked.

Safety:
  - Only runs if git is installed (shutil.which check)
  - Only commits inside the project code directory (never touches Foreman itself)
  - Silently skips if git init fails or any git command fails
  - Never force-pushes or touches remotes
"""

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class GitManager:
    """Manages git auto-commits for generated project code."""

    def __init__(self, project_code_path: str):
        self.code_path = Path(project_code_path)
        self._git_available = shutil.which("git") is not None
        self._initialized = False

    def _run(self, args: list[str], check: bool = False) -> tuple[bool, str]:
        """Run a git command in the project code directory."""
        if not self._git_available:
            return False, "git not available"
        try:
            result = subprocess.run(
                ["git"] + args,
                cwd=str(self.code_path),
                capture_output=True,
                text=True,
                timeout=30,
            )
            output = (result.stdout + result.stderr).strip()
            success = result.returncode == 0
            if not success and check:
                logger.warning(f"[git] Command failed: git {' '.join(args)}: {output[:200]}")
            return success, output
        except Exception as e:
            logger.debug(f"[git] Command error: {e}")
            return False, str(e)

    def init_repo(self) -> bool:
        """Initialize git repo in the project code directory if not already one."""
        if not self._git_available:
            return False

        self.code_path.mkdir(parents=True, exist_ok=True)

        # Check if already a git repo
        ok, _ = self._run(["rev-parse", "--git-dir"])
        if ok:
            self._initialized = True
            return True

        # Init new repo
        ok, out = self._run(["init"])
        if not ok:
            logger.warning(f"[git] Init failed: {out}")
            return False

        # Set identity (required for commits)
        self._run(["config", "user.email", "foreman@ai.local"])
        self._run(["config", "user.name", "FOREMAN"])

        # Create .gitignore
        gitignore = self.code_path / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(
                "__pycache__/\n*.pyc\n*.pyo\n.env\n*.db\n*.sqlite3\n.coverage\n"
                "htmlcov/\n.pytest_cache/\ndist/\nbuild/\n*.egg-info/\n",
                encoding="utf-8",
            )

        self._initialized = True
        logger.info(f"[git] Initialized repo at {self.code_path}")
        return True

    def commit_task(self, task_id: str, task_title: str, files_written: list[str]) -> bool:
        """Stage and commit files written by a completed task.

        Args:
            task_id: e.g. "task_3"
            task_title: e.g. "Users Router Implementation"
            files_written: list of absolute file paths that were written

        Returns:
            True if commit succeeded, False otherwise.
        """
        if not self._git_available:
            return False

        if not self._initialized:
            if not self.init_repo():
                return False

        # Stage only the files owned by this task
        staged = False
        for fp in files_written:
            path = Path(fp)
            if path.exists() and str(path).startswith(str(self.code_path)):
                rel = str(path.relative_to(self.code_path))
                ok, _ = self._run(["add", rel])
                if ok:
                    staged = True

        if not staged:
            # Stage all changes as fallback
            self._run(["add", "."])

        # Check if there's anything to commit
        ok, status = self._run(["status", "--porcelain"])
        if not status.strip():
            logger.debug(f"[git] Nothing to commit for {task_id}")
            return True

        # Commit
        message = f"feat({task_id}): {task_title}"
        ok, out = self._run(["commit", "-m", message])
        if ok:
            logger.info(f"[git] Committed: {message}")
        else:
            logger.warning(f"[git] Commit failed: {out[:200]}")
        return ok

    def get_diff(self, file_path: str) -> str:
        """Get git diff for a specific file (useful for debugging)."""
        if not self._git_available or not self._initialized:
            return ""
        rel = str(Path(file_path).relative_to(self.code_path))
        ok, diff = self._run(["diff", "HEAD", "--", rel])
        return diff if ok else ""
