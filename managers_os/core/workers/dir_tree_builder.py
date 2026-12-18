"""DirTreeBuilder — pre-create all project directories before workers start.

Why this exists: CoderWorker sometimes fails with "FileNotFoundError: directory
does not exist" when trying to write to a nested path like routers/users.py
before the routers/ directory has been created. This is especially common in
multi-router FastAPI projects and any project with subdirectories.

DirTreeBuilder reads TASKS.json, extracts all files_owned paths, creates all
parent directories, and touches empty placeholder files. This runs ONCE before
the first worker is dispatched, so every worker can write to its files immediately.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class DirTreeBuilder:
    """Pre-create all directories and placeholder files from TASKS.json."""

    def __init__(self, code_path: Path):
        self.code_path = Path(code_path)

    def build(self, tasks: list[dict]) -> dict:
        """Create all directories and empty placeholder files.

        Args:
            tasks: list of task dicts from TASKS.json

        Returns:
            dict with 'dirs_created' and 'files_touched' counts
        """
        dirs_created = 0
        files_touched = 0
        errors = []

        for task in tasks:
            for rel_path in task.get("files_owned", []):
                # Skip brain docs — workers must never create these
                if Path(rel_path).name.lower() in {
                    "requirements.md", "spec.md", "design.md", "tasks.json"
                }:
                    continue

                full_path = self.code_path / rel_path
                try:
                    # Create parent directories
                    if not full_path.parent.exists():
                        full_path.parent.mkdir(parents=True, exist_ok=True)
                        dirs_created += 1
                        logger.info(f"[dir-tree] Created dir: {full_path.parent.relative_to(self.code_path)}")

                    # Touch placeholder file (empty) so workers can str_replace into it
                    # Only touch if file doesn't already exist (don't overwrite real content)
                    if not full_path.exists():
                        full_path.touch()
                        files_touched += 1
                        logger.debug(f"[dir-tree] Touched: {rel_path}")

                except Exception as e:
                    logger.warning(f"[dir-tree] Could not create {rel_path}: {e}")
                    errors.append(str(e))

        logger.info(
            f"[dir-tree] Built project tree: {dirs_created} dirs created, "
            f"{files_touched} files touched, {len(errors)} errors"
        )
        return {
            "dirs_created": dirs_created,
            "files_touched": files_touched,
            "errors": errors,
        }
