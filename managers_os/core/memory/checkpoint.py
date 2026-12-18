import logging
from pathlib import Path
from typing import Optional
from managers_os.core.memory.state_manager import AtomicFileWriter

logger = logging.getLogger(__name__)


class CheckpointManager:
    """Manages session checkpoints for pause/resume"""
    
    def __init__(self, project_id: str, workspace_path: str):
        self.project_id = project_id
        self.workspace_path = Path(workspace_path)
        self.checkpoint_file = self.workspace_path / project_id / "brain" / "CHECKPOINT.json"
        self.checkpoint_file.parent.mkdir(parents=True, exist_ok=True)
    
    def save(self, state: dict):
        """Save checkpoint atomically"""
        logger.info(f"Saving checkpoint for {self.project_id}")
        AtomicFileWriter.write(str(self.checkpoint_file), state)
    
    def load(self) -> Optional[dict]:
        """Load checkpoint if exists"""
        if not self.checkpoint_file.exists():
            logger.info(f"No checkpoint found for {self.project_id}")
            return None
        
        checkpoint = AtomicFileWriter.read(str(self.checkpoint_file))
        logger.info(f"Loaded checkpoint for {self.project_id}: state={checkpoint.get('state')}")
        return checkpoint
    
    def get_resume_prompt(self) -> str:
        """Get Brain system prompt injection for resumption"""
        checkpoint = self.load()
        if not checkpoint:
            return ""
        
        return f"""
RESUMING FROM CHECKPOINT:
- Previous state: {checkpoint.get('state')}
- Last completed task: {checkpoint.get('last_completed_task')}
- In-progress tasks: {checkpoint.get('in_progress_tasks', [])}
- Timestamp: {checkpoint.get('timestamp')}

Read MEMORY.md for full project context. For each in-progress task, check workers/{{worker_id}}/ 
for partial output. If >70% complete, continue; otherwise reset to pending.
"""
