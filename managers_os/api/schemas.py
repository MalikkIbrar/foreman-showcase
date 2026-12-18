from pydantic import BaseModel
from typing import Optional


class ProjectRequest(BaseModel):
    """Request to create a new project"""
    description: str
    codebase_path: Optional[str] = None


class ApprovalRequest(BaseModel):
    """Request to approve spec or tasks"""
    approved: bool
    notes: Optional[str] = None


class ChangeRequest(BaseModel):
    """Request to change project mid-execution"""
    description: str


class RequirementsAnswerRequest(BaseModel):
    """Answer to Brain's clarifying questions"""
    answer: str


class ApprovePlanRequest(BaseModel):
    """Approve or reject the architect's plan"""
    approved: bool
    notes: Optional[str] = None


class SessionResponse(BaseModel):
    """Session information"""
    session_id: str
    project_id: str
    state: str
    created_at: float


class EventPayload(BaseModel):
    """Event payload"""
    type: str
    seq: int
    ts: float
    data: dict


class ArchiveChunk(BaseModel):
    """Archive chunk metadata"""
    chunk_id: str
    event_count: int
    start_seq: int
    end_seq: int
    timestamp: float


class ArchiveManifest(BaseModel):
    """Archive manifest"""
    total_events: int
    hot_count: int
    chunks: list[ArchiveChunk]
