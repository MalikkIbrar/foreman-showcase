import os
import json
import hashlib
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class AtomicFileWriter:
    """Atomic file write using os.replace pattern"""
    
    @staticmethod
    def write(path: str, data: dict) -> str:
        """Write data atomically and return SHA-256 hash"""
        content = json.dumps(data, indent=2, ensure_ascii=False)
        tmp = path + ".tmp"
        
        # Write to temp file with fsync
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        
        # Atomic replace
        os.replace(tmp, path)
        
        # Return hash
        return hashlib.sha256(content.encode()).hexdigest()
    
    @staticmethod
    def read(path: str) -> dict:
        """Read JSON file"""
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)


class StateManager:
    """Manages brain state files with atomic writes and cache synchronization"""
    
    def __init__(self, project_path: str):
        self.project_path = Path(project_path)
        self.brain_path = self.project_path / "brain"
        self.brain_path.mkdir(parents=True, exist_ok=True)
        
        self.tasks_file = self.brain_path / "TASKS.json"
        self.registry_file = self.brain_path / "FILE_REGISTRY.json"
        self.checkpoint_file = self.brain_path / "CHECKPOINT.json"
        self.memory_file = self.brain_path / "MEMORY.md"
        self.integrity_file = self.brain_path / "INTEGRITY.json"
        self.spec_file = self.brain_path / "SPEC.md"
    
    async def update_task(self, task_id: str, updates: dict):
        """Update a task atomically"""
        # Load current tasks
        tasks = AtomicFileWriter.read(str(self.tasks_file))
        
        # Find and update task
        if "tasks" not in tasks:
            tasks["tasks"] = []
        
        for task in tasks["tasks"]:
            if task.get("id") == task_id:
                task.update(updates)
                break
        
        # Atomic write
        file_hash = AtomicFileWriter.write(str(self.tasks_file), tasks)
        
        # Update integrity
        await self._update_integrity("TASKS.json", file_hash)
        
        # Best-effort cache sync (non-fatal)
        try:
            await self._sync_sqlite_cache("tasks", tasks)
        except Exception as e:
            logger.warning(f"SQLite cache sync failed (non-fatal): {e}")
        
        try:
            await self._sync_chromadb_cache("tasks", tasks)
        except Exception as e:
            logger.warning(f"ChromaDB cache sync failed (non-fatal): {e}")
    
    async def update_file_registry(self, lock_state: dict):
        """Update file lock registry atomically"""
        file_hash = AtomicFileWriter.write(str(self.registry_file), lock_state)
        await self._update_integrity("FILE_REGISTRY.json", file_hash)
    
    async def update_checkpoint(self, checkpoint: dict):
        """Update checkpoint atomically"""
        file_hash = AtomicFileWriter.write(str(self.checkpoint_file), checkpoint)
        await self._update_integrity("CHECKPOINT.json", file_hash)
    
    async def update_memory(self, memory_content: str):
        """Update memory file atomically"""
        tmp = str(self.memory_file) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(memory_content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(self.memory_file))
        
        # Hash and update integrity
        file_hash = hashlib.sha256(memory_content.encode()).hexdigest()
        await self._update_integrity("MEMORY.md", file_hash)
    
    async def _update_integrity(self, filename: str, file_hash: str):
        """Update integrity file with new hash"""
        integrity = AtomicFileWriter.read(str(self.integrity_file))
        if "hashes" not in integrity:
            integrity["hashes"] = {}
        integrity["hashes"][filename] = file_hash
        AtomicFileWriter.write(str(self.integrity_file), integrity)
    
    async def validate_and_repair_caches(self):
        """Validate caches against file hashes and rebuild if diverged"""
        logger.info("Validating caches against canonical files...")
        
        integrity = AtomicFileWriter.read(str(self.integrity_file))
        stored_hashes = integrity.get("hashes", {})
        
        # Check each brain file
        for filename in ["TASKS.json", "FILE_REGISTRY.json", "CHECKPOINT.json", "MEMORY.md"]:
            filepath = self.brain_path / filename
            if not filepath.exists():
                continue
            
            # Compute current hash
            if filename.endswith(".md"):
                with open(filepath, "r", encoding="utf-8") as f:
                    content = f.read()
                current_hash = hashlib.sha256(content.encode()).hexdigest()
            else:
                data = AtomicFileWriter.read(str(filepath))
                content = json.dumps(data, indent=2, ensure_ascii=False)
                current_hash = hashlib.sha256(content.encode()).hexdigest()
            
            # Compare with stored hash
            stored_hash = stored_hashes.get(filename)
            if stored_hash != current_hash:
                logger.warning(f"{filename} hash diverged - rebuilding caches")
                await self._rebuild_cache_for_file(filename)
                # Update integrity with current hash
                await self._update_integrity(filename, current_hash)
    
    async def _rebuild_cache_for_file(self, filename: str):
        """Rebuild cache for a specific file"""
        logger.info(f"Rebuilding cache for {filename}")
        # Placeholder - actual cache rebuild logic would go here
        pass
    
    async def _sync_sqlite_cache(self, table: str, data: dict):
        """Best-effort SQLite cache sync"""
        # Placeholder - actual SQLite sync would go here
        pass
    
    async def _sync_chromadb_cache(self, collection: str, data: dict):
        """Best-effort ChromaDB cache sync"""
        # Placeholder - actual ChromaDB sync would go here
        pass
