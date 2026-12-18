"""SkillsRegistry — FOREMAN's growing engineering knowledge base.

A skill is a proven solution to a class of problem.
Skills are global — they persist across ALL sessions and projects.

Brain checks the registry before spawning workers.
If a relevant skill exists, Brain injects it into the worker's context.
If a new solution is discovered, Brain adds it as a new skill.

Skills grow over time. The more FOREMAN runs, the smarter it gets.
"""

import asyncio
import json
import time
import logging
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class Skill:
    """A reusable engineering skill"""
    id: str                    # Unique ID e.g. "skill_async_file_write_001"
    name: str                  # Human readable: "Async File Write with aiofiles"
    problem_pattern: str       # What triggers this skill: "async file write error"
    language: str              # "python", "javascript", "any"
    tags: list[str]            # ["async", "file-io", "aiofiles"]
    solution: str              # The actual code pattern or approach
    code_example: str          # Working code snippet
    verified: bool             # True if confirmed working in production
    success_count: int         # Times this skill solved a problem
    failure_count: int         # Times this skill failed
    created_at: float
    last_used: float
    source: str                # "brain_discovery", "research_worker", "human"
    description: str = ""      # One sentence: what problem it solves and how


class SkillsRegistry:
    """Global skills registry that persists across all projects"""
    
    SKILLS_FILE = "/home/ib/Foreman/managers_os/workspace/.foreman_skills.json"
    
    def __init__(self, registry=None):
        self.skills: dict[str, Skill] = {}
        self._lock = asyncio.Lock()
        self.registry = registry  # LLM provider registry for skill naming
        self._load_skills()
    
    def _load_skills(self):
        """Load skills from disk"""
        skills_path = Path(self.SKILLS_FILE)
        
        if not skills_path.exists():
            logger.info("No skills file found, starting fresh")
            return
        
        try:
            with open(skills_path) as f:
                data = json.load(f)
            
            for skill_data in data.get("skills", []):
                skill = Skill(**skill_data)
                self.skills[skill.id] = skill
            
            logger.info(f"Loaded {len(self.skills)} skills from registry")
        
        except Exception as e:
            logger.error(f"Failed to load skills: {e}")
    
    async def find_relevant_skills(self, task_description: str,
                                   error: str = None,
                                   language: str = "python") -> list[Skill]:
        """Brain calls this before spawning a worker.
        Returns skills relevant to the task/error.
        Uses keyword matching + semantic search."""
        async with self._lock:
            relevant = []
            
            # Combine search text
            search_text = (task_description + " " + (error or "")).lower()
            
            for skill in self.skills.values():
                # Language match
                if skill.language not in [language, "any"]:
                    continue
                
                # Keyword match in problem pattern
                if skill.problem_pattern.lower() in search_text:
                    relevant.append(skill)
                    continue
                
                # Tag match
                for tag in skill.tags:
                    if tag.lower() in search_text:
                        relevant.append(skill)
                        break
            
            # Sort by success rate
            relevant.sort(key=lambda s: s.success_count / max(s.success_count + s.failure_count, 1),
                         reverse=True)
            
            return relevant

    def query_skills_for_task(self, task: dict, project_type: str = "") -> list[dict]:
        """Query skill .md files from managers_os/skills/core/ for a task.

        Why a separate method from find_relevant_skills: the .md skill files are
        static hand-written knowledge (fastapi patterns, sqlite patterns, etc.)
        while find_relevant_skills queries the dynamic runtime-learned skills.
        This method reads the .md files directly and matches by keyword.

        Returns list of {name, content, path} dicts, cached per (task_type, project_type).
        """
        # Per-session cache keyed by (task_title_hash, project_type)
        import hashlib
        cache_key = f"{hashlib.md5(task.get('title','').encode()).hexdigest()[:8]}:{project_type}"
        if not hasattr(self, '_skill_file_cache'):
            self._skill_file_cache: dict[str, list[dict]] = {}
        if cache_key in self._skill_file_cache:
            return self._skill_file_cache[cache_key]

        skills_dir = Path(__file__).parent.parent.parent / "skills" / "core"
        learned_dir = Path(__file__).parent.parent.parent / "skills" / "learned"
        results = []

        task_text = (
            task.get("title", "") + " " +
            task.get("description", "") + " " +
            " ".join(task.get("spec_constraints", [])) + " " +
            project_type
        ).lower()

        for skills_path in [skills_dir, learned_dir]:
            if not skills_path.exists():
                continue
            for md_file in sorted(skills_path.glob("*.md")):
                try:
                    content = md_file.read_text(encoding="utf-8")
                    # Match by filename keywords and first-line title
                    name = md_file.stem.replace("-", " ").replace("_", " ")
                    keywords = name.split()
                    if any(kw in task_text for kw in keywords):
                        results.append({
                            "name": name,
                            "content": content[:2000],  # cap to avoid token bloat
                            "path": str(md_file),
                        })
                except Exception as e:
                    logger.warning(f"[skills] Could not read {md_file}: {e}")

        self._skill_file_cache[cache_key] = results
        if results:
            logger.info(f"[skills] Matched {len(results)} skill files for task '{task.get('id','?')}'")
        return results
    
    async def add_skill(self, skill: Skill) -> None:
        """Brain adds a new skill when it discovers a solution that works."""
        async with self._lock:
            self.skills[skill.id] = skill
            await self._save_skills()
            logger.info(f"Added new skill: {skill.name}")
    
    async def record_skill_outcome(self, skill_id: str, success: bool) -> None:
        """Track whether a skill worked in this context."""
        async with self._lock:
            if skill_id not in self.skills:
                logger.warning(f"Skill {skill_id} not found")
                return
            
            skill = self.skills[skill_id]
            if success:
                skill.success_count += 1
            else:
                skill.failure_count += 1
            
            skill.last_used = time.time()
            await self._save_skills()
            
            logger.info(f"Skill {skill.name}: {'success' if success else 'failure'} "
                       f"(total: {skill.success_count}/{skill.success_count + skill.failure_count})")
    
    async def get_all_skills(self) -> list[Skill]:
        """Return all skills sorted by success rate."""
        async with self._lock:
            skills_list = list(self.skills.values())
            skills_list.sort(
                key=lambda s: s.success_count / max(s.success_count + s.failure_count, 1),
                reverse=True
            )
            return skills_list
    
    async def _generate_skill_metadata(self, task_id: str, solution: str,
                                       code_example: str, tags: list[str]) -> tuple[str, str]:
        """Ask GPT-4o-mini to generate a human-readable name and description for this skill.
        Returns (name, description).
        Falls back to generic name if LLM call fails."""
        
        # Fallback values
        fallback_name = f"Skill from {task_id}"
        fallback_description = solution[:100] if solution else "No description available"
        
        # If no registry, use fallback
        if not self.registry:
            logger.warning("No LLM registry available for skill naming, using fallback")
            return fallback_name, fallback_description
        
        try:
            # Prepare prompt for GPT-4o-mini
            prompt = f"""A software task was completed successfully. Generate a skill entry for a knowledge base.

Task solution summary: {solution}

Code example (first 300 chars): {code_example[:300]}

Tags: {tags}

Return JSON only, no explanation:
{{
  "name": "short action title max 6 words",
  "description": "one sentence what problem this solves and how"
}}"""

            # Call GPT-4o-mini with timeout
            response = await asyncio.wait_for(
                self.registry.complete_with_fallback(
                    "worker",  # Use worker role which should have GPT-4o-mini
                    "You are a technical writer creating concise skill descriptions for an engineering knowledge base.",
                    [{"role": "user", "content": prompt}],
                    max_tokens=200
                ),
                timeout=30.0
            )
            
            # Parse JSON response
            import json
            import re
            
            # Extract JSON from response (handle markdown code blocks)
            json_match = re.search(r'\{[^}]+\}', response, re.DOTALL)
            if json_match:
                data = json.loads(json_match.group(0))
                name = data.get("name", fallback_name)
                description = data.get("description", fallback_description)
                
                # Validate name length (max 6 words)
                if len(name.split()) > 6:
                    name = " ".join(name.split()[:6])
                
                logger.info(f"Generated skill metadata: {name}")
                return name, description
            else:
                logger.warning("Could not parse JSON from LLM response, using fallback")
                return fallback_name, fallback_description
        
        except asyncio.TimeoutError:
            logger.warning("Skill naming LLM call timeout, using fallback")
            return fallback_name, fallback_description
        except Exception as e:
            logger.warning(f"Failed to generate skill metadata: {e}, using fallback")
            return fallback_name, fallback_description
    
    async def promote_to_skill(self, task_id: str, solution: str,
                               code_example: str, tags: list[str]) -> Skill:
        """Brain calls this after a successful task to capture the solution
        as a reusable skill for future projects."""
        
        # Generate unique ID
        skill_id = f"skill_{int(time.time())}_{len(self.skills)}"
        
        # Generate human-readable name and description using GPT-4o-mini
        name, description = await self._generate_skill_metadata(
            task_id, solution, code_example, tags
        )
        
        # Extract problem pattern from solution
        problem_pattern = self._extract_problem_pattern(solution, tags)
        
        skill = Skill(
            id=skill_id,
            name=name,
            problem_pattern=problem_pattern,
            language="python",  # Default, could be detected
            tags=tags,
            solution=solution,
            code_example=code_example,
            verified=True,
            success_count=1,
            failure_count=0,
            created_at=time.time(),
            last_used=time.time(),
            source="brain_discovery",
            description=description
        )
        
        await self.add_skill(skill)
        return skill
    
    def _extract_problem_pattern(self, solution: str, tags: list[str]) -> str:
        """Extract problem pattern from solution text"""
        # Simple extraction based on tags
        if "async" in tags:
            return "async programming pattern"
        elif "file" in tags or "io" in tags:
            return "file I/O operation"
        elif "api" in tags or "http" in tags:
            return "API integration"
        else:
            return " ".join(tags[:3]) if tags else "general solution"
    
    async def _save_skills(self):
        """Save skills to disk atomically"""
        skills_path = Path(self.SKILLS_FILE)
        skills_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Atomic write
        temp_path = skills_path.with_suffix(".json.tmp")
        
        try:
            data = {
                "skills": [asdict(skill) for skill in self.skills.values()],
                "last_updated": time.time()
            }
            
            with open(temp_path, "w") as f:
                json.dump(data, f, indent=2)
            
            temp_path.rename(skills_path)
            logger.debug(f"Saved {len(self.skills)} skills to registry")
        
        except Exception as e:
            logger.error(f"Failed to save skills: {e}")
            if temp_path.exists():
                temp_path.unlink()
    
    async def delete_skill(self, skill_id: str) -> bool:
        """Delete a skill from registry"""
        async with self._lock:
            if skill_id in self.skills:
                del self.skills[skill_id]
                await self._save_skills()
                logger.info(f"Deleted skill: {skill_id}")
                return True
            return False
