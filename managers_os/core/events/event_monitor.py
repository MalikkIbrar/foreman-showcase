import re
import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class MonitorSignal:
    """Signal from event monitor"""
    signal_type: str  # ESCALATE_TO_BRAIN | INFO
    worker_id: str
    error_type: str
    recent_events: list[dict]


class WorkerEventMonitor:
    """Pure Python event monitor - ZERO LLM calls"""
    
    ERROR_PATTERNS = [
        (r"ModuleNotFoundError|ImportError", "DEPENDENCY_ERROR"),
        (r"SyntaxError|IndentationError", "SYNTAX_ERROR"),
        (r"FAILED|ERROR|Exception", "RUNTIME_ERROR"),
        (r"Cannot find module|404", "MISSING_RESOURCE"),
    ]
    
    LOOP_THRESHOLD = 5  # Same error N times = escalate
    
    def __init__(self):
        self.error_counts: dict[str, dict[str, int]] = {}  # worker_id → {error_type → count}
        self.recent_events: dict[str, list[dict]] = {}  # worker_id → recent events
    
    def process_event(self, event: dict) -> Optional[MonitorSignal]:
        """Process event and return signal if needed"""
        worker_id = event.get("worker_id")
        if not worker_id:
            return None
        
        # Track recent events
        if worker_id not in self.recent_events:
            self.recent_events[worker_id] = []
        self.recent_events[worker_id].append(event)
        
        # Keep only last 10 events
        if len(self.recent_events[worker_id]) > 10:
            self.recent_events[worker_id] = self.recent_events[worker_id][-10:]
        
        # Check for error patterns
        event_type = event.get("type", "")
        content = str(event.get("error", "")) + str(event.get("output", ""))
        
        if "error" in event_type.lower() or "failed" in event_type.lower():
            # Detect error type
            error_type = "UNKNOWN_ERROR"
            for pattern, err_type in self.ERROR_PATTERNS:
                if re.search(pattern, content, re.IGNORECASE):
                    error_type = err_type
                    break
            
            # Count errors
            if worker_id not in self.error_counts:
                self.error_counts[worker_id] = {}
            
            self.error_counts[worker_id][error_type] = self.error_counts[worker_id].get(error_type, 0) + 1
            
            # Check threshold
            if self.error_counts[worker_id][error_type] >= self.LOOP_THRESHOLD:
                logger.warning(f"Worker {worker_id} hit error loop threshold: {error_type}")
                return MonitorSignal(
                    signal_type="ESCALATE_TO_BRAIN",
                    worker_id=worker_id,
                    error_type=error_type,
                    recent_events=self.recent_events[worker_id]
                )
        
        return None
    
    def reset_worker(self, worker_id: str):
        """Reset error counts for worker"""
        if worker_id in self.error_counts:
            del self.error_counts[worker_id]
        if worker_id in self.recent_events:
            del self.recent_events[worker_id]
