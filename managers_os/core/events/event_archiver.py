import gzip
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class EventArchiver:
    """Archives events with hot window and compressed chunks"""
    
    ACTIVE_WINDOW_SIZE = 200
    ARCHIVE_CHUNK_SIZE = 1000
    
    def __init__(self, session_id: str, archive_dir: str):
        self.session_id = session_id
        self.archive_dir = Path(archive_dir)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        
        self._hot_events: deque = deque(maxlen=self.ACTIVE_WINDOW_SIZE)
        self._pending_archive: list[dict] = []
        self._archive_index: list[dict] = []
        self._total_event_count = 0
        self._seq_counter = 0
    
    def add_event(self, event: dict) -> dict:
        """Add event and return enriched version"""
        # Enrich with sequence and timestamp
        enriched = {
            **event,
            "seq": self._seq_counter,
            "ts": time.time()
        }
        self._seq_counter += 1
        self._total_event_count += 1
        
        # Add to hot window
        self._hot_events.append(enriched)
        
        # Add to pending archive
        self._pending_archive.append(enriched)
        
        # Flush if needed
        if len(self._pending_archive) >= self.ARCHIVE_CHUNK_SIZE:
            self._flush_to_archive()
        
        return enriched
    
    def get_hot_events(self) -> list[dict]:
        """Get hot window events"""
        return list(self._hot_events)
    
    def get_archive_manifest(self) -> dict:
        """Get archive manifest"""
        return {
            "total_events": self._total_event_count,
            "hot_count": len(self._hot_events),
            "chunks": self._archive_index
        }
    
    def load_archive_chunk(self, chunk_id: str) -> list[dict]:
        """Load archived chunk"""
        chunk_file = self.archive_dir / f"{chunk_id}.jsonl.gz"
        
        if not chunk_file.exists():
            logger.warning(f"Archive chunk not found: {chunk_id}")
            return []
        
        try:
            events = []
            with gzip.open(chunk_file, "rt", encoding="utf-8") as f:
                for line in f:
                    events.append(json.loads(line))
            return events
        except Exception as e:
            logger.error(f"Failed to load archive chunk {chunk_id}: {e}")
            return []
    
    def _flush_to_archive(self):
        """Flush pending events to compressed archive"""
        if not self._pending_archive:
            return
        
        chunk_id = f"chunk_{self.session_id}_{int(time.time())}"
        chunk_file = self.archive_dir / f"{chunk_id}.jsonl.gz"
        
        try:
            with gzip.open(chunk_file, "wt", encoding="utf-8") as f:
                for event in self._pending_archive:
                    f.write(json.dumps(event) + "\n")
            
            # Update index
            self._archive_index.append({
                "chunk_id": chunk_id,
                "event_count": len(self._pending_archive),
                "start_seq": self._pending_archive[0]["seq"],
                "end_seq": self._pending_archive[-1]["seq"],
                "timestamp": time.time()
            })
            
            logger.info(f"Archived {len(self._pending_archive)} events to {chunk_id}")
            self._pending_archive.clear()
        
        except Exception as e:
            logger.error(f"Failed to flush archive: {e}")
    
    def flush_all(self):
        """Flush all pending events (call on session pause/end)"""
        if self._pending_archive:
            self._flush_to_archive()
