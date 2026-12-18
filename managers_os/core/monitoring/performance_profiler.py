"""Performance profiling system for operation timing"""

import json
import time
import logging
import functools
from pathlib import Path
from typing import Optional, Dict, List, Callable
from dataclasses import dataclass, asdict
from collections import defaultdict
from contextlib import contextmanager

logger = logging.getLogger(__name__)


@dataclass
class OperationTiming:
    """Record of a single operation timing"""
    timestamp: float
    session_id: str
    task_id: str
    operation_name: str
    duration_seconds: float
    metadata: Dict


class PerformanceProfiler:
    """Tracks and persists operation timing data"""
    
    def __init__(self, workspace_path: str = "managers_os/workspace"):
        self.workspace_path = Path(workspace_path)
        self.workspace_path.mkdir(parents=True, exist_ok=True)
        self.profile_file = self.workspace_path / ".performance_profile.json"
        self.timings: List[OperationTiming] = []
        self._load()
    
    def _load(self):
        """Load existing profile data from disk"""
        if self.profile_file.exists():
            try:
                with open(self.profile_file) as f:
                    data = json.load(f)
                    self.timings = [OperationTiming(**t) for t in data.get("timings", [])]
                logger.info(f"Loaded {len(self.timings)} timing records")
            except Exception as e:
                logger.error(f"Failed to load profile data: {e}")
                self.timings = []

    def _save(self):
        """Persist profile data to disk"""
        try:
            data = {
                "timings": [asdict(t) for t in self.timings[-1000:]],  # Keep last 1000
                "last_updated": time.time()
            }
            with open(self.profile_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save profile data: {e}")
    
    def record_timing(self, session_id: str, task_id: str, operation_name: str,
                     duration: float, metadata: Dict = None):
        """Record a single operation timing"""
        try:
            timing = OperationTiming(
                timestamp=time.time(),
                session_id=session_id,
                task_id=task_id,
                operation_name=operation_name,
                duration_seconds=duration,
                metadata=metadata or {}
            )
            
            self.timings.append(timing)
            self._save()
            
            logger.debug(f"Timing recorded: {operation_name} - {duration:.3f}s")
        except Exception as e:
            logger.warning(f"Failed to record timing: {e}")
    
    @contextmanager
    def profile(self, session_id: str, task_id: str, operation_name: str, metadata: Dict = None):
        """Context manager for profiling operations"""
        start = time.time()
        try:
            yield
        finally:
            duration = time.time() - start
            self.record_timing(session_id, task_id, operation_name, duration, metadata)

    def get_bottlenecks(self, n: int = 10) -> List[Dict]:
        """Get operations taking most time, sorted"""
        operation_times = defaultdict(list)
        
        for timing in self.timings:
            operation_times[timing.operation_name].append(timing.duration_seconds)
        
        # Calculate average and total for each operation
        bottlenecks = []
        for op_name, durations in operation_times.items():
            bottlenecks.append({
                "operation": op_name,
                "total_time": sum(durations),
                "average_time": sum(durations) / len(durations),
                "call_count": len(durations),
                "max_time": max(durations),
                "min_time": min(durations)
            })
        
        # Sort by total time
        bottlenecks.sort(key=lambda x: x["total_time"], reverse=True)
        return bottlenecks[:n]
    
    def get_task_profile(self, task_id: str) -> Dict:
        """Get full timing breakdown for one task"""
        task_timings = [t for t in self.timings if t.task_id == task_id]
        
        if not task_timings:
            return {"task_id": task_id, "timings": [], "total_time": 0}
        
        return {
            "task_id": task_id,
            "timings": [asdict(t) for t in task_timings],
            "total_time": sum(t.duration_seconds for t in task_timings),
            "operation_breakdown": self._get_operation_breakdown(task_timings)
        }
    
    def _get_operation_breakdown(self, timings: List[OperationTiming]) -> Dict:
        """Get breakdown by operation type"""
        breakdown = defaultdict(float)
        for timing in timings:
            breakdown[timing.operation_name] += timing.duration_seconds
        return dict(breakdown)
    
    def get_average_times(self) -> Dict[str, float]:
        """Get average time per operation type"""
        operation_times = defaultdict(list)
        
        for timing in self.timings:
            operation_times[timing.operation_name].append(timing.duration_seconds)
        
        return {op: sum(times) / len(times) 
                for op, times in operation_times.items()}
    
    def get_timeline(self, session_id: str) -> List[Dict]:
        """Get chronological list of all operations with timestamps"""
        session_timings = [t for t in self.timings if t.session_id == session_id]
        session_timings.sort(key=lambda t: t.timestamp)
        return [asdict(t) for t in session_timings]


def profile_operation(operation_name: str):
    """Decorator for profiling operations"""
    def decorator(func: Callable):
        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            profiler = get_performance_profiler()
            
            # Try to extract session_id and task_id from args
            session_id = kwargs.get('session_id', 'unknown')
            task_id = kwargs.get('task_id', 'unknown')
            
            # Check if self has these attributes
            if args and hasattr(args[0], 'task'):
                task = getattr(args[0], 'task', {})
                task_id = task.get('id', task_id)
            
            start = time.time()
            try:
                result = await func(*args, **kwargs)
                return result
            finally:
                duration = time.time() - start
                profiler.record_timing(session_id, task_id, operation_name, duration)
        
        @functools.wraps(func)
        def sync_wrapper(*args, **kwargs):
            profiler = get_performance_profiler()
            
            session_id = kwargs.get('session_id', 'unknown')
            task_id = kwargs.get('task_id', 'unknown')
            
            if args and hasattr(args[0], 'task'):
                task = getattr(args[0], 'task', {})
                task_id = task.get('id', task_id)
            
            start = time.time()
            try:
                result = func(*args, **kwargs)
                return result
            finally:
                duration = time.time() - start
                profiler.record_timing(session_id, task_id, operation_name, duration)
        
        # Return appropriate wrapper based on function type
        import asyncio
        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper
    
    return decorator


# Global instance
_performance_profiler = None

def get_performance_profiler() -> PerformanceProfiler:
    """Get global performance profiler instance"""
    global _performance_profiler
    if _performance_profiler is None:
        _performance_profiler = PerformanceProfiler()
    return _performance_profiler
