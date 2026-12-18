import json
import hashlib
import logging
from pathlib import Path
from datetime import datetime

logger = logging.getLogger(__name__)


class AuditLogger:
    """Hash-chained audit log for all Brain decisions and worker actions"""
    
    def __init__(self, project_id: str, workspace_path: str):
        self.project_id = project_id
        self.log_path = Path(workspace_path) / project_id / "brain" / "AUDIT.log"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.prev_hash = "GENESIS"
        
        # Load last hash if log exists
        if self.log_path.exists():
            self._load_last_hash()
    
    def log(self, event_type: str, actor: str, data: dict):
        """Log an event with hash chaining"""
        from datetime import timezone
        timestamp = datetime.now(timezone.utc).isoformat()
        
        entry = {
            "timestamp": timestamp,
            "event_type": event_type,
            "actor": actor,
            "data": data,
            "prev_hash": self.prev_hash
        }
        
        # Compute hash of this entry
        entry_json = json.dumps(entry, sort_keys=True)
        current_hash = hashlib.sha256(entry_json.encode()).hexdigest()
        entry["hash"] = current_hash
        
        # Append to log
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        
        # Update prev_hash for next entry
        self.prev_hash = current_hash
        
        logger.debug(f"Audit log: {event_type} by {actor}")
    
    def _load_last_hash(self):
        """Load the last hash from existing log"""
        try:
            with open(self.log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
                if lines:
                    last_entry = json.loads(lines[-1])
                    self.prev_hash = last_entry.get("hash", "GENESIS")
        except Exception as e:
            logger.warning(f"Failed to load last hash: {e}")
            self.prev_hash = "GENESIS"
    
    def verify_integrity(self) -> bool:
        """Verify the integrity of the entire audit log"""
        if not self.log_path.exists():
            logger.info("No audit log to verify")
            return True
        
        try:
            with open(self.log_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            
            expected_prev_hash = "GENESIS"
            
            for line_num, line in enumerate(lines, 1):
                entry = json.loads(line)
                
                # Check prev_hash matches
                if entry.get("prev_hash") != expected_prev_hash:
                    logger.error(f"Hash chain broken at line {line_num}: expected prev_hash={expected_prev_hash}, got={entry.get('prev_hash')}")
                    return False
                
                # Verify current hash
                stored_hash = entry.pop("hash")
                entry_json = json.dumps(entry, sort_keys=True)
                computed_hash = hashlib.sha256(entry_json.encode()).hexdigest()
                
                if computed_hash != stored_hash:
                    logger.error(f"Hash mismatch at line {line_num}: computed={computed_hash}, stored={stored_hash}")
                    return False
                
                expected_prev_hash = stored_hash
            
            logger.info(f"Audit log integrity verified: {len(lines)} entries")
            return True
        
        except Exception as e:
            logger.error(f"Failed to verify audit log: {e}")
            return False
