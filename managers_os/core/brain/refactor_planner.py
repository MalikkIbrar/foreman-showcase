"""RefactorPlanner — ingest an existing codebase, generate a health report,
and plan incremental Git-checkpointed refactors.

Pipeline:
  1. Ingest: scan the target directory, build AST dependency graph
  2. Health Report: score each file on complexity, coupling, duplication
  3. Refactor Plan: order changes by risk (low-risk first), each with a
     Git checkpoint so any step can be rolled back
  4. Execute: apply one refactor at a time via CoderWorker, commit after each

Health metrics per file:
  - complexity_score: cyclomatic complexity proxy (number of branches)
  - coupling_score: number of files that import this file (fan-in)
  - size_score: lines of code (>300 = high)
  - duplication_score: TF-IDF similarity to other files (>0.7 = likely duplicate)
  - overall_risk: weighted sum → LOW / MEDIUM / HIGH

Refactor types:
  - extract_function: long function → smaller functions
  - extract_module: large file → split into modules
  - rename_symbol: unclear name → descriptive name
  - remove_duplication: duplicate logic → shared utility
  - add_type_hints: untyped function → typed
  - add_docstring: undocumented function → documented
"""

import json
import logging
import re
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", "target", ".next"}
_MAX_FILES = 200  # cap to avoid huge analysis on massive codebases


@dataclass
class FileHealthScore:
    """Health metrics for a single file."""
    file_path: str
    lines: int = 0
    functions: int = 0
    classes: int = 0
    complexity_score: float = 0.0   # 0-10: branch density
    coupling_score: float = 0.0     # 0-10: fan-in (how many files import this)
    size_score: float = 0.0         # 0-10: lines of code
    duplication_score: float = 0.0  # 0-10: similarity to other files
    overall_risk: str = "LOW"       # LOW / MEDIUM / HIGH
    issues: list[str] = field(default_factory=list)


@dataclass
class RefactorStep:
    """A single refactoring action with rollback checkpoint."""
    step_id: str
    file_path: str
    refactor_type: str          # extract_function, extract_module, rename_symbol, etc.
    description: str            # human-readable: "Extract DB connection logic into db_utils.py"
    rationale: str              # why: "database.py is 450 lines, violates SRP"
    risk_level: str             # LOW / MEDIUM / HIGH
    estimated_tokens: int       # rough LLM cost estimate
    checkpoint_branch: str      # git branch name for rollback: "refactor/step-001"
    depends_on: list[str] = field(default_factory=list)  # step_ids that must run first


@dataclass
class RefactorPlan:
    """Complete refactoring plan for a codebase."""
    target_path: str
    generated_at: float
    files_analyzed: int
    health_scores: list[FileHealthScore]
    steps: list[RefactorStep]
    summary: str
    estimated_total_tokens: int


class RefactorPlanner:
    """Analyze a codebase and generate an incremental refactoring plan.

    Usage:
        planner = RefactorPlanner(registry)
        plan = await planner.analyze("/path/to/project")
        report = planner.format_health_report(plan)
        # Execute step by step:
        for step in plan.steps:
            await planner.execute_step(step, plan.target_path)
    """

    def __init__(self, registry=None):
        self.registry = registry

    async def analyze(self, target_path: str) -> RefactorPlan:
        """Full analysis pipeline: scan → score → plan.

        Args:
            target_path: absolute path to the codebase to analyze

        Returns:
            RefactorPlan with health scores and ordered refactor steps
        """
        path = Path(target_path)
        if not path.exists():
            raise ValueError(f"Target path does not exist: {target_path}")

        logger.info(f"[refactor] Analyzing codebase: {target_path}")

        # Step 1: Collect Python files
        py_files = self._collect_files(path)
        logger.info(f"[refactor] Found {len(py_files)} Python files")

        # Step 2: Build AST dependency graph
        from managers_os.core.brain.ast_analyzer import ASTAnalyzer
        analyzer = ASTAnalyzer()
        graph = analyzer.build_dependency_graph([str(f) for f in py_files])

        # Step 3: Compute fan-in (how many files import each file)
        fan_in: dict[str, int] = {}
        for edge in graph.get("edges", []):
            target = edge.get("to", "")
            fan_in[target] = fan_in.get(target, 0) + 1

        # Step 4: Score each file
        health_scores = []
        file_contents: dict[str, str] = {}
        for fp in py_files:
            try:
                content = fp.read_text(encoding="utf-8", errors="replace")
                file_contents[str(fp)] = content
                score = self._score_file(str(fp), content, fan_in)
                health_scores.append(score)
            except Exception as e:
                logger.warning(f"[refactor] Could not score {fp}: {e}")

        # Step 5: Compute duplication scores using TF-IDF
        self._compute_duplication_scores(health_scores, file_contents)

        # Step 6: Finalize risk levels
        for score in health_scores:
            score.overall_risk = self._compute_risk(score)

        # Step 7: Generate refactor steps (LLM-assisted for complex cases)
        steps = await self._generate_steps(health_scores, file_contents, graph)

        # Step 8: Build summary
        high_risk = sum(1 for s in health_scores if s.overall_risk == "HIGH")
        medium_risk = sum(1 for s in health_scores if s.overall_risk == "MEDIUM")
        total_tokens = sum(s.estimated_tokens for s in steps)

        summary = (
            f"Analyzed {len(py_files)} files. "
            f"Risk: {high_risk} HIGH, {medium_risk} MEDIUM, {len(py_files)-high_risk-medium_risk} LOW. "
            f"Planned {len(steps)} refactor steps (~{total_tokens} tokens)."
        )

        plan = RefactorPlan(
            target_path=str(path),
            generated_at=time.time(),
            files_analyzed=len(py_files),
            health_scores=sorted(health_scores, key=lambda s: {"HIGH": 0, "MEDIUM": 1, "LOW": 2}[s.overall_risk]),
            steps=steps,
            summary=summary,
            estimated_total_tokens=total_tokens,
        )

        logger.info(f"[refactor] {summary}")
        return plan

    def format_health_report(self, plan: RefactorPlan) -> str:
        """Format the health report as a human-readable string."""
        lines = [
            f"# Code Health Report",
            f"Target: {plan.target_path}",
            f"Files analyzed: {plan.files_analyzed}",
            f"Summary: {plan.summary}",
            "",
            "## Files by Risk Level",
            "",
        ]

        for score in plan.health_scores:
            rel = Path(score.file_path).name
            risk_icon = {"HIGH": "🔴", "MEDIUM": "🟡", "LOW": "🟢"}[score.overall_risk]
            lines.append(
                f"{risk_icon} {rel} — {score.lines} lines, "
                f"complexity={score.complexity_score:.1f}, "
                f"coupling={score.coupling_score:.1f}"
            )
            for issue in score.issues[:3]:
                lines.append(f"   • {issue}")

        lines.extend([
            "",
            f"## Refactor Plan ({len(plan.steps)} steps)",
            "",
        ])

        for i, step in enumerate(plan.steps, 1):
            rel = Path(step.file_path).name
            lines.append(
                f"{i}. [{step.risk_level}] {step.refactor_type} in {rel}: {step.description}"
            )
            lines.append(f"   Rationale: {step.rationale}")
            lines.append(f"   Checkpoint: {step.checkpoint_branch}")

        return "\n".join(lines)

    def save_plan(self, plan: RefactorPlan, output_path: str) -> None:
        """Save the refactor plan to a JSON file."""
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "target_path": plan.target_path,
            "generated_at": plan.generated_at,
            "files_analyzed": plan.files_analyzed,
            "summary": plan.summary,
            "estimated_total_tokens": plan.estimated_total_tokens,
            "health_scores": [asdict(s) for s in plan.health_scores],
            "steps": [asdict(s) for s in plan.steps],
        }
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        logger.info(f"[refactor] Plan saved to {output_path}")

    async def execute_step(
        self,
        step: RefactorStep,
        target_path: str,
        registry=None,
        event_callback=None,
    ) -> bool:
        """Execute a single refactor step with Git checkpoint.

        Creates a checkpoint branch before making changes so the step
        can be rolled back with: git checkout <checkpoint_branch>

        Returns True if step succeeded, False otherwise.
        """
        from managers_os.core.brain.git_manager import GitManager

        gm = GitManager(target_path)
        if not gm.init_repo():
            logger.warning("[refactor] Git not available — executing without checkpoint")
        else:
            # Create checkpoint branch before making changes
            ok, _ = gm._run(["checkout", "-b", step.checkpoint_branch])
            if ok:
                logger.info(f"[refactor] Created checkpoint branch: {step.checkpoint_branch}")
            else:
                # Branch may already exist — just log and continue
                logger.warning(f"[refactor] Could not create checkpoint branch: {step.checkpoint_branch}")

        # Build the refactor instruction for CoderWorker
        instruction = self._build_refactor_instruction(step)

        if event_callback:
            event_callback({
                "type": "refactor_step_start",
                "step_id": step.step_id,
                "description": step.description,
                "file": step.file_path,
            })

        # Use CoderWorker to apply the refactor
        try:
            reg = registry or self.registry
            if reg is None:
                logger.warning("[refactor] No registry — cannot execute step via LLM")
                return False

            from managers_os.core.workers.coder_worker import CoderWorker
            from managers_os.core.memory.file_lock_manager import FileLockManager
            from managers_os.core.security.audit_logger import AuditLogger

            # Minimal task dict for CoderWorker
            task = {
                "id": step.step_id,
                "title": step.description,
                "description": instruction,
                "files_owned": [step.file_path],
                "files_owned_full_paths": [step.file_path],
                "workspace_code_path": target_path,
                "session_id": "refactor",
                "acceptance_criteria": f"Apply {step.refactor_type} as described. All tests must still pass.",
                "spec_constraints": [f"Refactor type: {step.refactor_type}", "Do not change external API"],
            }

            lock_mgr = FileLockManager(str(Path(target_path) / ".locks"))
            audit = AuditLogger("refactor", target_path)
            worker = CoderWorker(
                worker_id=step.step_id,
                task=task,
                registry=reg,
                lock_manager=lock_mgr,
                audit_logger=audit,
            )

            cb = event_callback or (lambda e: None)
            result = await worker.execute(cb)

            if result.status == "COMPLETED":
                # Commit the refactor
                gm.commit_task(step.step_id, step.description, list(result.files_written.keys()))
                logger.info(f"[refactor] Step {step.step_id} completed and committed")
                if event_callback:
                    event_callback({"type": "refactor_step_complete", "step_id": step.step_id})
                return True
            else:
                logger.warning(f"[refactor] Step {step.step_id} failed: {result.error_message}")
                # Rollback to checkpoint
                gm._run(["checkout", "main"])
                gm._run(["branch", "-D", step.checkpoint_branch])
                if event_callback:
                    event_callback({
                        "type": "refactor_step_failed",
                        "step_id": step.step_id,
                        "error": result.error_message,
                    })
                return False

        except Exception as e:
            logger.error(f"[refactor] Step execution error: {e}", exc_info=True)
            return False

    # ── Private helpers ───────────────────────────────────────────────────────

    def _collect_files(self, path: Path) -> list[Path]:
        """Collect Python files, skipping noise directories."""
        files = []
        for f in path.rglob("*.py"):
            if any(skip in f.parts for skip in _SKIP_DIRS):
                continue
            if f.is_file():
                files.append(f)
        return sorted(files)[:_MAX_FILES]

    def _score_file(self, file_path: str, content: str, fan_in: dict[str, int]) -> FileHealthScore:
        """Compute health metrics for a single file."""
        lines = content.splitlines()
        score = FileHealthScore(file_path=file_path, lines=len(lines))
        issues = []

        # Count functions and classes
        score.functions = len(re.findall(r"^\s*(?:async\s+)?def\s+\w+", content, re.MULTILINE))
        score.classes = len(re.findall(r"^\s*class\s+\w+", content, re.MULTILINE))

        # Complexity: count branches (if/elif/for/while/except/with)
        branch_count = len(re.findall(
            r"^\s*(?:if|elif|for|while|except|with)\b", content, re.MULTILINE
        ))
        score.complexity_score = min(10.0, branch_count / max(score.functions, 1) * 2)
        if score.complexity_score > 6:
            issues.append(f"High cyclomatic complexity ({branch_count} branches)")

        # Coupling: fan-in from dependency graph
        fi = fan_in.get(file_path, 0)
        score.coupling_score = min(10.0, fi * 1.5)
        if fi > 5:
            issues.append(f"High fan-in: {fi} files import this")

        # Size
        score.size_score = min(10.0, len(lines) / 50)
        if len(lines) > 300:
            issues.append(f"Large file: {len(lines)} lines (consider splitting)")

        # Long functions
        long_fns = self._find_long_functions(content)
        if long_fns:
            issues.append(f"Long functions: {', '.join(long_fns[:3])}")

        # Missing type hints
        untyped = len(re.findall(r"def\s+\w+\([^)]*\)\s*:", content))
        typed = len(re.findall(r"def\s+\w+\([^)]*\)\s*->\s*\w+", content))
        if untyped > 3 and typed / max(untyped, 1) < 0.3:
            issues.append(f"Missing type hints ({untyped - typed}/{untyped} functions untyped)")

        score.issues = issues
        return score

    def _find_long_functions(self, content: str, threshold: int = 50) -> list[str]:
        """Find function names that exceed the line threshold."""
        long_fns = []
        lines = content.splitlines()
        current_fn = None
        fn_start = 0
        indent_level = 0

        for i, line in enumerate(lines):
            m = re.match(r"^(\s*)(?:async\s+)?def\s+(\w+)", line)
            if m:
                if current_fn and (i - fn_start) > threshold:
                    long_fns.append(current_fn)
                current_fn = m.group(2)
                fn_start = i
                indent_level = len(m.group(1))

        if current_fn and (len(lines) - fn_start) > threshold:
            long_fns.append(current_fn)

        return long_fns

    def _compute_duplication_scores(
        self, scores: list[FileHealthScore], contents: dict[str, str]
    ) -> None:
        """Compute pairwise TF-IDF similarity and flag duplicates."""
        if len(scores) < 2:
            return
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.metrics.pairwise import cosine_similarity
            import numpy as np

            paths = [s.file_path for s in scores]
            texts = [contents.get(p, "") for p in paths]

            vec = TfidfVectorizer(max_features=500, stop_words="english")
            matrix = vec.fit_transform(texts)
            sims = cosine_similarity(matrix)

            for i, score in enumerate(scores):
                # Max similarity to any OTHER file
                row = sims[i].copy()
                row[i] = 0  # exclude self
                max_sim = float(np.max(row))
                score.duplication_score = min(10.0, max_sim * 10)
                if max_sim > 0.7:
                    j = int(np.argmax(row))
                    other = Path(paths[j]).name
                    score.issues.append(f"High similarity ({max_sim:.0%}) with {other}")
        except ImportError:
            pass  # sklearn not available

    def _compute_risk(self, score: FileHealthScore) -> str:
        """Compute overall risk level from individual scores."""
        weighted = (
            score.complexity_score * 0.35 +
            score.coupling_score * 0.30 +
            score.size_score * 0.20 +
            score.duplication_score * 0.15
        )
        if weighted >= 6.0:
            return "HIGH"
        if weighted >= 3.5:
            return "MEDIUM"
        return "LOW"

    async def _generate_steps(
        self,
        health_scores: list[FileHealthScore],
        file_contents: dict[str, str],
        graph: dict,
    ) -> list[RefactorStep]:
        """Generate ordered refactor steps, low-risk first.

        Uses heuristics for simple cases (large files, long functions).
        Uses LLM for complex cases (architectural issues, duplication).
        """
        steps = []
        step_num = 0

        # Sort: LOW risk first (safer to refactor), HIGH risk last
        sorted_scores = sorted(
            health_scores,
            key=lambda s: {"LOW": 0, "MEDIUM": 1, "HIGH": 2}[s.overall_risk]
        )

        for score in sorted_scores:
            if score.overall_risk == "LOW" and not score.issues:
                continue  # skip healthy files

            fp = score.file_path
            content = file_contents.get(fp, "")

            # Rule-based steps for common patterns
            file_steps = self._rule_based_steps(score, content, step_num)
            steps.extend(file_steps)
            step_num += len(file_steps)

        # LLM-assisted steps for HIGH risk files (if registry available)
        if self.registry:
            high_risk = [s for s in health_scores if s.overall_risk == "HIGH"]
            for score in high_risk[:3]:  # limit to 3 LLM calls
                llm_steps = await self._llm_generate_steps(score, file_contents.get(score.file_path, ""), step_num)
                steps.extend(llm_steps)
                step_num += len(llm_steps)

        return steps

    def _rule_based_steps(
        self, score: FileHealthScore, content: str, start_num: int
    ) -> list[RefactorStep]:
        """Generate refactor steps using deterministic rules."""
        steps = []
        n = start_num

        # Large file → extract module
        if score.lines > 400 and score.classes > 1:
            steps.append(RefactorStep(
                step_id=f"step_{n:03d}",
                file_path=score.file_path,
                refactor_type="extract_module",
                description=f"Split {Path(score.file_path).name} into focused modules",
                rationale=f"File has {score.lines} lines and {score.classes} classes — violates Single Responsibility",
                risk_level=score.overall_risk,
                estimated_tokens=800,
                checkpoint_branch=f"refactor/step-{n:03d}-extract-module",
            ))
            n += 1

        # Long functions → extract function
        long_fns = self._find_long_functions(content, threshold=40)
        for fn_name in long_fns[:2]:  # max 2 per file
            steps.append(RefactorStep(
                step_id=f"step_{n:03d}",
                file_path=score.file_path,
                refactor_type="extract_function",
                description=f"Break down {fn_name}() into smaller functions",
                rationale=f"{fn_name}() is too long — hard to test and understand",
                risk_level="LOW" if score.coupling_score < 3 else "MEDIUM",
                estimated_tokens=600,
                checkpoint_branch=f"refactor/step-{n:03d}-extract-{fn_name[:20]}",
            ))
            n += 1

        # Missing type hints
        untyped = len(re.findall(r"def\s+\w+\([^)]*\)\s*:", content))
        typed = len(re.findall(r"def\s+\w+\([^)]*\)\s*->\s*\w+", content))
        if untyped > 5 and typed / max(untyped, 1) < 0.2:
            steps.append(RefactorStep(
                step_id=f"step_{n:03d}",
                file_path=score.file_path,
                refactor_type="add_type_hints",
                description=f"Add type hints to {Path(score.file_path).name}",
                rationale=f"Only {typed}/{untyped} functions have type hints — reduces IDE support and safety",
                risk_level="LOW",
                estimated_tokens=400,
                checkpoint_branch=f"refactor/step-{n:03d}-type-hints",
            ))
            n += 1

        return steps

    async def _llm_generate_steps(
        self, score: FileHealthScore, content: str, start_num: int
    ) -> list[RefactorStep]:
        """Use LLM to generate refactor steps for complex HIGH-risk files."""
        if not self.registry or not content:
            return []

        try:
            provider = self.registry.get("brain")
            system = (
                "You are a senior software architect reviewing code for refactoring opportunities. "
                "Given a file's health metrics and content, suggest 1-3 specific refactoring steps. "
                "Return ONLY a JSON array of objects with fields: "
                "refactor_type, description, rationale, risk_level (LOW/MEDIUM/HIGH). "
                "No markdown, no explanation."
            )
            user = (
                f"File: {Path(score.file_path).name}\n"
                f"Lines: {score.lines}, Functions: {score.functions}, Classes: {score.classes}\n"
                f"Issues: {'; '.join(score.issues[:5])}\n\n"
                f"Code (first 1500 chars):\n{content[:1500]}\n\n"
                "Suggest 1-3 refactoring steps as JSON array."
            )
            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                max_tokens=600,
                temperature=0.2,
                timeout=60,
            )
            raw = response.choices[0].message.content.strip()
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
            suggestions = json.loads(raw)

            steps = []
            for i, s in enumerate(suggestions[:3]):
                n = start_num + i
                steps.append(RefactorStep(
                    step_id=f"step_{n:03d}",
                    file_path=score.file_path,
                    refactor_type=s.get("refactor_type", "general"),
                    description=s.get("description", "Refactor"),
                    rationale=s.get("rationale", ""),
                    risk_level=s.get("risk_level", "MEDIUM"),
                    estimated_tokens=700,
                    checkpoint_branch=f"refactor/step-{n:03d}-llm",
                ))
            return steps

        except Exception as e:
            logger.warning(f"[refactor] LLM step generation failed: {e}")
            return []

    def _build_refactor_instruction(self, step: RefactorStep) -> str:
        """Build a detailed instruction string for CoderWorker."""
        return (
            f"REFACTORING TASK: {step.refactor_type}\n\n"
            f"File to refactor: {step.file_path}\n"
            f"What to do: {step.description}\n"
            f"Why: {step.rationale}\n\n"
            f"RULES:\n"
            f"1. Use str_replace for all changes — do NOT rewrite the entire file\n"
            f"2. Preserve all existing public APIs (function signatures, class names)\n"
            f"3. Do not change behavior — only structure\n"
            f"4. Run py_compile after each change to verify syntax\n"
            f"5. If extracting to a new file, update all import statements\n"
        )
