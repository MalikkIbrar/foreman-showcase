"""Per-file locking system - one lock per file path

Each file has its own asyncio.Lock. Workers writing different files
proceed simultaneously with zero blocking between them.

Locks are created on demand and cleaned up after release.
"""

import asyncio
import time
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class LockResponse:
    """Response to a lock request"""
    approved: bool
    status: str  # granted | denied
    file_path: str
    alternative: Optional[str] = None
    denied_reason: str = ""
    instruction: str = ""


class FileLockManager:
    """Per-file locking with asyncio.Lock for each file path"""
    
    LOCK_TIMEOUT_SECONDS = 300  # 5 minutes
    
    def __init__(self, state_manager=None):
        # Per-file locks: file_path → asyncio.Lock
        self._file_locks: dict[str, asyncio.Lock] = {}
        
        # Track lock ownership: file_path → (worker_id, task_id, acquired_at)
        self._lock_owners: dict[str, tuple[str, str, float]] = {}
        
        # Global lock for managing the lock registry itself
        self._registry_lock = asyncio.Lock()
        
        self.state_manager = state_manager
    
    async def request_lock(self, worker_id: str, task_id: str, file_path: str) -> LockResponse:
        """Request a file lock - creates lock on demand if needed
        
        Each file has its own lock. Workers writing different files
        proceed simultaneously with zero blocking.
        """
        # Normalize path
        file_path = str(Path(file_path))
        
        async with self._registry_lock:
            # Expire stale locks first
            await self._expire_stale_locks()
            
            # Check if same worker already owns it (idempotent)
            if file_path in self._lock_owners:
                owner_id, owner_task, acquired_at = self._lock_owners[file_path]
                if owner_id == worker_id:
                    logger.info(f"Lock already held by {worker_id}: {file_path}")
                    return LockResponse(
                        approved=True,
                        status="granted",
                        file_path=file_path,
                        instruction=f"Lock already held for {file_path}"
                    )
            
            # Create lock for this file if it doesn't exist
            if file_path not in self._file_locks:
                self._file_locks[file_path] = asyncio.Lock()
                logger.debug(f"Created new lock for {file_path}")
        
        # Try to acquire the lock for this specific file
        # This happens outside the registry lock so other files can be locked simultaneously
        file_lock = self._file_locks[file_path]
        
        try:
            # Try to acquire with timeout
            acquired = await asyncio.wait_for(
                file_lock.acquire(),
                timeout=1.0  # Quick timeout to check availability
            )
            
            if acquired or file_lock.locked():
                # Successfully acquired or already locked by us
                async with self._registry_lock:
                    self._lock_owners[file_path] = (worker_id, task_id, time.time())
                
                logger.info(f"Lock GRANTED: {file_path} → {worker_id}")
                return LockResponse(
                    approved=True,
                    status="granted",
                    file_path=file_path,
                    instruction=f"Lock granted for {file_path}"
                )
        
        except asyncio.TimeoutError:
            # Lock is held by another worker
            async with self._registry_lock:
                if file_path in self._lock_owners:
                    holder_id, _, _ = self._lock_owners[file_path]
                    logger.warning(f"Lock DENIED: {file_path} held by {holder_id}, requested by {worker_id}")
                    
                    # Suggest alternative
                    alternative = self._suggest_alternative(file_path)
                    return LockResponse(
                        approved=False,
                        status="denied",
                        file_path=file_path,
                        alternative=alternative,
                        denied_reason=f"File locked by {holder_id}",
                        instruction=f"Use alternative path: {alternative}"
                    )
            
            # Unknown holder
            logger.warning(f"Lock DENIED: {file_path} (unknown holder)")
            alternative = self._suggest_alternative(file_path)
            return LockResponse(
                approved=False,
                status="denied",
                file_path=file_path,
                alternative=alternative,
                denied_reason="File locked by another worker",
                instruction=f"Use alternative path: {alternative}"
            )
    
    async def release_lock(self, worker_id: str, file_path: str):
        """Release a file lock"""
        file_path = str(Path(file_path))
        
        async with self._registry_lock:
            # Check ownership
            if file_path not in self._lock_owners:
                logger.warning(f"Attempted to release non-existent lock: {file_path}")
                return
            
            owner_id, _, _ = self._lock_owners[file_path]
            if owner_id != worker_id:
                logger.warning(f"Worker {worker_id} attempted to release lock owned by {owner_id}")
                return
            
            # Release the lock
            if file_path in self._file_locks:
                file_lock = self._file_locks[file_path]
                if file_lock.locked():
                    file_lock.release()
                
                # Clean up - remove lock and ownership record
                del self._file_locks[file_path]
                del self._lock_owners[file_path]
                
                logger.info(f"Lock RELEASED: {file_path} by {worker_id}")
            else:
                logger.warning(f"Lock object not found for {file_path}")
    
    async def release_all_locks_for_worker(self, worker_id: str):
        """UPGRADE 2: Release all locks held by a specific worker
        
        Used when respawning workers to prevent lock leaks.
        """
        async with self._registry_lock:
            files_to_release = []
            
            # Find all files locked by this worker
            for file_path, (owner_id, task_id, acquired_at) in list(self._lock_owners.items()):
                if owner_id == worker_id:
                    files_to_release.append(file_path)
            
            # Release each lock
            for file_path in files_to_release:
                if file_path in self._file_locks:
                    file_lock = self._file_locks[file_path]
                    if file_lock.locked():
                        file_lock.release()
                    
                    # Clean up
                    del self._file_locks[file_path]
                    del self._lock_owners[file_path]
                    
                    logger.info(f"Lock RELEASED (bulk): {file_path} by {worker_id}")
            
            if files_to_release:
                logger.info(f"Released {len(files_to_release)} locks for worker {worker_id}")
            
            return len(files_to_release)
    
    def has_lock(self, worker_id: str, file_path: str) -> bool:
        """Check if worker has lock on file (sync method for compatibility)"""
        file_path = str(Path(file_path))
        
        if file_path not in self._lock_owners:
            return False
        
        owner_id, _, _ = self._lock_owners[file_path]
        return owner_id == worker_id
    
    async def _expire_stale_locks(self):
        """Expire locks older than LOCK_TIMEOUT_SECONDS"""
        now = time.time()
        expired = []
        
        for file_path, (owner_id, task_id, acquired_at) in list(self._lock_owners.items()):
            if now - acquired_at > self.LOCK_TIMEOUT_SECONDS:
                expired.append(file_path)
        
        for file_path in expired:
            owner_id, _, _ = self._lock_owners[file_path]
            logger.warning(f"Lock EXPIRED: {file_path} (held by {owner_id})")
            
            # Release the lock
            if file_path in self._file_locks:
                file_lock = self._file_locks[file_path]
                if file_lock.locked():
                    file_lock.release()
                del self._file_locks[file_path]
            
            del self._lock_owners[file_path]
    
    async def release_all_locks_for_worker(self, worker_id: str):
        """Release all locks held by a specific worker
        
        Used when a worker completes or when transferring to a healing worker.
        """
        released_count = 0
        for file_path, (owner_id, task_id, acquired_at) in list(self._lock_owners.items()):
            if owner_id == worker_id:
                await self.release_lock(worker_id, file_path)
                released_count += 1
        
        if released_count > 0:
            logger.info(f"Released {released_count} locks for worker {worker_id}")
        
        return released_count
    
    def _suggest_alternative(self, file_path: str) -> str:
        """Suggest alternative file path"""
        path = Path(file_path)
        stem = path.stem
        suffix = path.suffix
        parent = path.parent
        return str(parent / f"{stem}_alt{suffix}")
    
    def release(self, worker_id: str, file_path: str):
        """Sync wrapper for release_lock (for compatibility)"""
        # Create event loop if needed
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # If loop is running, schedule the coroutine
                asyncio.create_task(self.release_lock(worker_id, file_path))
            else:
                # If loop is not running, run it
                loop.run_until_complete(self.release_lock(worker_id, file_path))
        except RuntimeError:
            # No event loop, create one
            asyncio.run(self.release_lock(worker_id, file_path))
