import logging
import time
import uuid
import aiosqlite
from dataclasses import dataclass
from typing import Optional
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class Session:
    """Session data"""
    session_id: str
    project_id: str
    project_path: str
    state: str
    description: str
    created_at: float


class SessionManager:
    """Manages sessions with SQLite persistence"""
    
    def __init__(self, workspace_initializer, workspace_path: str):
        self.workspace_init = workspace_initializer
        self.workspace_path = Path(workspace_path)
        self.db_path = self.workspace_path / "sessions.db"
        self.sessions: dict[str, Session] = {}
        self.bridges: dict[str, any] = {}  # session_id → event_bridge
        self.brains: dict[str, any] = {}  # session_id → brain_agent
    
    async def initialize(self):
        """Initialize database and load existing sessions"""
        # Ensure workspace directory exists
        self.workspace_path.mkdir(parents=True, exist_ok=True)
        
        # Create table if not exists
        async with aiosqlite.connect(str(self.db_path)) as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    project_path TEXT NOT NULL,
                    state TEXT NOT NULL,
                    description TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            await db.commit()
        
        # Load existing sessions into memory
        await self._load_sessions()
        logger.info(f"SessionManager initialized with {len(self.sessions)} sessions from database")
    
    async def _load_sessions(self):
        """Load all sessions from database into memory"""
        async with aiosqlite.connect(str(self.db_path)) as db:
            async with db.execute("SELECT session_id, project_id, project_path, state, description, created_at FROM sessions") as cursor:
                async for row in cursor:
                    session = Session(
                        session_id=row[0],
                        project_id=row[1],
                        project_path=row[2],
                        state=row[3],
                        description=row[4],
                        created_at=row[5]
                    )
                    self.sessions[session.session_id] = session
    
    async def create(self, description: str, codebase_path: Optional[str] = None) -> Session:
        """Create new session"""
        session_id = str(uuid.uuid4())
        project_id = f"project_{int(time.time())}"
        
        # Create workspace
        project_path = self.workspace_init.create_project_workspace(project_id)
        
        session = Session(
            session_id=session_id,
            project_id=project_id,
            project_path=project_path,
            state="IDLE",
            description=description,
            created_at=time.time()
        )
        
        # Save to memory
        self.sessions[session_id] = session
        
        # Save to database
        async with aiosqlite.connect(str(self.db_path)) as db:
            await db.execute(
                "INSERT INTO sessions (session_id, project_id, project_path, state, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (session.session_id, session.project_id, session.project_path, session.state, session.description, session.created_at)
            )
            await db.commit()
        
        logger.info(f"Created session: {session_id}")
        
        return session
    
    async def update_state(self, session_id: str, new_state: str):
        """Update session state in both memory and database"""
        session = self.sessions.get(session_id)
        if session:
            session.state = new_state
            
            # Update database
            async with aiosqlite.connect(str(self.db_path)) as db:
                await db.execute(
                    "UPDATE sessions SET state = ? WHERE session_id = ?",
                    (new_state, session_id)
                )
                await db.commit()
            
            logger.info(f"Updated session {session_id} state to {new_state}")
    
    async def get(self, session_id: str) -> Optional[Session]:
        """Get session"""
        return self.sessions.get(session_id)
    
    async def get_active_sessions(self) -> list[Session]:
        """Get all active sessions from database"""
        # Reload from database to ensure we have latest data
        await self._load_sessions()
        return list(self.sessions.values())
    
    async def pause(self, session_id: str):
        """Pause session"""
        await self.update_state(session_id, "PAUSED")
    
    async def signal(self, session_id: str, signal_type: str, data: dict):
        """Send signal to session's brain"""
        # This would be handled by the brain agent
        logger.info(f"Signal to {session_id}: {signal_type}")
    
    def register_bridge(self, session_id: str, bridge):
        """Register event bridge for session"""
        self.bridges[session_id] = bridge
        logger.info(f"Registered bridge for session: {session_id}")
    
    def get_bridge(self, session_id: str):
        """Get event bridge for session"""
        return self.bridges.get(session_id)
    
    def unregister_bridge(self, session_id: str):
        """Unregister event bridge"""
        if session_id in self.bridges:
            del self.bridges[session_id]
            logger.info(f"Unregistered bridge for session: {session_id}")

    def register_brain(self, session_id: str, brain):
        """Register brain agent for session"""
        self.brains[session_id] = brain
        logger.info(f"Registered brain for session: {session_id}")
    
    def get_brain(self, session_id: str):
        """Get brain agent for session"""
        return self.brains.get(session_id)
    
    def unregister_brain(self, session_id: str):
        """Unregister brain agent"""
        if session_id in self.brains:
            del self.brains[session_id]
            logger.info(f"Unregistered brain for session: {session_id}")
