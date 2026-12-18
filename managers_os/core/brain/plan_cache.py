"""AgenticPlanCache — cache architecture plan templates for similar projects.

Based on Stanford research showing 50% cost reduction and 27% latency reduction
by caching the PLAN STRUCTURE (not the code output) for similar project requests.

How it works:
1. After every completed project: extract a structural template from TASKS.json
   (strip project-specific names, keep the task graph shape and file patterns)
2. On new project: keyword-match the description against cached templates
3. If similarity > 0.75: retrieve template, adapt it with a cheap single LLM call
   instead of running the full 4-step ArchitectWorker pipeline

Storage: ~/.foreman/plan_cache.json
TTL: 30 days (architecture patterns stay relevant)
Max: 100 cached plans, LRU eviction
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_CACHE_PATH = Path.home() / ".foreman" / "plan_cache.json"
_MAX_PLANS = 100
_TTL_SECONDS = 30 * 24 * 3600  # 30 days
_SIMILARITY_THRESHOLD = 0.75


def _extract_keywords(text: str) -> set[str]:
    """Extract normalized keywords from a project description.

    Why: We need a language-agnostic way to compare "build a FastAPI todo app"
    with "create a FastAPI task manager" — both are the same structural pattern.
    Normalizing to keyword sets lets us compute Jaccard similarity cheaply.
    """
    # Lowercase, split on non-alphanumeric
    words = re.findall(r"[a-z0-9]+", text.lower())
    # Remove very common words that don't indicate project type
    stopwords = {
        "a", "an", "the", "and", "or", "with", "for", "to", "in", "of",
        "that", "this", "is", "are", "be", "build", "create", "make",
        "write", "implement", "add", "use", "using", "simple", "basic",
        "app", "application", "project", "system", "tool", "program",
    }
    return {w for w in words if w not in stopwords and len(w) > 2}


def _jaccard_similarity(a: set, b: set) -> float:
    """Jaccard similarity between two keyword sets: |A∩B| / |A∪B|."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _extract_template(tasks: list[dict]) -> dict:
    """Strip project-specific names from a task list, keep structural pattern.

    Why: "task_1: Create users table in SQLite" and "task_1: Create products table
    in SQLite" are the same structural step. We keep the pattern ("database setup")
    not the specifics ("users table").

    Returns a template dict with:
    - task_count: number of tasks
    - dependency_graph: {task_id: [dep_ids]} — the DAG shape
    - file_patterns: list of file path patterns (e.g. "routers/*.py", "main.py")
    - task_roles: list of inferred roles (setup, model, router, service, main, test)
    """
    template = {
        "task_count": len(tasks),
        "dependency_graph": {},
        "file_patterns": [],
        "task_roles": [],
    }

    for task in tasks:
        tid = task.get("id", "")
        deps = task.get("depends_on", [])
        template["dependency_graph"][tid] = deps

        # Infer role from title keywords
        title = task.get("title", "").lower()
        role = "general"
        if any(k in title for k in ["setup", "init", "config", "requirement", "install"]):
            role = "setup"
        elif any(k in title for k in ["model", "schema", "pydantic", "dataclass"]):
            role = "model"
        elif any(k in title for k in ["database", "db", "sqlite", "migration", "repository"]):
            role = "database"
        elif any(k in title for k in ["router", "route", "endpoint", "api", "view"]):
            role = "router"
        elif any(k in title for k in ["service", "business", "logic"]):
            role = "service"
        elif any(k in title for k in ["main", "entry", "wire", "app", "integration"]):
            role = "main"
        elif any(k in title for k in ["test", "spec", "qa"]):
            role = "test"
        template["task_roles"].append(role)

        # Extract file patterns (replace specific names with wildcards)
        for fp in task.get("files_owned", []):
            # Normalize: replace specific filenames with patterns
            parts = Path(fp).parts
            if len(parts) > 1:
                pattern = f"{parts[0]}/*.{Path(fp).suffix.lstrip('.')}"
            else:
                pattern = fp  # top-level files keep their name (main.py, etc.)
            if pattern not in template["file_patterns"]:
                template["file_patterns"].append(pattern)

    return template


class PlanCache:
    """Cache and retrieve architecture plan templates for similar projects.

    Usage:
        cache = PlanCache()
        # Check before running ArchitectWorker:
        hit = cache.find_similar_plan(description)
        if hit:
            tasks = await cache.adapt_template(hit, description, registry)
        else:
            # run full ArchitectWorker
            ...
            cache.store_plan(description, tasks)
    """

    def __init__(self, cache_path: Optional[Path] = None):
        self._path = cache_path or _CACHE_PATH
        self._plans: list[dict] = []  # list of {keywords, template, description, stored_at}
        self._load()

    def find_similar_plan(self, description: str) -> Optional[dict]:
        """Find a cached plan template similar to this description.

        Returns the template dict if similarity > 0.75, else None.
        Also prunes expired entries (> 30 days old).
        """
        self._prune_expired()
        if not self._plans:
            return None

        query_kw = _extract_keywords(description)
        best_score = 0.0
        best_plan = None

        for plan in self._plans:
            cached_kw = set(plan.get("keywords", []))
            score = _jaccard_similarity(query_kw, cached_kw)
            if score > best_score:
                best_score = score
                best_plan = plan

        if best_score >= _SIMILARITY_THRESHOLD and best_plan:
            logger.info(
                f"[plan-cache] HIT — similarity={best_score:.2f} "
                f"for: {description[:60]}"
            )
            return best_plan["template"]

        logger.info(
            f"[plan-cache] MISS — best similarity={best_score:.2f} "
            f"(threshold={_SIMILARITY_THRESHOLD})"
        )
        return None

    def store_plan(self, description: str, tasks: list[dict]) -> None:
        """Store a completed project's plan as a reusable template.

        Call this after every successfully completed project.
        """
        keywords = list(_extract_keywords(description))
        template = _extract_template(tasks)

        entry = {
            "description_snippet": description[:100],
            "keywords": keywords,
            "template": template,
            "stored_at": time.time(),
        }

        # Deduplicate: if very similar plan already exists, update it
        query_kw = set(keywords)
        for i, existing in enumerate(self._plans):
            if _jaccard_similarity(query_kw, set(existing.get("keywords", []))) > 0.9:
                self._plans[i] = entry
                self._save()
                logger.info(f"[plan-cache] Updated existing plan for: {description[:60]}")
                return

        self._plans.append(entry)
        self._evict_lru()
        self._save()
        logger.info(f"[plan-cache] Stored new plan ({len(self._plans)} total): {description[:60]}")

    async def adapt_template(
        self,
        template: dict,
        description: str,
        registry,
        requirements_summary: str = "",
    ) -> Optional[list[dict]]:
        """Adapt a cached template to a new project description via a cheap LLM call.

        Why cheap: instead of 4 LLM calls (REQUIREMENTS+SPEC+DESIGN+TASKS),
        we make 1 call that says "here's the structural template, adapt the
        names and details for this new project". Typically 3-5x cheaper.

        Returns adapted tasks list, or None if adaptation fails (caller falls
        back to full ArchitectWorker).
        """
        try:
            provider = registry.get("brain")

            system = (
                "You are a senior engineering manager. "
                "You are given a structural task template from a similar past project "
                "and a new project description. "
                "Adapt the template to the new project: keep the same task structure "
                "and dependency graph, but update titles, descriptions, file names, "
                "and acceptance criteria to match the new project. "
                "Return ONLY a valid JSON array of task objects. No markdown, no explanation. "
                "Each task must have: id, title, description, files_owned, depends_on, "
                "status (always 'pending'), acceptance_criteria, imports_from, exports_to, "
                "spec_constraints, context_from_dependencies."
            )

            user = (
                f"New project: {description}\n\n"
                f"Requirements summary: {requirements_summary[:500]}\n\n"
                f"Template to adapt:\n"
                f"- Task count: {template['task_count']}\n"
                f"- Task roles (in order): {template['task_roles']}\n"
                f"- Dependency graph: {json.dumps(template['dependency_graph'])}\n"
                f"- File patterns: {template['file_patterns']}\n\n"
                "Adapt this template for the new project. Keep the same structure."
            )

            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=3000,
                temperature=0.3,
                timeout=120,
            )

            raw = response.choices[0].message.content.strip()
            # Strip markdown fences
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)

            tasks = json.loads(raw)
            if isinstance(tasks, dict) and "tasks" in tasks:
                tasks = tasks["tasks"]
            if not isinstance(tasks, list) or not tasks:
                raise ValueError("Empty or invalid tasks list")

            logger.info(
                f"[plan-cache] Template adapted successfully: {len(tasks)} tasks "
                f"(saved ~3 LLM calls vs full architect run)"
            )
            return tasks

        except Exception as e:
            logger.warning(f"[plan-cache] Template adaptation failed: {e} — falling back to full architect")
            return None

    # ── Private helpers ───────────────────────────────────────────────────────

    def _prune_expired(self) -> None:
        """Remove plans older than TTL."""
        now = time.time()
        before = len(self._plans)
        self._plans = [p for p in self._plans if now - p.get("stored_at", 0) < _TTL_SECONDS]
        removed = before - len(self._plans)
        if removed:
            logger.info(f"[plan-cache] Pruned {removed} expired plans")
            self._save()

    def _evict_lru(self) -> None:
        """Evict oldest plans if over cap."""
        if len(self._plans) > _MAX_PLANS:
            self._plans.sort(key=lambda p: p.get("stored_at", 0))
            evicted = len(self._plans) - _MAX_PLANS
            self._plans = self._plans[evicted:]
            logger.info(f"[plan-cache] Evicted {evicted} LRU plans (cap={_MAX_PLANS})")

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            self._plans = json.loads(self._path.read_text(encoding="utf-8"))
            logger.info(f"[plan-cache] Loaded {len(self._plans)} cached plans")
        except Exception as e:
            logger.warning(f"[plan-cache] Could not load cache: {e} — starting fresh")
            self._plans = []

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._plans, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except Exception as e:
            logger.error(f"[plan-cache] Save failed: {e}")


# Module-level singleton
_cache: Optional[PlanCache] = None


def get_plan_cache() -> PlanCache:
    """Get or create the module-level singleton plan cache."""
    global _cache
    if _cache is None:
        _cache = PlanCache()
    return _cache
