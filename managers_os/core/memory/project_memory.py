"""ProjectMemory — persistent cross-session memory for a project.

Why: when a user comes back to a project the next day, Foreman has no memory
of what was built, what decisions were made, or what errors were encountered.
ProjectMemory stores all of this so the Brain can pick up exactly where it left off.

Storage: workspace/<project_id>/.foreman/project_memory.json
Format: append-only session records, each with decisions, errors, and architecture choices.

On new session for same project: Brain reads project_memory.json and injects
a "PREVIOUS SESSION HISTORY" block into its context, so it understands the
full history without being told again.

T6-2 additions:
  - features_added: list of feature descriptions added per session
  - git_commits: list of {hash, message, files} from git log
  - refactor_history: list of refactor steps applied
  - ingest_existing(): scan an existing codebase and build initial memory
  - get_feature_context(): returns what features exist so Brain doesn't re-add them
  - get_git_history(): reads actual git log to reconstruct what was built
"""

import json
import logging
import subprocess
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class GitCommitRecord:
    """A single git commit in the project history."""
    hash: str
    message: str
    author: str
    timestamp: float
    files_changed: list[str] = field(default_factory=list)


@dataclass
class SessionRecord:
    """Record of a single session's work on a project."""
    session_id: str
    started_at: float
    completed_at: float = 0.0
    description: str = ""
    tasks_completed: list[str] = field(default_factory=list)
    tasks_failed: list[str] = field(default_factory=list)
    files_created: list[str] = field(default_factory=list)
    architecture_decisions: list[str] = field(default_factory=list)
    errors_encountered: list[str] = field(default_factory=list)
    fixes_applied: list[str] = field(default_factory=list)
    language: str = "python_backend"
    total_cost_usd: float = 0.0
    # T6-2: Long-horizon additions
    features_added: list[str] = field(default_factory=list)
    git_commits: list[dict] = field(default_factory=list)
    refactor_steps_applied: list[str] = field(default_factory=list)


class ProjectMemory:
    """Persistent cross-session memory for a project.

    Usage:
        mem = ProjectMemory(project_id, workspace_path)
        # At session start:
        context = mem.get_context_for_brain()  # inject into Brain prompt
        # At session end:
        mem.save_session(session_record)

        # For existing codebases (T6-2):
        mem.ingest_existing(code_path)  # scan existing project
        features = mem.get_feature_context()  # what already exists
    """

    def __init__(self, project_id: str, workspace_path: str):
        self.project_id = project_id
        self._path = Path(workspace_path) / project_id / ".foreman" / "project_memory.json"
        self._sessions: list[SessionRecord] = []
        self._ingested_features: list[str] = []  # T6-2: features from existing codebase
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self._sessions = [SessionRecord(**s) for s in data.get("sessions", [])]
            self._ingested_features = data.get("ingested_features", [])
            logger.info(f"[project-memory] Loaded {len(self._sessions)} past sessions for {self.project_id}")
        except Exception as e:
            logger.warning(f"[project-memory] Could not load: {e} — starting fresh")
            self._sessions = []
            self._ingested_features = []

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            data = {
                "project_id": self.project_id,
                "sessions": [asdict(s) for s in self._sessions],
                "ingested_features": self._ingested_features,
            }
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except Exception as e:
            logger.error(f"[project-memory] Save failed: {e}")

    def save_session(self, record: SessionRecord) -> None:
        """Append a completed session record."""
        record.completed_at = time.time()
        self._sessions.append(record)
        # Keep last 20 sessions to avoid unbounded growth
        if len(self._sessions) > 20:
            self._sessions = self._sessions[-20:]
        self._save()
        logger.info(f"[project-memory] Saved session {record.session_id} for {self.project_id}")

    def get_context_for_brain(self) -> str:
        """Return a formatted string summarizing past sessions for Brain injection.

        Returns "" if no past sessions exist (first run).
        Includes ingested features from existing codebase (T6-2).
        """
        lines = []

        # T6-2: Ingested features from existing codebase
        if self._ingested_features:
            lines.append("EXISTING CODEBASE FEATURES (already implemented — do NOT re-implement):")
            for feat in self._ingested_features[:20]:
                lines.append(f"  ✓ {feat}")
            lines.append("")

        if not self._sessions:
            return "\n".join(lines) if lines else ""

        lines.append("PREVIOUS SESSION HISTORY FOR THIS PROJECT:")
        for i, s in enumerate(self._sessions[-5:], 1):  # last 5 sessions
            lines.append(f"\nSession {i} ({s.description[:60]}):")
            if s.tasks_completed:
                lines.append(f"  Completed: {', '.join(s.tasks_completed[:5])}")
            if s.features_added:
                lines.append(f"  Features added: {', '.join(s.features_added[:5])}")
            if s.files_created:
                lines.append(f"  Files created: {', '.join(s.files_created[:8])}")
            if s.architecture_decisions:
                lines.append(f"  Architecture: {'; '.join(s.architecture_decisions[:3])}")
            if s.errors_encountered:
                lines.append(f"  Known errors: {'; '.join(s.errors_encountered[:3])}")
            if s.fixes_applied:
                lines.append(f"  Fixes applied: {'; '.join(s.fixes_applied[:3])}")
            if s.git_commits:
                lines.append(f"  Git commits: {len(s.git_commits)} commits")

        lines.append("\nDo NOT re-architect what already exists. Build on top of the existing files.")
        return "\n".join(lines)

    def get_feature_context(self) -> str:
        """Return a concise list of all features that already exist.

        Used by Brain to avoid re-implementing existing functionality.
        Combines ingested features + features from all past sessions.
        """
        all_features = list(self._ingested_features)
        for s in self._sessions:
            all_features.extend(s.features_added)

        if not all_features:
            return ""

        # Deduplicate
        seen = set()
        unique = []
        for f in all_features:
            key = f.lower().strip()
            if key not in seen:
                seen.add(key)
                unique.append(f)

        return "FEATURES ALREADY IMPLEMENTED:\n" + "\n".join(f"  • {f}" for f in unique[:30])

    def get_git_history(self, code_path: str, max_commits: int = 20) -> list[GitCommitRecord]:
        """Read actual git log from the project directory.

        Why: git log is the ground truth of what was built. Even if session
        records are incomplete, git history tells us exactly what changed.
        """
        try:
            result = subprocess.run(
                ["git", "log", f"--max-count={max_commits}", "--pretty=format:%H|%s|%an|%at", "--name-only"],
                cwd=code_path,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode != 0:
                return []

            commits = []
            current_commit = None
            for line in result.stdout.splitlines():
                if "|" in line and len(line.split("|")) == 4:
                    # New commit header
                    parts = line.split("|")
                    current_commit = GitCommitRecord(
                        hash=parts[0][:8],
                        message=parts[1],
                        author=parts[2],
                        timestamp=float(parts[3]),
                        files_changed=[],
                    )
                    commits.append(current_commit)
                elif line.strip() and current_commit is not None:
                    current_commit.files_changed.append(line.strip())

            return commits
        except Exception as e:
            logger.debug(f"[project-memory] git log failed: {e}")
            return []

    def ingest_existing(self, code_path: str, registry=None) -> list[str]:
        """Scan an existing codebase and extract feature descriptions.

        This is the "wake up" function for T6-2. When Foreman is pointed at
        an existing project, it reads the code and builds a feature inventory
        so it knows what already exists before adding anything new.

        Uses AST analysis + git history + file structure to infer features.
        Returns list of feature strings.
        """
        path = Path(code_path)
        if not path.exists():
            logger.warning(f"[project-memory] Code path does not exist: {code_path}")
            return []

        features = []

        # 1. Infer features from file structure
        features.extend(self._infer_features_from_structure(path))

        # 2. Infer features from git history
        git_commits = self.get_git_history(code_path)
        for commit in git_commits:
            msg = commit.message.strip()
            if msg and not msg.startswith("Merge") and len(msg) > 5:
                features.append(f"[git] {msg}")

        # 3. Infer features from AST (function/class names)
        features.extend(self._infer_features_from_ast(path))

        # Deduplicate and store
        seen = set()
        unique = []
        for f in features:
            key = f.lower().strip()
            if key not in seen:
                seen.add(key)
                unique.append(f)

        self._ingested_features = unique[:50]  # cap at 50
        self._save()
        logger.info(f"[project-memory] Ingested {len(self._ingested_features)} features from {code_path}")
        return self._ingested_features

    def _infer_features_from_structure(self, path: Path) -> list[str]:
        """Infer features from directory/file structure."""
        features = []
        _SKIP = {"__pycache__", ".git", "node_modules", "venv", ".venv"}

        for item in path.rglob("*"):
            if any(skip in item.parts for skip in _SKIP):
                continue
            if item.is_file() and item.suffix == ".py":
                name = item.stem
                # Convert snake_case to readable feature
                readable = name.replace("_", " ").title()
                if name not in ("__init__", "conftest", "setup", "manage"):
                    features.append(f"Module: {readable} ({item.name})")

        return features[:20]

    def _infer_features_from_ast(self, path: Path) -> list[str]:
        """Infer features from function/class names via AST."""
        features = []
        try:
            from managers_os.core.brain.ast_analyzer import ASTAnalyzer
            analyzer = ASTAnalyzer()

            py_files = [
                str(f) for f in path.rglob("*.py")
                if not any(skip in f.parts for skip in {"__pycache__", ".git", "venv", ".venv"})
            ][:30]

            for fp in py_files:
                result = analyzer.analyze_file(fp)
                for cls in result.get("classes", []):
                    features.append(f"Class: {cls['name']} in {Path(fp).name}")
                for fn in result.get("functions", []):
                    if not fn["name"].startswith("_"):  # skip private
                        features.append(f"Function: {fn['name']}() in {Path(fp).name}")

        except Exception as e:
            logger.debug(f"[project-memory] AST ingest failed: {e}")

        return features[:30]

    def record_architecture_decision(self, decision: str) -> None:
        """Record an architecture decision made during the current session."""
        if not hasattr(self, "_current_decisions"):
            self._current_decisions: list[str] = []
        self._current_decisions.append(decision)

    def record_feature_added(self, feature: str) -> None:
        """Record a feature added during the current session."""
        if not hasattr(self, "_current_features"):
            self._current_features: list[str] = []
        self._current_features.append(feature)

    def build_session_record(
        self,
        session_id: str,
        description: str,
        tasks: list[dict],
        language: str = "python_backend",
        cost: float = 0.0,
        code_path: str = "",
    ) -> SessionRecord:
        """Build a SessionRecord from completed tasks.

        T6-2: Also reads git commits made during this session.
        """
        completed = [t["title"] for t in tasks if t.get("status") == "completed"]
        failed = [t["title"] for t in tasks if t.get("status") == "failed"]

        # Collect all files created
        files = []
        for t in tasks:
            files.extend(t.get("files_owned", []))

        # T6-2: Read git commits from this session
        git_commits = []
        if code_path:
            commits = self.get_git_history(code_path, max_commits=10)
            git_commits = [asdict(c) for c in commits]

        return SessionRecord(
            session_id=session_id,
            started_at=time.time(),
            description=description,
            tasks_completed=completed,
            tasks_failed=failed,
            files_created=list(set(files)),
            architecture_decisions=getattr(self, "_current_decisions", []),
            features_added=getattr(self, "_current_features", []),
            git_commits=git_commits,
            language=language,
            total_cost_usd=cost,
        )



    # ── C-1: autoDream Memory Consolidation ──────────────────────────────────

    def _load_meta(self) -> dict:
        """Load dream metadata (last run time, sessions since last run)."""
        meta_path = self._path.parent / "dream_meta.json"
        if meta_path.exists():
            try:
                return json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _save_meta(self, meta: dict) -> None:
        """Save dream metadata atomically."""
        meta_path = self._path.parent / "dream_meta.json"
        try:
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = meta_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            tmp.replace(meta_path)
        except Exception as e:
            logger.warning(f"[auto-dream] Meta save failed: {e}")

    def increment_session_count(self) -> None:
        """Increment the sessions-since-last-dream counter. Call after each session save."""
        meta = self._load_meta()
        meta["sessions_since_dream"] = meta.get("sessions_since_dream", 0) + 1
        self._save_meta(meta)

    async def auto_dream(self, registry=None, force: bool = False) -> dict:
        """Four-phase memory consolidation (C-1: autoDream pattern from Claude Code).

        Trigger conditions (both must be true, unless force=True):
          - 24+ hours since last consolidation
          - 5+ sessions since last consolidation

        Why dual gate: prevents unnecessary runs on low-activity projects while
        ensuring regular cleanup on active ones. Claude Code observed one case
        consolidating 913 sessions in ~8-9 minutes.

        Returns: {"consolidated": bool, "sessions_processed": int, "duration_s": float}
        """
        meta = self._load_meta()
        last_dream = meta.get("last_dream_at", 0)
        sessions_since_dream = meta.get("sessions_since_dream", 0)
        hours_elapsed = (time.time() - last_dream) / 3600

        if not force and (hours_elapsed < 24 or sessions_since_dream < 5):
            return {
                "consolidated": False,
                "reason": f"Conditions not met ({hours_elapsed:.1f}h elapsed, {sessions_since_dream} sessions since last dream)",
            }

        start = time.time()

        # Phase 1: Orientation — read all session records
        all_sessions = self._sessions.copy()
        logger.info(f"[auto-dream] Phase 1: Orientation — {len(all_sessions)} sessions")

        # Phase 2: Signal gathering — find recurring themes and important decisions
        recurring_themes: dict[str, int] = {}
        all_decisions: list[str] = []

        for s in all_sessions:
            for feat in s.features_added:
                key = feat.lower().strip()
                recurring_themes[key] = recurring_themes.get(key, 0) + 1
            all_decisions.extend(s.architecture_decisions)

        logger.info(f"[auto-dream] Phase 2: Signal — {len(recurring_themes)} themes, {len(all_decisions)} decisions")

        # Phase 3: Consolidation
        # 3a: Deduplicate ingested features (remove contradictions)
        seen: set[str] = set()
        clean_features: list[str] = []
        for feat in self._ingested_features:
            key = feat.lower().strip()
            if key not in seen:
                seen.add(key)
                clean_features.append(feat)

        # 3b: Promote recurring themes (seen 3+ times = verified fact)
        consolidated_facts = [
            f"[verified-recurring] {theme}"
            for theme, count in recurring_themes.items()
            if count >= 3
        ]

        # 3c: Prune oldest sessions — keep last 10 (like keeping MEMORY.md under 200 lines)
        if len(all_sessions) > 10:
            pruned_count = len(all_sessions) - 10
            all_sessions = all_sessions[-10:]
            logger.info(f"[auto-dream] Phase 3: Pruned {pruned_count} old sessions")

        logger.info(f"[auto-dream] Phase 3: Consolidation — {len(consolidated_facts)} verified facts")

        # Phase 4: Prune and index
        self._sessions = all_sessions
        self._ingested_features = clean_features[:50]  # our "200 line" equivalent

        # Add consolidated facts as ingested features
        for fact in consolidated_facts[:10]:
            if fact not in self._ingested_features:
                self._ingested_features.append(fact)

        # Update meta
        meta["last_dream_at"] = time.time()
        meta["sessions_since_dream"] = 0
        meta["total_dreams"] = meta.get("total_dreams", 0) + 1
        self._save_meta(meta)
        self._save()

        duration = time.time() - start
        logger.info(
            f"[auto-dream] Complete: {len(all_sessions)} sessions, "
            f"{len(self._ingested_features)} features, "
            f"{len(consolidated_facts)} verified facts in {duration:.1f}s"
        )
        return {
            "consolidated": True,
            "sessions_processed": len(all_sessions),
            "features_after": len(self._ingested_features),
            "verified_facts": len(consolidated_facts),
            "duration_s": round(duration, 2),
        }

    def append_to_daily_log(self, entry: str) -> None:
        """Append a raw observation to today's append-only log file (KAIROS pattern).

        Why: rewriting the full memory JSON on every event is expensive.
        Append-only logs are O(1) writes. auto_dream distills them periodically.
        """
        from datetime import datetime
        now = datetime.now()
        log_dir = self._path.parent / "logs" / str(now.year) / f"{now.month:02d}"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{now.strftime('%Y-%m-%d')}.md"
        timestamp = now.strftime("%H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n## {timestamp}\n{entry}\n")
