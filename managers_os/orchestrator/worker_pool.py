import logging
import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Callable

logger = logging.getLogger(__name__)


class WorkerPool:
    """Manages worker threads with queuing for exhaustion scenarios"""
    
    def __init__(self, max_workers: int = 8):
        self.max_workers = max_workers
        self._thread_pool = ThreadPoolExecutor(max_workers=max_workers)
        self._active_workers: dict[str, any] = {}  # worker_id → worker instance
        self._worker_tasks: dict[str, asyncio.Task] = {}  # worker_id → asyncio task
        self._task_queue: list = []  # Queue for tasks when pool is exhausted
    
    def is_exhausted(self) -> bool:
        """Check if worker pool is at capacity"""
        return len(self._active_workers) >= self.max_workers
    
    async def spawn_worker(
        self,
        worker_type: str,
        task: dict,
        session: dict,
        registry,
        lock_manager,
        audit_logger,
        event_callback: Callable,
        max_retries: int = 5
    ) -> str:
        """Spawn a worker with retry logic for pool exhaustion
        
        Args:
            max_retries: Maximum number of retries if pool is exhausted (default: 5)
        """
        worker_id = f"{worker_type}_{task['id']}_{session['session_id'][:8]}"
        
        # Retry if pool is exhausted
        for attempt in range(max_retries):
            if not self.is_exhausted():
                break
            
            logger.warning(f"Worker pool exhausted ({len(self._active_workers)}/{self.max_workers}), waiting... (attempt {attempt + 1}/{max_retries})")
            await asyncio.sleep(10)  # Wait 10s before retry
        
        # If still exhausted after retries, raise error
        if self.is_exhausted():
            raise RuntimeError(f"Worker pool exhausted after {max_retries} retries. Active workers: {len(self._active_workers)}/{self.max_workers}")
        
        # Try to import real workers, fall back to mock if OpenHands SDK not available
        try:
            if worker_type == "coder":
                from managers_os.core.workers.coder_worker import CoderWorker
                worker = CoderWorker(worker_id, task, registry, lock_manager, audit_logger)
            elif worker_type == "reviewer":
                from managers_os.core.workers.reviewer_worker import ReviewerWorker
                worker = ReviewerWorker(worker_id, task, registry, lock_manager, audit_logger)
            elif worker_type == "qa":
                from managers_os.core.workers.qa_worker import QAWorker
                worker = QAWorker(worker_id, task, registry, lock_manager, audit_logger)
            else:
                raise ValueError(f"Unknown worker type: {worker_type}")
        except ImportError as e:
            # OpenHands SDK not available, use mock worker
            logger.warning(f"OpenHands SDK not available ({e}), using mock worker")
            from managers_os.core.workers.mock_worker import MockWorker
            worker = MockWorker(worker_id, task, registry, lock_manager, audit_logger)
        
        self._active_workers[worker_id] = worker
        
        # Run in thread pool
        loop = asyncio.get_event_loop()
        async_task = loop.run_in_executor(
            self._thread_pool,
            self._run_worker_sync,
            worker,
            event_callback
        )
        
        self._worker_tasks[worker_id] = asyncio.create_task(async_task)
        
        logger.info(f"Spawned worker: {worker_id} ({len(self._active_workers)}/{self.max_workers} active)")
        return worker_id
    
    def _run_worker_sync(self, worker, event_callback):
        """Run worker in sync context (thread pool)"""
        # Create new event loop for this thread
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
        try:
            result = loop.run_until_complete(worker.execute(event_callback))
            return result
        finally:
            loop.close()
    
    async def cancel_worker(self, worker_id: str):
        """Cancel a specific worker"""
        if worker_id in self._active_workers:
            worker = self._active_workers[worker_id]
            worker.request_cancel()
            logger.info(f"Cancelled worker: {worker_id}")
            
            # Clean up
            self._cleanup_worker(worker_id)
    
    def _cleanup_worker(self, worker_id: str):
        """Clean up completed/cancelled worker"""
        if worker_id in self._active_workers:
            del self._active_workers[worker_id]
        if worker_id in self._worker_tasks:
            del self._worker_tasks[worker_id]
        logger.debug(f"Cleaned up worker: {worker_id} ({len(self._active_workers)}/{self.max_workers} active)")
    
    async def cancel_all(self, session_id: str):
        """Cancel all workers for a session"""
        to_cancel = [
            worker_id for worker_id in self._active_workers.keys()
            if session_id in worker_id
        ]
        
        for worker_id in to_cancel:
            await self.cancel_worker(worker_id)
        
        logger.info(f"Cancelled {len(to_cancel)} workers for session {session_id}")
    
    def shutdown(self):
        """Shutdown worker pool"""
        self._thread_pool.shutdown(wait=True)
