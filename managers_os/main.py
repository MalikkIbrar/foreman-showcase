import os
import sys
import logging
import asyncio
from pathlib import Path
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

# Add parent directory to path for module imports
sys.path.insert(0, str(Path(__file__).parent.parent))

# Load environment variables
load_dotenv(Path(__file__).parent / ".env")

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Import components
from managers_os.core.llm.provider_registry import ProviderRegistry
from managers_os.core.memory.state_manager import StateManager
from managers_os.core.memory.file_lock_manager import FileLockManager
from managers_os.core.memory.checkpoint import CheckpointManager
from managers_os.core.memory.workspace import WorkspaceInitializer
from managers_os.core.security.output_sanitizer import OutputSanitizer
from managers_os.core.security.audit_logger import AuditLogger
from managers_os.core.events.event_bridge import SafeEventBridge
from managers_os.core.brain.agent import BrainAgent
from managers_os.orchestrator.session_manager import SessionManager
from managers_os.orchestrator.worker_pool import WorkerPool
from managers_os.core.watchdog.system_watchdog import SystemWatchdog
from managers_os.api.routes import router
from managers_os.supervision import panel as panel_api
from managers_os.supervision.job_queue import JobQueue
from managers_os.supervision.supervisor import Supervisor, SubprocessLauncher
from managers_os.api.websocket import websocket_handler

# Create FastAPI app
app = FastAPI(title="Manager's OS V9", version="1.0.0")

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global singletons
registry = None
session_manager = None
worker_pool = None
system_watchdog = None
archiver_registry = {}
supervisor = None
job_queue = None
brain_agent = None  # Global brain agent reference for API


@app.on_event("startup")
async def startup():
    """Initialize all components"""
    global registry, session_manager, worker_pool, system_watchdog, supervisor, job_queue
    
    logger.info("Starting Manager's OS V9...")
    
    # Load provider registry
    settings_path = Path(__file__).parent / "config" / "settings.json"
    registry = ProviderRegistry.from_settings(str(settings_path))
    
    # Validate providers
    await registry.validate_all_providers()
    
    # Initialize workspace
    workspace_path = Path(__file__).parent / "workspace"
    workspace_init = WorkspaceInitializer(str(workspace_path))
    
    # Initialize session manager with SQLite persistence
    session_manager = SessionManager(workspace_init, str(workspace_path))
    await session_manager.initialize()
    
    # Initialize worker pool
    worker_pool = WorkerPool(max_workers=8)
    
    # Supervision layer: persistent job queue + self-claiming worker processes + supervisor
    unattended = os.environ.get("FOREMAN_UNATTENDED", "").lower() in ("1", "true", "yes")
    job_queue = JobQueue(os.environ.get("FOREMAN_JOBS_DB", str(workspace_path / "jobs.db")))
    panel_api.set_queue(job_queue)
    launcher = SubprocessLauncher(job_queue.db_path)
    supervisor = Supervisor(job_queue, launcher)
    supervisor.start()
    n_workers = int(os.environ.get("FOREMAN_WORKERS", "2" if unattended else "0"))
    for i in range(n_workers):
        launcher.spawn(f"worker-{i + 1}")

    # Initialize and start system watchdog (always on; unattended adds auto-resume of PAUSED_ERROR sessions)
    system_watchdog = SystemWatchdog(
        session_manager=session_manager,
        worker_pool=worker_pool,
        workspace_path=str(workspace_path),
        registry=registry,
        unattended=unattended,
        supervisor=supervisor,
    )
    await system_watchdog.start()
    
    logger.info("Manager's OS V9 started successfully with system watchdog")


@app.on_event("shutdown")
async def shutdown():
    """Cleanup on shutdown"""
    logger.info("Shutting down Manager's OS V9...")
    
    # Stop watchdog + supervisor
    if system_watchdog:
        await system_watchdog.stop()
    if supervisor:
        supervisor.stop()
        for proc in supervisor.launcher.procs.values():  # workers we spawned must not outlive us
            proc.terminate()
    
    # Shutdown worker pool
    if worker_pool:
        worker_pool.shutdown()


# Mount routes
app.include_router(router)
app.include_router(panel_api.router)


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """WebSocket endpoint for real-time events"""
    await websocket_handler(websocket, session_id, session_manager, archiver_registry)


@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "name": "Manager's OS V8",
        "version": "1.0.0",
        "status": "running"
    }


def main():
    """Main entry point"""
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
