import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class WorkspaceInitializer:
    """Initializes project workspace structure"""
    
    def __init__(self, base_workspace_path: str = "workspace"):
        self.base_path = Path(base_workspace_path)
        self.base_path.mkdir(parents=True, exist_ok=True)
    
    def create_project_workspace(self, project_id: str) -> str:
        """Create workspace structure for a project"""
        project_path = self.base_path / project_id
        
        # Create directory structure
        directories = [
            project_path / "brain",
            project_path / "workers",
            project_path / "output",
            project_path / "tests",
            project_path / "archive"
        ]
        
        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)
        
        logger.info(f"Created workspace for project: {project_id}")
        return str(project_path)
    
    def get_brain_path(self, project_id: str, filename: str) -> str:
        """Get path to brain file"""
        return str(self.base_path / project_id / "brain" / filename)
    
    def get_worker_scratch(self, project_id: str, worker_id: str) -> str:
        """Get worker scratch directory"""
        scratch_path = self.base_path / project_id / "workers" / worker_id
        scratch_path.mkdir(parents=True, exist_ok=True)
        return str(scratch_path)
    
    def get_output_path(self, project_id: str) -> str:
        """Get output directory"""
        return str(self.base_path / project_id / "output")
    
    def get_archive_path(self, project_id: str) -> str:
        """Get archive directory"""
        return str(self.base_path / project_id / "archive")
