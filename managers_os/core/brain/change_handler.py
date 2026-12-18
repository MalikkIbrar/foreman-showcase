import json
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass
class ChangeAnalysis:
    """Analysis of a change request"""
    affected_tasks: list[str]
    safe_task_ids: list[str]
    new_tasks: list[dict]
    task_mutations: list[dict]
    human_summary: str
    estimate: str


class ChangeHandler:
    """Handles mid-execution change requests"""
    
    def __init__(self, registry):
        self.registry = registry
    
    async def analyze_change(
        self,
        change: str,
        current_spec: str,
        current_tasks: list[dict],
        memory: str
    ) -> ChangeAnalysis:
        """Analyze impact of change request"""
        
        system_prompt = """You are analyzing a mid-execution change request.

Output JSON:
{
  "affected_tasks": ["task_003", "task_005"],
  "safe_task_ids": ["task_001", "task_002"],
  "new_tasks": [{...}],
  "task_mutations": [{"task_id": "task_003", "updates": {...}}],
  "human_summary": "Brief explanation of changes",
  "estimate": "Additional time estimate"
}

Rules:
- affected_tasks: Tasks that must be paused/redone
- safe_task_ids: Tasks that can continue unchanged
- new_tasks: New tasks to add (same format as task graph)
- task_mutations: Updates to existing tasks
- Be conservative - if unsure, mark as affected

Output ONLY JSON, no other text."""
        
        tasks_json = json.dumps(current_tasks, indent=2)
        
        user_content = f"""# Change Request
{change}

## Current SPEC.md
{current_spec[:2000]}

## Current Tasks
{tasks_json[:3000]}

## Project Memory
{memory[:500]}
"""
        
        messages = [{"role": "user", "content": user_content}]
        
        response = await self.registry.complete_with_fallback(
            "brain", system_prompt, messages, max_tokens=4096
        )
        
        # Parse JSON
        try:
            json_start = response.find("{")
            json_end = response.rfind("}") + 1
            if json_start >= 0 and json_end > json_start:
                json_str = response[json_start:json_end]
                data = json.loads(json_str)
                
                return ChangeAnalysis(
                    affected_tasks=data.get("affected_tasks", []),
                    safe_task_ids=data.get("safe_task_ids", []),
                    new_tasks=data.get("new_tasks", []),
                    task_mutations=data.get("task_mutations", []),
                    human_summary=data.get("human_summary", ""),
                    estimate=data.get("estimate", "Unknown")
                )
            else:
                logger.error("No JSON found in change analysis response")
                return ChangeAnalysis(
                    affected_tasks=[],
                    safe_task_ids=[],
                    new_tasks=[],
                    task_mutations=[],
                    human_summary="Failed to parse response",
                    estimate="Unknown"
                )
        
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse change analysis: {e}")
            return ChangeAnalysis(
                affected_tasks=[],
                safe_task_ids=[],
                new_tasks=[],
                task_mutations=[],
                human_summary="Failed to parse response",
                estimate="Unknown"
            )
