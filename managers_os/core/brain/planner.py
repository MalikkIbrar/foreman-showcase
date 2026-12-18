import json
import logging
from typing import Optional

logger = logging.getLogger(__name__)


class Planner:
    """Brain's planning component"""
    
    def __init__(self, registry):
        self.registry = registry
    
    async def generate_spec(self, human_description: str, session_id: str = "unknown") -> str:
        """Generate SPEC.md from human description
        
        FEATURE 1: Now includes token counting and cost tracking
        """
        system_prompt = """You are generating a software requirements specification.
Output SPEC.md with these sections:
## Project Overview
## Functional Requirements (numbered list, EARS format)
## Technical Stack (specific versions)
## API Endpoints (if applicable)
## Data Models (if applicable)
## Non-Functional Requirements
## Out of Scope

Be specific. Use EARS format: "WHEN [trigger] THE SYSTEM SHALL [action]"
Do not invent requirements the human did not ask for."""
        
        messages = [{"role": "user", "content": f"Human request: {human_description}"}]
        
        # FEATURE 1: Token counting and cost logging
        import time
        from managers_os.core.monitoring.cost_tracker import get_cost_tracker
        from managers_os.core.monitoring.performance_profiler import get_performance_profiler
        
        estimated_tokens = (len(system_prompt) + len(human_description)) // 4
        estimated_cost = estimated_tokens * 0.0000025  # gpt-4o input rate
        logger.info(f"LLM call token estimate: {estimated_tokens} tokens (${estimated_cost:.6f})")
        
        cost_tracker = get_cost_tracker()
        profiler = get_performance_profiler()
        
        start_time = time.time()
        
        spec_content = await self.registry.complete_with_fallback(
            "brain", system_prompt, messages, max_tokens=4096
        )
        
        # Record timing and cost
        duration = time.time() - start_time
        profiler.record_timing(session_id, "planner", "generate_spec", duration)
        
        estimated_output_tokens = len(spec_content) // 4
        cost_tracker.record_call(
            worker_id="planner",
            task_id="spec_generation",
            session_id=session_id,
            model_name="gpt-4o",
            input_tokens=estimated_tokens,
            output_tokens=estimated_output_tokens,
            operation="generate_spec"
        )
        
        logger.info("Generated SPEC.md")
        return spec_content
    
    async def generate_task_graph(self, spec_content: str, session_id: str = "unknown") -> list[dict]:
        """Generate task graph from spec
        
        FEATURE 1: Now includes token counting and cost tracking
        """
        system_prompt = """You are decomposing a software spec into an executable task graph.

Output a JSON array of tasks. Each task:
{
  "id": "task_001",
  "title": "Short title",
  "description": "Detailed implementation instructions for a coding agent",
  "depends_on": ["task_000"],
  "files_owned": ["relative/path/to/file.py"],
  "max_corrections": 3,
  "status": "pending"
}

Rules:
- Each task should take 15-45 minutes for a coding agent
- files_owned must be specific file paths, not directories
- depends_on must reference only task IDs that exist in this list
- description must be specific enough that a coder agent needs no clarification
- Do NOT include files_owned that belong to another task
- Output ONLY the JSON array, no other text"""
        
        messages = [{"role": "user", "content": f"SPEC.md:\n{spec_content}"}]
        
        # FEATURE 1: Token counting and cost logging
        import time
        from managers_os.core.monitoring.cost_tracker import get_cost_tracker
        from managers_os.core.monitoring.performance_profiler import get_performance_profiler
        
        estimated_tokens = (len(system_prompt) + len(spec_content)) // 4
        estimated_cost = estimated_tokens * 0.0000025  # gpt-4o input rate
        logger.info(f"LLM call token estimate: {estimated_tokens} tokens (${estimated_cost:.6f})")
        
        cost_tracker = get_cost_tracker()
        profiler = get_performance_profiler()
        
        start_time = time.time()
        
        response = await self.registry.complete_with_fallback(
            "brain", system_prompt, messages, max_tokens=8192
        )
        
        # Record timing and cost
        duration = time.time() - start_time
        profiler.record_timing(session_id, "planner", "generate_task_graph", duration)
        
        estimated_output_tokens = len(response) // 4
        cost_tracker.record_call(
            worker_id="planner",
            task_id="task_decomposition",
            session_id=session_id,
            model_name="gpt-4o",
            input_tokens=estimated_tokens,
            output_tokens=estimated_output_tokens,
            operation="generate_task_graph"
        )
        
        # Parse JSON
        try:
            # Extract JSON from response
            json_start = response.find("[")
            json_end = response.rfind("]") + 1
            if json_start >= 0 and json_end > json_start:
                json_str = response[json_start:json_end]
                tasks = json.loads(json_str)
                logger.info(f"Generated {len(tasks)} tasks")
                return tasks
            else:
                logger.error("No JSON array found in response")
                return []
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse task graph JSON: {e}")
            return []
