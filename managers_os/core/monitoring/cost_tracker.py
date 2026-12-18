"""Cost tracking system for LLM API calls"""

import json
import time
import logging
from pathlib import Path
from typing import Optional, Dict, List
from dataclasses import dataclass, asdict
from collections import defaultdict

logger = logging.getLogger(__name__)


@dataclass
class LLMCall:
    """Record of a single LLM API call"""
    timestamp: float
    worker_id: str
    task_id: str
    session_id: str
    model_name: str
    estimated_input_tokens: int
    estimated_output_tokens: int
    estimated_cost_usd: float
    operation: str  # e.g., "worker_execute", "brain_review", "planner_generate"


class CostTracker:
    """Tracks and persists LLM API costs"""
    
    # Cost rates per token (input, output)
    COST_RATES = {
        "gpt-4o-mini": (0.00000015, 0.00000060),
        "gpt-4o": (0.0000025, 0.00000100),
        "gpt-4": (0.00003, 0.00006),
        "gpt-3.5-turbo": (0.0000005, 0.0000015),
        "deepseek": (0.000000014, 0.000000028),
        "claude-3-haiku": (0.00000025, 0.00000125),
    }
    
    def __init__(self, workspace_path: str = "managers_os/workspace"):
        self.workspace_path = Path(workspace_path)
        self.workspace_path.mkdir(parents=True, exist_ok=True)
        self.cost_file = self.workspace_path / ".cost_tracking.json"
        self.calls: List[LLMCall] = []
        self._load()

    def _load(self):
        """Load existing cost data from disk"""
        if self.cost_file.exists():
            try:
                with open(self.cost_file) as f:
                    data = json.load(f)
                    self.calls = [LLMCall(**call) for call in data.get("calls", [])]
                logger.info(f"Loaded {len(self.calls)} cost records")
            except Exception as e:
                logger.error(f"Failed to load cost data: {e}")
                self.calls = []
    
    def _save(self):
        """Persist cost data to disk"""
        try:
            data = {
                "calls": [asdict(call) for call in self.calls],
                "total_cost_usd": self.get_total_cost(),
                "last_updated": time.time()
            }
            with open(self.cost_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save cost data: {e}")
    
    def record_call(self, worker_id: str, task_id: str, session_id: str,
                    model_name: str, input_tokens: int, output_tokens: int,
                    operation: str = "unknown"):
        """Record a single LLM call with budget alerts (M-3.3, M-3.4)."""
        try:
            rates = self.COST_RATES.get(model_name, (0.0000025, 0.00001))
            input_rate, output_rate = rates
            cost = (input_tokens * input_rate) + (output_tokens * output_rate)

            call = LLMCall(
                timestamp=time.time(),
                worker_id=worker_id,
                task_id=task_id,
                session_id=session_id,
                model_name=model_name,
                estimated_input_tokens=input_tokens,
                estimated_output_tokens=output_tokens,
                estimated_cost_usd=cost,
                operation=operation
            )

            self.calls.append(call)
            self._save()

            logger.info(f"Cost recorded: {model_name} - ${cost:.6f} ({input_tokens} in, {output_tokens} out)")

            # M-3.3: per-task budget alert
            task_total = self.get_task_cost(task_id)
            if task_total > 0.05:
                logger.warning(
                    f"[cost_tracker] BUDGET ALERT: task {task_id} has spent ${task_total:.4f} (threshold $0.05)"
                )

            # M-3.4: project budget limit
            session_total = self.get_session_cost(session_id)
            if session_total > 0.50:
                logger.warning(
                    f"[cost_tracker] PROJECT BUDGET LIMIT: session {session_id} has spent "
                    f"${session_total:.4f} (limit $0.50) — consider pausing"
                )

        except Exception as e:
            logger.warning(f"Failed to record cost: {e}")

    def get_session_cost(self, session_id: str) -> float:
        """Get total cost for a session"""
        return sum(call.estimated_cost_usd for call in self.calls
                  if call.session_id == session_id)

    def get_task_cost(self, task_id: str) -> float:
        """Get total cost for a task (M-3.1)"""
        return sum(call.estimated_cost_usd for call in self.calls
                  if call.task_id == task_id)

    def get_total_cost(self) -> float:
        """Get all-time total cost"""
        return sum(call.estimated_cost_usd for call in self.calls)

    def get_cost_breakdown(self) -> Dict:
        """Get cost breakdown by model, worker type, task type, and healing level (M-3.2)"""
        by_model = defaultdict(float)
        by_worker = defaultdict(float)
        by_operation = defaultdict(float)
        by_task = defaultdict(float)
        by_healing_level = defaultdict(float)

        for call in self.calls:
            by_model[call.model_name] += call.estimated_cost_usd
            by_worker[call.worker_id] += call.estimated_cost_usd
            by_operation[call.operation] += call.estimated_cost_usd
            by_task[call.task_id] += call.estimated_cost_usd
            # M-3.2: group healing_level_N operations
            if call.operation.startswith("healing_level_"):
                by_healing_level[call.operation] += call.estimated_cost_usd

        return {
            "by_model": dict(by_model),
            "by_worker": dict(by_worker),
            "by_operation": dict(by_operation),
            "by_task": dict(by_task),
            "by_healing_level": dict(by_healing_level),
            "total": self.get_total_cost()
        }
    
    def get_most_expensive_calls(self, n: int = 10) -> List[Dict]:
        """Get top N most expensive individual calls"""
        sorted_calls = sorted(self.calls, 
                            key=lambda c: c.estimated_cost_usd, 
                            reverse=True)
        return [asdict(call) for call in sorted_calls[:n]]
    
    def get_recent_calls(self, n: int = 20) -> List[Dict]:
        """Get N most recent calls"""
        return [asdict(call) for call in self.calls[-n:]]


# Global instance
_cost_tracker = None

def get_cost_tracker() -> CostTracker:
    """Get global cost tracker instance"""
    global _cost_tracker
    if _cost_tracker is None:
        _cost_tracker = CostTracker()
    return _cost_tracker
