"""ContextManager — Kiro-style rolling context with disk persistence.

Every session maintains a rolling context window:
- Recent events are kept in full
- Older events are summarized and compressed
- Everything is saved to disk atomically
- On resume, full context is reconstructed

Brain always has complete project knowledge.
Workers get only what Brain decides they need.
"""

import asyncio
import json
import time
import logging
from pathlib import Path
from typing import Optional
from dataclasses import dataclass, asdict

logger = logging.getLogger(__name__)


@dataclass
class ContextEvent:
    """Single context event"""
    event_id: str
    timestamp: float
    event_type: str  # task_start, task_complete, error, fix_applied, etc.
    data: dict


@dataclass
class ContextSummary:
    """Compressed summary of old events"""
    period: str  # e.g., "tasks 1-5"
    summary: str
    key_decisions: list[str]
    errors_resolved: list[str]
    files_created: list[str]
    timestamp: float


class ContextManager:
    """Manages rolling context with compression"""
    
    MAX_FULL_EVENTS = 50        # Keep last 50 events in full detail
    SUMMARY_THRESHOLD = 100     # After 100 events, start compressing older ones
    CONTEXT_FILE = ".context.json"  # Saved inside project workspace
    
    def __init__(self, workspace_path: str):
        self.workspace_path = Path(workspace_path)
        self.contexts: dict[str, dict] = {}  # session_id → context data
        self._lock = asyncio.Lock()

    # ============================================================================
    # UPGRADE 7: SMARTER CONTEXT MANAGEMENT
    # ============================================================================

    def __init__(self, workspace_path: str):
        self.workspace_path = Path(workspace_path)
        self.contexts: dict[str, dict] = {}  # session_id → context data
        self._lock = asyncio.Lock()

        # UPGRADE 7: Smart context tracking
        self.file_dependencies = {}  # file_path → set of imported files
        self.recent_file_changes = {}  # session_id → list of (file, timestamp)
        self.error_file_references = {}  # session_id → set of files mentioned in errors

    
    async def add_event(self, session_id: str, event: dict) -> None:
        """Add event to context. Auto-compacts when threshold hit."""
        async with self._lock:
            if session_id not in self.contexts:
                self.contexts[session_id] = {
                    "events": [],
                    "summaries": [],
                    "created_at": time.time()
                }
            
            # Add event
            event_obj = ContextEvent(
                event_id=f"evt_{len(self.contexts[session_id]['events'])}",
                timestamp=time.time(),
                event_type=event.get("type", "unknown"),
                data=event
            )
            self.contexts[session_id]["events"].append(asdict(event_obj))
            
            # Check if compaction needed AFTER adding
            # Compact if we exceed MAX_FULL_EVENTS to keep memory bounded
            if len(self.contexts[session_id]["events"]) > self.MAX_FULL_EVENTS:
                await self._compact(session_id)
            
            # Save to disk
            await self.save_to_disk(session_id)
    
    async def get_brain_context(self, session_id: str) -> dict:
        """Brain gets FULL context:
        - Complete task history
        - All worker outputs
        - All errors and fixes applied
        - Strategy learner data
        - Project structure
        - Compressed summaries of old events"""
        async with self._lock:
            if session_id not in self.contexts:
                await self.load_from_disk(session_id)
            
            if session_id not in self.contexts:
                return {"events": [], "summaries": [], "total_events": 0}
            
            ctx = self.contexts[session_id]
            return {
                "events": ctx["events"],
                "summaries": ctx["summaries"],
                "total_events": len(ctx["events"]) + sum(
                    len(s.get("key_decisions", [])) for s in ctx["summaries"]
                ),
                "created_at": ctx.get("created_at", time.time())
            }
    
    async def get_worker_context(self, session_id: str, task_id: str,
                                  brain_injected: dict) -> dict:
        """Worker gets SCOPED context — only what Brain decides:
        - Their specific task description
        - Brain-injected instructions
        - Files that already exist (just names + sizes)
        - Their own previous attempts (if retrying)
        - NOT: other workers' internals, Brain's reasoning, full project history"""
        async with self._lock:
            if session_id not in self.contexts:
                await self.load_from_disk(session_id)
            
            # Worker gets minimal context
            worker_ctx = {
                "task_id": task_id,
                "brain_instructions": brain_injected.get("instructions", ""),
                "files_list": brain_injected.get("files_list", []),
                "previous_attempts": []
            }
            
            # Find previous attempts for this task
            if session_id in self.contexts:
                for event in self.contexts[session_id]["events"]:
                    if event.get("data", {}).get("task_id") == task_id:
                        if event.get("event_type") in ["task_failed", "worker_error"]:
                            worker_ctx["previous_attempts"].append({
                                "error": event.get("data", {}).get("error", ""),
                                "timestamp": event.get("timestamp", 0)
                            })
            
            return worker_ctx
    
    async def _compact(self, session_id: str) -> None:
        """Compress old events using summarization.
        Saves summary to disk. Old events replaced with summary."""
        if session_id not in self.contexts:
            return
        
        ctx = self.contexts[session_id]
        events = ctx["events"]
        
        # Only compact if we have more than MAX_FULL_EVENTS
        if len(events) <= self.MAX_FULL_EVENTS:
            return
        
        # Keep last MAX_FULL_EVENTS, compress the rest
        events_to_compress = events[:-self.MAX_FULL_EVENTS]
        events_to_keep = events[-self.MAX_FULL_EVENTS:]
        
        # Create summary (simple version without LLM for now)
        summary = self._create_simple_summary(events_to_compress)
        
        # Update context
        ctx["summaries"].append(asdict(summary))
        ctx["events"] = events_to_keep
        
        logger.info(f"Compacted {len(events_to_compress)} events into summary for session {session_id}")
    
    def _create_simple_summary(self, events: list[dict]) -> ContextSummary:
        """Create summary from events (simple version without LLM)"""
        key_decisions = []
        errors_resolved = []
        files_created = []
        
        for event in events:
            event_type = event.get("event_type", "")
            data = event.get("data", {})
            
            if event_type == "task_complete":
                key_decisions.append(f"Completed: {data.get('task_title', 'task')}")
            elif event_type == "file_written":
                files_created.append(data.get("file", "unknown"))
            elif event_type == "error_resolved":
                errors_resolved.append(data.get("error_type", "unknown error"))
        
        start_idx = events[0].get("event_id", "0").split("_")[-1] if events else "0"
        end_idx = events[-1].get("event_id", "0").split("_")[-1] if events else "0"
        
        return ContextSummary(
            period=f"events {start_idx}-{end_idx}",
            summary=f"Processed {len(events)} events",
            key_decisions=key_decisions[:10],  # Keep top 10
            errors_resolved=errors_resolved[:10],
            files_created=list(set(files_created))[:20],  # Unique, top 20
            timestamp=time.time()
        )
    
    async def save_to_disk(self, session_id: str) -> None:
        """Atomic write to .context.json in project workspace"""
        if session_id not in self.contexts:
            return
        
        context_file = self.workspace_path / session_id / self.CONTEXT_FILE
        context_file.parent.mkdir(parents=True, exist_ok=True)
        
        # Atomic write: write to temp, then rename
        temp_file = context_file.with_suffix(".json.tmp")
        
        try:
            with open(temp_file, "w") as f:
                json.dump(self.contexts[session_id], f, indent=2)
            
            temp_file.rename(context_file)
            logger.debug(f"Saved context for session {session_id}")
        
        except Exception as e:
            logger.error(f"Failed to save context for {session_id}: {e}")
            if temp_file.exists():
                temp_file.unlink()
    
    async def load_from_disk(self, session_id: str) -> None:
        """Load context on session resume — full reconstruction"""
        context_file = self.workspace_path / session_id / self.CONTEXT_FILE
        
        if not context_file.exists():
            logger.debug(f"No context file for session {session_id}")
            return
        
        try:
            with open(context_file) as f:
                self.contexts[session_id] = json.load(f)
            
            logger.info(f"Loaded context for session {session_id}: "
                       f"{len(self.contexts[session_id]['events'])} events, "
                       f"{len(self.contexts[session_id]['summaries'])} summaries")
        
        except Exception as e:
            logger.error(f"Failed to load context for {session_id}: {e}")
    
    def get_context_stats(self, session_id: str) -> dict:
        """Return event count, compressed count, disk size for monitoring"""
        if session_id not in self.contexts:
            return {"total_events": 0, "compressed_events": 0, "disk_size": 0}
        
        ctx = self.contexts[session_id]
        
        # Calculate disk size
        context_file = self.workspace_path / session_id / self.CONTEXT_FILE
        disk_size = context_file.stat().st_size if context_file.exists() else 0
        
        compressed_count = sum(
            len(s.get("key_decisions", [])) for s in ctx.get("summaries", [])
        )
        
        return {
            "total_events": len(ctx.get("events", [])),
            "compressed_events": compressed_count,
            "summaries_count": len(ctx.get("summaries", [])),
            "disk_size": disk_size
        }


    # ============================================================================
    # UPGRADE 7: SMART CONTEXT METHODS
    # ============================================================================

    def parse_error_for_files(self, error_message: str) -> set[str]:
        """UPGRADE 7: Extract file references from error messages"""
        import re

        files = set()

        # Pattern 1: File paths in quotes
        quoted_files = re.findall(r'["\']([^"\']+\.py)["\']', error_message)
        files.update(quoted_files)

        # Pattern 2: File paths in "File X, line Y"
        file_line_pattern = re.findall(r'File "([^"]+)"', error_message)
        files.update(file_line_pattern)

        # Pattern 3: Module names (convert to file paths)
        module_pattern = re.findall(r'module ["\']([^"\']+)["\']', error_message)
        for module in module_pattern:
            # Convert module.name to module/name.py
            file_path = module.replace('.', '/') + '.py'
            files.add(file_path)

        # Pattern 4: Import errors
        import_pattern = re.findall(r'cannot import name .* from ["\']([^"\']+)["\']', error_message)
        files.update(import_pattern)

        return files

    def track_file_dependencies(self, file_path: str, content: str):
        """UPGRADE 7: Track import dependencies for a file"""
        import re

        dependencies = set()

        # Extract import statements
        import_pattern = r'^(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))'
        imports = re.findall(import_pattern, content, re.MULTILINE)

        for from_module, import_module in imports:
            module = from_module or import_module

            # Skip standard library
            if module.split('.')[0] in ['os', 'sys', 'json', 'time', 'datetime', 're',
                                        'pathlib', 'typing', 'asyncio', 'logging']:
                continue

            # Convert module to file path
            dep_path = module.replace('.', '/') + '.py'
            dependencies.add(dep_path)

        self.file_dependencies[file_path] = dependencies
        logger.debug(f"Tracked {len(dependencies)} dependencies for {file_path}")

    def track_file_change(self, session_id: str, file_path: str):
        """UPGRADE 7: Track recent file changes"""
        if session_id not in self.recent_file_changes:
            self.recent_file_changes[session_id] = []

        # Add to recent changes
        self.recent_file_changes[session_id].append({
            'file': file_path,
            'timestamp': time.time()
        })

        # Keep only last 20 changes
        self.recent_file_changes[session_id] = self.recent_file_changes[session_id][-20:]

    def get_relevant_files(self, session_id: str, error_message: str = None,
                          current_file: str = None) -> list[str]:
        """UPGRADE 7: Get only relevant files based on context

        Returns files that are:
        1. Mentioned in error messages
        2. Dependencies of current file
        3. Recently modified
        """
        relevant_files = set()

        # 1. Files from error messages
        if error_message:
            error_files = self.parse_error_for_files(error_message)
            relevant_files.update(error_files)

            # Track for future reference
            if session_id not in self.error_file_references:
                self.error_file_references[session_id] = set()
            self.error_file_references[session_id].update(error_files)

        # 2. Dependencies of current file
        if current_file and current_file in self.file_dependencies:
            relevant_files.update(self.file_dependencies[current_file])

        # 3. Recently modified files (last 5)
        if session_id in self.recent_file_changes:
            recent = self.recent_file_changes[session_id][-5:]
            relevant_files.update(f['file'] for f in recent)

        # 4. Files from previous errors in this session
        if session_id in self.error_file_references:
            relevant_files.update(self.error_file_references[session_id])

        return list(relevant_files)

    def get_context_efficiency_stats(self, session_id: str) -> dict:
        """UPGRADE 7: Get stats on context efficiency"""
        return {
            'tracked_dependencies': len(self.file_dependencies),
            'recent_changes': len(self.recent_file_changes.get(session_id, [])),
            'error_referenced_files': len(self.error_file_references.get(session_id, set())),
            'total_files_tracked': len(set(
                f['file'] for f in self.recent_file_changes.get(session_id, [])
            ))
        }

