import logging
import asyncio
from fastapi import APIRouter, HTTPException, Depends
from managers_os.api.schemas import (
    ProjectRequest, ApprovalRequest, ChangeRequest,
    RequirementsAnswerRequest, ApprovePlanRequest,
    SessionResponse, ArchiveManifest
)
from managers_os.core.llm.provider_registry import ProviderRegistry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

# Dependency injection
def get_session_manager():
    from managers_os.main import session_manager
    if session_manager is None:
        raise HTTPException(status_code=503, detail="Service not initialized")
    return session_manager

def get_brain_agent():
    from managers_os.main import brain_agent
    return brain_agent

def get_archiver_registry():
    from managers_os.main import archiver_registry
    return archiver_registry


def _create_brain_for_session(session, sm):
    """Create and register a fresh Brain agent for a session.
    Used both when creating a new session and when reconstructing
    a Brain after a backend restart (for resume).
    """
    from managers_os.main import registry, worker_pool
    from managers_os.core.memory.state_manager import StateManager
    from managers_os.core.memory.file_lock_manager import FileLockManager
    from managers_os.core.memory.checkpoint import CheckpointManager
    from managers_os.core.security.output_sanitizer import OutputSanitizer
    from managers_os.core.security.audit_logger import AuditLogger
    from managers_os.core.events.event_bridge import SafeEventBridge
    from managers_os.core.brain.agent import BrainAgent
    from pathlib import Path

    workspace_path = Path(__file__).parent.parent / "workspace"

    state_manager = StateManager(str(workspace_path / "state"))
    lock_manager = FileLockManager(str(workspace_path / "locks"))
    checkpoint_manager = CheckpointManager(session.project_id, str(workspace_path))
    sanitizer = OutputSanitizer()
    audit_logger = AuditLogger(session.project_id, str(workspace_path))
    event_bridge = SafeEventBridge()

    sm.register_bridge(session.session_id, event_bridge)

    brain = BrainAgent(
        registry=registry,
        state_manager=state_manager,
        lock_manager=lock_manager,
        checkpoint_manager=checkpoint_manager,
        audit_logger=audit_logger,
        event_bridge=event_bridge,
        worker_pool=worker_pool,
        sanitizer=sanitizer,
        workspace_path=str(workspace_path)
    )
    sm.register_brain(session.session_id, brain)
    return brain, workspace_path


@router.post("/sessions", response_model=SessionResponse)
async def create_session(request: ProjectRequest, sm = Depends(get_session_manager)):
    """Create a new session"""
    try:
        session = await sm.create(
            description=request.description,
            codebase_path=request.codebase_path
        )

        brain, _ = _create_brain_for_session(session, sm)

        # Start brain in background
        asyncio.create_task(brain.run_session({
            "session_id": session.session_id,
            "project_id": session.project_id,
            "description": request.description
        }))

        return SessionResponse(
            session_id=session.session_id,
            project_id=session.project_id,
            state=session.state,
            created_at=session.created_at
        )
    except Exception as e:
        logger.error(f"Failed to create session: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions")
async def list_sessions(sm = Depends(get_session_manager)):
    """Get all sessions"""
    try:
        sessions = await sm.get_active_sessions()
        
        # Get actual Brain state for each session if available
        result = []
        for session in sessions:
            brain = sm.get_brain(session.session_id)
            actual_state = brain.state.value if brain else session.state
            
            result.append({
                "session_id": session.session_id,
                "project_id": session.project_id,
                "description": session.description,
                "state": actual_state,
                "created_at": session.created_at
            })
        
        return {"sessions": result}
    except Exception as e:
        logger.error(f"Failed to list sessions: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/approve")
async def approve(session_id: str, request: ApprovalRequest, sm = Depends(get_session_manager)):
    """Approve spec or tasks"""
    try:
        logger.info(f"Approval received for session {session_id}: approved={request.approved}")
        brain = sm.get_brain(session_id)
        if brain:
            await brain.handle_signal("APPROVED", {
                "approved": request.approved,
                "notes": request.notes
            })
        return {"status": "approved" if request.approved else "rejected"}
    except Exception as e:
        logger.error(f"Failed to approve: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/requirements_answer")
async def submit_requirements_answer(
    session_id: str,
    request: RequirementsAnswerRequest,
    sm = Depends(get_session_manager),
):
    """Submit user's answer to Brain's clarifying questions (Phase 0)"""
    try:
        brain = sm.get_brain(session_id)
        if not brain:
            raise HTTPException(status_code=404, detail="Brain not found for session")
        await brain.handle_signal("REQUIREMENTS_ANSWER", {"answer": request.answer})
        return {"status": "answer_received"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to submit requirements answer: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions/{session_id}/brain_questions")
async def get_brain_questions(session_id: str, sm = Depends(get_session_manager)):
    """Get Brain's clarifying questions (available when state is REQUIREMENTS_CHAT)"""
    brain = sm.get_brain(session_id)
    if not brain:
        raise HTTPException(status_code=404, detail="Brain not found for session")
    questions = getattr(brain, "pending_brain_questions", None)
    return {"questions": questions, "state": brain.state.value}


@router.post("/sessions/{session_id}/approve_plan")
async def approve_plan(
    session_id: str,
    request: ApprovePlanRequest,
    sm = Depends(get_session_manager),
):
    """Approve or reject the architect's plan (only valid when state is PLAN_READY)"""
    try:
        brain = sm.get_brain(session_id)
        if not brain:
            raise HTTPException(status_code=404, detail="Brain not found for session")
        if brain.state.value not in ("PLAN_READY", "PLAN_APPROVED"):
            raise HTTPException(
                status_code=409,
                detail=f"Plan approval not available in state {brain.state.value}",
            )
        await brain.handle_signal("PLAN_APPROVED", {
            "approved": request.approved,
            "notes": request.notes,
        })
        return {"status": "plan_approved" if request.approved else "plan_rejected"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to approve plan: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/change")
async def request_change(session_id: str, request: ChangeRequest, ba = Depends(get_brain_agent)):
    """Request a change mid-execution"""
    try:
        if ba:
            await ba.handle_signal("CHANGE_REQUESTED", {"description": request.description})
        return {"status": "change_requested"}
    except Exception as e:
        logger.error(f"Failed to request change: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/pause")
async def pause_session(session_id: str, ba = Depends(get_brain_agent)):
    """Pause session"""
    try:
        if ba:
            await ba.handle_signal("PAUSE", {})
        return {"status": "paused"}
    except Exception as e:
        logger.error(f"Failed to pause: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/resume")
async def resume_session(session_id: str, sm = Depends(get_session_manager)):
    """Resume a session — works even after backend restart.

    If the Brain is no longer in memory (backend restarted), we reconstruct it
    from disk (TASKS.json + project files are still there) and resume execution.
    Failed/skipped tasks are reset to pending; completed tasks stay completed.
    """
    try:
        session = await sm.get(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")

        brain = sm.get_brain(session_id)

        # ── Brain missing (backend restarted) — reconstruct from disk ────────
        if not brain:
            logger.info(f"[resume] Brain not in memory for {session_id} — reconstructing from disk")
            from managers_os.core.brain.agent import BrainState
            from pathlib import Path

            brain, workspace_path = _create_brain_for_session(session, sm)

            # Check if TASKS.json exists — if so, we can resume execution
            tasks_file = workspace_path / session.project_id / "brain" / "TASKS.json"
            if not tasks_file.exists():
                raise HTTPException(
                    status_code=409,
                    detail="No task plan found on disk — cannot resume. Start a new session."
                )

            # Set brain state to FAILED so _resume handles it correctly
            brain.state = BrainState.FAILED
            brain.current_session = {
                "session_id": session.session_id,
                "project_id": session.project_id,
                "description": session.description,
            }

            logger.info(f"[resume] Brain reconstructed for {session_id}, triggering resume")
            asyncio.create_task(brain._resume(brain.current_session))
            return {"status": "resumed", "previous_state": "FAILED (reconstructed after restart)"}

        # ── Brain alive — check state ─────────────────────────────────────────
        current_state = brain.state.value
        if current_state not in ("PAUSED", "PAUSED_ERROR", "EXECUTING", "FAILED"):
            raise HTTPException(
                status_code=409,
                detail=f"Session cannot be resumed from state '{current_state}'. Must be PAUSED, PAUSED_ERROR, or FAILED."
            )

        await brain.handle_signal("RESUME", {})
        return {"status": "resumed", "previous_state": current_state}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to resume: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


# ── Running processes registry (session_id → {pid, port, url}) ───────────────
_running_apps: dict = {}


@router.post("/sessions/{session_id}/run")
async def run_app(session_id: str, sm = Depends(get_session_manager)):
    """Start the generated app and return the URL it's running on.

    Detects project type automatically:
      - package.json with "dev" script → npm run dev (Vite/React)
      - requirements.txt + main.py with uvicorn/fastapi → uvicorn main:app
      - requirements.txt + main.py with Flask → flask run
      - Python script → python3 main.py
    """
    import subprocess, socket, os, signal
    from pathlib import Path

    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    code_path = Path(session.project_path) / "code"
    if not code_path.exists():
        raise HTTPException(status_code=404, detail="No code directory found")

    # Kill any existing process for this session
    if session_id in _running_apps:
        old = _running_apps[session_id]
        try:
            os.kill(old["pid"], signal.SIGTERM)
        except Exception:
            pass
        del _running_apps[session_id]

    # Find a free port starting from 9100
    def find_free_port(start=9100):
        for p in range(start, start + 100):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(('localhost', p)) != 0:
                    return p
        return start

    port = find_free_port()

    # Detect project type and build the run command
    pkg_json = code_path / "package.json"
    req_txt = code_path / "requirements.txt"
    main_py = code_path / "main.py"
    app_py = code_path / "app.py"

    cmd = None
    env = os.environ.copy()
    env["PORT"] = str(port)

    if pkg_json.exists():
        # Node/Vite project
        import json as _json
        try:
            pkg = _json.loads(pkg_json.read_text())
            scripts = pkg.get("scripts", {})
            if "dev" in scripts:
                cmd = f"npm run dev -- --port {port} --host"
            elif "start" in scripts:
                cmd = f"npm start"
            else:
                cmd = f"npx vite --port {port} --host"
        except Exception:
            cmd = f"npx vite --port {port} --host"

    elif req_txt.exists() or main_py.exists() or app_py.exists():
        entry = main_py if main_py.exists() else app_py
        if entry.exists():
            content = entry.read_text(encoding="utf-8", errors="replace")
            if "uvicorn" in content or "fastapi" in content or "FastAPI" in content:
                cmd = f"uvicorn main:app --host 0.0.0.0 --port {port}"
            elif "flask" in content or "Flask" in content:
                env["FLASK_APP"] = str(entry)
                env["FLASK_RUN_PORT"] = str(port)
                cmd = f"python3 -m flask run --host 0.0.0.0 --port {port}"
            elif "http.server" in content or "SimpleHTTPRequestHandler" in content or "socketserver" in content:
                if "--port" in content or "argparse" in content:
                    cmd = f"python3 {entry.name} --port {port} --host 0.0.0.0"
                else:
                    cmd = f"python3 -m http.server {port} --bind 0.0.0.0"
            else:
                cmd = f"python3 {entry.name}"
        else:
            cmd = f"python3 -m http.server {port} --bind 0.0.0.0"
    elif (code_path / "index.html").exists():
        # Pure static HTML — serve directly
        cmd = f"python3 -m http.server {port} --bind 0.0.0.0"
    else:
        raise HTTPException(status_code=422, detail="Cannot determine how to run this project")

    # Install dependencies first if needed
    if pkg_json.exists() and not (code_path / "node_modules").exists():
        logger.info(f"[run] Installing npm dependencies for {session_id}")
        subprocess.run("npm install", shell=True, cwd=str(code_path), timeout=120)

    if req_txt.exists():
        logger.info(f"[run] Installing pip dependencies for {session_id}")
        subprocess.run(
            f"pip install -r requirements.txt -q",
            shell=True, cwd=str(code_path), timeout=120
        )

    # Start the process
    logger.info(f"[run] Starting: {cmd} in {code_path}")
    proc = subprocess.Popen(
        cmd, shell=True, cwd=str(code_path), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True
    )

    # Wait up to 5s for the port to open
    import time
    for _ in range(10):
        time.sleep(0.5)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('localhost', port)) == 0:
                break

    _running_apps[session_id] = {"pid": proc.pid, "port": port, "cmd": cmd}
    url = f"http://localhost:{port}"
    logger.info(f"[run] App started at {url} (pid={proc.pid})")

    return {"url": url, "port": port, "pid": proc.pid, "cmd": cmd}


@router.delete("/sessions/{session_id}/run")
async def stop_app(session_id: str):
    """Stop the running app for a session."""
    import os, signal
    if session_id not in _running_apps:
        return {"status": "not_running"}
    old = _running_apps.pop(session_id)
    try:
        os.kill(old["pid"], signal.SIGTERM)
    except Exception:
        pass
    return {"status": "stopped", "pid": old["pid"]}


@router.get("/sessions/{session_id}", response_model=SessionResponse)
async def get_session(session_id: str, sm = Depends(get_session_manager)):
    """Get session state"""
    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    # Get actual Brain state if available
    brain = sm.get_brain(session_id)
    actual_state = brain.state.value if brain else session.state
    
    return SessionResponse(
        session_id=session.session_id,
        project_id=session.project_id,
        state=actual_state,
        created_at=session.created_at
    )


@router.get("/sessions/{session_id}/tasks")
async def get_tasks(session_id: str, sm = Depends(get_session_manager)):
    """Get current tasks"""
    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    # Load tasks from file
    from pathlib import Path
    from managers_os.core.memory.state_manager import AtomicFileWriter
    
    tasks_file = Path(session.project_path) / "brain" / "TASKS.json"
    if not tasks_file.exists():
        return {"tasks": []}
    
    tasks_data = AtomicFileWriter.read(str(tasks_file))
    return tasks_data


@router.get("/sessions/{session_id}/files")
async def get_files(session_id: str, sm = Depends(get_session_manager)):
    """Get recursive file tree of workspace code folder"""
    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    from pathlib import Path
    import os
    
    code_path = Path(session.project_path) / "code"
    if not code_path.exists():
        return {"files": [], "tree": {}}
    
    def build_tree(path: Path, relative_to: Path):
        """Recursively build file tree"""
        items = []
        try:
            for item in sorted(path.iterdir()):
                if item.name.startswith('.') or item.name == '__pycache__':
                    continue
                
                rel_path = str(item.relative_to(relative_to))
                
                if item.is_file():
                    items.append({
                        "name": item.name,
                        "path": rel_path,
                        "type": "file",
                        "size": item.stat().st_size
                    })
                elif item.is_dir():
                    children = build_tree(item, relative_to)
                    items.append({
                        "name": item.name,
                        "path": rel_path,
                        "type": "directory",
                        "children": children
                    })
        except PermissionError:
            pass
        
        return items
    
    tree = build_tree(code_path, code_path)
    
    return {"tree": tree, "root": str(code_path)}


@router.get("/sessions/{session_id}/files/{file_path:path}")
async def get_file_content(session_id: str, file_path: str, sm = Depends(get_session_manager)):
    """Get content of a specific file"""
    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    
    from pathlib import Path
    
    code_path = Path(session.project_path) / "code"
    full_path = code_path / file_path
    
    # Security: ensure path is within code directory
    try:
        full_path = full_path.resolve()
        code_path = code_path.resolve()
        if not str(full_path).startswith(str(code_path)):
            raise HTTPException(status_code=403, detail="Access denied")
    except:
        raise HTTPException(status_code=403, detail="Invalid path")
    
    if not full_path.exists() or not full_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    
    try:
        with open(full_path, 'r') as f:
            content = f.read()
        return {"path": file_path, "content": content}
    except UnicodeDecodeError:
        # Binary file
        return {"path": file_path, "content": "[Binary file]", "binary": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/chat")
@router.post("/sessions/{session_id}/chat")
async def chat_with_brain(session_id: str, request: dict, sm = Depends(get_session_manager)):
    """Chat with Brain — reconstructs Brain from disk if not in memory after restart."""
    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    brain = sm.get_brain(session_id)

    # Reconstruct Brain from disk if missing (backend restarted)
    if not brain:
        from managers_os.core.brain.agent import BrainState
        brain, _ = _create_brain_for_session(session, sm)
        brain.current_session = {
            "session_id": session.session_id,
            "project_id": session.project_id,
            "description": session.description,
        }
        # Set to COMPLETED so it doesn't try to re-execute
        brain.state = BrainState.COMPLETED
        logger.info(f"[chat] Brain reconstructed for {session_id} (read-only chat mode)")

    message = request.get("message", "")
    if not message:
        raise HTTPException(status_code=400, detail="Message is required")

    try:
        response = await brain.handle_chat(message, {
            "session_id": session.session_id,
            "project_id": session.project_id,
            "description": session.description
        })

        # Emit via WebSocket so Vibe UI picks it up
        event_bridge = sm.get_bridge(session_id)
        if event_bridge:
            event_bridge.on_sdk_event({
                "type": "brain_chat",
                "message": message,
                "response": response
            })

        return {"response": response}

    except Exception as e:
        logger.error(f"Chat failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions/{session_id}/events/archive/{chunk_id}")
async def get_archive_chunk(session_id: str, chunk_id: str, ar = Depends(get_archiver_registry)):
    """Get archived events chunk"""
    if session_id not in ar:
        raise HTTPException(status_code=404, detail="No archiver for session")
    
    archiver = ar[session_id]
    events = archiver.load_archive_chunk(chunk_id)
    return {"events": events}


@router.get("/sessions/{session_id}/learning")
async def get_learning_summary(session_id: str, sm = Depends(get_session_manager)):
    """Get strategy learning summary for this session
    
    Returns statistics about which healing strategies work best for different
    task types and error types. This data is used by the Brain to make
    intelligent decisions about how to fix failing tasks.
    """
    try:
        brain = sm.get_brain(session_id)
        if not brain:
            raise HTTPException(status_code=404, detail="Brain not found for session")
        
        learning_summary = brain.get_learning_summary()
        return {
            "session_id": session_id,
            "learning_data": learning_summary
        }
    except Exception as e:
        logger.error(f"Failed to get learning summary: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions/{session_id}/respawns")
async def get_respawn_statistics(session_id: str, sm = Depends(get_session_manager)):
    """Get worker respawn statistics for this session
    
    Returns information about how many times workers have been killed and
    respawned due to being stuck. This helps monitor the autonomous
    self-healing behavior of the system.
    """
    try:
        brain = sm.get_brain(session_id)
        if not brain:
            raise HTTPException(status_code=404, detail="Brain not found for session")
        
        respawn_stats = brain.get_respawn_statistics()
        return {
            "session_id": session_id,
            **respawn_stats
        }
    except Exception as e:
        logger.error(f"Failed to get respawn statistics: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/health")
async def health_check():
    """Health check"""
    return {
        "status": "healthy",
        "providers": "configured",
        "chromadb": "available"
    }


@router.get("/settings")
async def get_settings():
    """Get current settings and provider status"""
    from pathlib import Path
    from managers_os.main import registry
    import os
    
    # Load settings file
    settings_path = Path(__file__).parent.parent / "config" / "settings.json"
    with open(settings_path, "r") as f:
        import json
        settings = json.load(f)
    
    # Check which env vars are set
    env_status = {}
    for provider_name, provider_config in settings.get("providers", {}).items():
        api_key_env = provider_config.get("api_key_env", "")
        env_status[api_key_env] = bool(os.getenv(api_key_env))
    
    # Get registered providers
    registered_providers = {}
    if registry:
        for name, config in registry.configs.items():
            registered_providers[name] = {
                "type": config.provider_type.value,
                "model": config.model,
                "api_key_env": config.api_key_env,
                "api_key_set": bool(config.get_api_key()),
                "base_url": config.base_url
            }
    
    return {
        "providers": settings.get("providers", {}),
        "role_assignments": settings.get("role_assignments", {}),
        "fallback_chain": settings.get("fallback_chain", {}),
        "env_status": env_status,
        "registered_providers": registered_providers
    }


@router.put("/settings")
async def update_settings(settings_update: dict):
    """Update settings and hot-reload registry"""
    from pathlib import Path
    from managers_os.main import registry
    import json
    
    try:
        settings_path = Path(__file__).parent.parent / "config" / "settings.json"
        
        # Load current settings
        with open(settings_path, "r") as f:
            settings = json.load(f)
        
        # Update settings
        if "providers" in settings_update:
            settings["providers"].update(settings_update["providers"])
        
        if "role_assignments" in settings_update:
            settings["role_assignments"].update(settings_update["role_assignments"])
        
        if "fallback_chain" in settings_update:
            settings["fallback_chain"].update(settings_update["fallback_chain"])
        
        # Save settings
        with open(settings_path, "w") as f:
            json.dump(settings, f, indent=2)
        
        # Hot-reload registry
        if registry:
            new_registry = ProviderRegistry.from_settings(str(settings_path))
            # Update global registry
            import managers_os.main as main_module
            main_module.registry = new_registry
        
        return {"status": "success", "message": "Settings updated and registry reloaded"}
    
    except Exception as e:
        logger.error(f"Failed to update settings: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))



# ============================================================================
# V9 AUTONOMOUS ENGINEER ENDPOINTS
# ============================================================================

@router.get("/sessions/{session_id}/context")
async def get_session_context(session_id: str, ba = Depends(get_brain_agent)):
    """Get context stats for a session"""
    try:
        if not ba or not hasattr(ba, 'context_manager'):
            return {
                "total_events": 0,
                "compressed_events": 0,
                "summaries_count": 0,
                "disk_size": 0
            }
        
        stats = ba.context_manager.get_context_stats(session_id)
        return stats
    
    except Exception as e:
        logger.error(f"Failed to get context stats: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/skills")
async def get_all_skills(ba = Depends(get_brain_agent)):
    """Get all skills from global registry"""
    try:
        if not ba or not hasattr(ba, 'skills_registry'):
            return {"skills": [], "total": 0}
        
        skills = await ba.skills_registry.get_all_skills()
        
        return {
            "skills": [
                {
                    "id": skill.id,
                    "name": skill.name,
                    "problem_pattern": skill.problem_pattern,
                    "language": skill.language,
                    "tags": skill.tags,
                    "solution": skill.solution[:200],  # Truncate for list view
                    "verified": skill.verified,
                    "success_count": skill.success_count,
                    "failure_count": skill.failure_count,
                    "success_rate": skill.success_count / max(skill.success_count + skill.failure_count, 1),
                    "last_used": skill.last_used,
                    "source": skill.source
                }
                for skill in skills
            ],
            "total": len(skills)
        }
    
    except Exception as e:
        logger.error(f"Failed to get skills: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/skills/{skill_id}")
async def get_skill_detail(skill_id: str, ba = Depends(get_brain_agent)):
    """Get full details of a specific skill"""
    try:
        if not ba or not hasattr(ba, 'skills_registry'):
            raise HTTPException(status_code=404, detail="Skills registry not available")
        
        if skill_id not in ba.skills_registry.skills:
            raise HTTPException(status_code=404, detail="Skill not found")
        
        skill = ba.skills_registry.skills[skill_id]
        
        return {
            "id": skill.id,
            "name": skill.name,
            "problem_pattern": skill.problem_pattern,
            "language": skill.language,
            "tags": skill.tags,
            "solution": skill.solution,
            "code_example": skill.code_example,
            "verified": skill.verified,
            "success_count": skill.success_count,
            "failure_count": skill.failure_count,
            "created_at": skill.created_at,
            "last_used": skill.last_used,
            "source": skill.source
        }
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get skill detail: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/skills/{skill_id}")
async def delete_skill(skill_id: str, ba = Depends(get_brain_agent)):
    """Delete a skill from registry"""
    try:
        if not ba or not hasattr(ba, 'skills_registry'):
            raise HTTPException(status_code=404, detail="Skills registry not available")
        
        deleted = await ba.skills_registry.delete_skill(skill_id)
        
        if not deleted:
            raise HTTPException(status_code=404, detail="Skill not found")
        
        return {"status": "success", "message": f"Skill {skill_id} deleted"}
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to delete skill: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sessions/{session_id}/research")
async def trigger_research(session_id: str, request: dict, ba = Depends(get_brain_agent)):
    """Manually trigger a research query"""
    try:
        if not ba or not hasattr(ba, 'research_worker'):
            raise HTTPException(status_code=503, detail="Research worker not available")
        
        query = request.get("query", "")
        context = request.get("context", "")
        
        if not query:
            raise HTTPException(status_code=400, detail="Query is required")
        
        result = await ba.research_worker.research(query, context)
        
        return {
            "query": result.query,
            "summary": result.summary,
            "code_examples": result.code_examples,
            "sources": result.sources,
            "confidence": result.confidence,
            "method": result.method,
            "cached": result.cached,
            "research_time": result.research_time
        }
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to execute research: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/research/cache")
async def get_research_cache(ba = Depends(get_brain_agent)):
    """Get cached research results"""
    try:
        if not ba or not hasattr(ba, 'research_worker'):
            return {"cached_queries": [], "total": 0}
        
        cache = ba.research_worker.cache
        
        return {
            "cached_queries": [
                {
                    "query": query,
                    "method": data.get("method", "unknown"),
                    "cached_at": data.get("timestamp", 0)
                }
                for query, data in cache.items()
            ],
            "total": len(cache)
        }
    
    except Exception as e:
        logger.error(f"Failed to get research cache: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/research/cache")
async def clear_research_cache(ba = Depends(get_brain_agent)):
    """Clear research cache"""
    try:
        if not ba or not hasattr(ba, 'research_worker'):
            raise HTTPException(status_code=503, detail="Research worker not available")
        
        await ba.research_worker.clear_cache()
        
        return {"status": "success", "message": "Research cache cleared"}
    
    except Exception as e:
        logger.error(f"Failed to clear research cache: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# COST TRACKING ENDPOINTS
# ============================================================================

@router.get("/costs")
async def get_costs():
    """Get full cost breakdown"""
    try:
        from managers_os.core.monitoring.cost_tracker import get_cost_tracker
        tracker = get_cost_tracker()
        
        breakdown = tracker.get_cost_breakdown()
        recent_calls = tracker.get_recent_calls(20)
        
        return {
            "total_cost_usd": breakdown["total"],
            "breakdown": breakdown,
            "recent_calls": recent_calls
        }
    except Exception as e:
        logger.error(f"Failed to get costs: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/costs/session/{session_id}")
async def get_session_cost(session_id: str):
    """Get cost for a specific session"""
    try:
        from managers_os.core.monitoring.cost_tracker import get_cost_tracker
        tracker = get_cost_tracker()
        
        cost = tracker.get_session_cost(session_id)
        
        return {
            "session_id": session_id,
            "total_cost_usd": cost
        }
    except Exception as e:
        logger.error(f"Failed to get session cost: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/costs/summary")
async def get_cost_summary():
    """Get cost summary with most expensive operations"""
    try:
        from managers_os.core.monitoring.cost_tracker import get_cost_tracker
        tracker = get_cost_tracker()
        
        breakdown = tracker.get_cost_breakdown()
        expensive_calls = tracker.get_most_expensive_calls(10)
        
        return {
            "total_cost_usd": breakdown["total"],
            "by_model": breakdown["by_model"],
            "by_operation": breakdown["by_operation"],
            "most_expensive_calls": expensive_calls
        }
    except Exception as e:
        logger.error(f"Failed to get cost summary: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# PERFORMANCE PROFILING ENDPOINTS
# ============================================================================

@router.get("/performance")
async def get_performance():
    """Get full performance report"""
    try:
        from managers_os.core.monitoring.performance_profiler import get_performance_profiler
        profiler = get_performance_profiler()
        
        bottlenecks = profiler.get_bottlenecks(10)
        average_times = profiler.get_average_times()
        
        return {
            "bottlenecks": bottlenecks,
            "average_times": average_times
        }
    except Exception as e:
        logger.error(f"Failed to get performance data: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/performance/bottlenecks")
async def get_performance_bottlenecks():
    """Get top 10 slowest operations"""
    try:
        from managers_os.core.monitoring.performance_profiler import get_performance_profiler
        profiler = get_performance_profiler()
        
        bottlenecks = profiler.get_bottlenecks(10)
        
        return {"bottlenecks": bottlenecks}
    except Exception as e:
        logger.error(f"Failed to get bottlenecks: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/performance/session/{session_id}")
async def get_session_performance(session_id: str):
    """Get performance timeline for a session"""
    try:
        from managers_os.core.monitoring.performance_profiler import get_performance_profiler
        profiler = get_performance_profiler()
        
        timeline = profiler.get_timeline(session_id)
        
        return {
            "session_id": session_id,
            "timeline": timeline
        }
    except Exception as e:
        logger.error(f"Failed to get session performance: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# VIBE CODING SUPPORT ENDPOINTS (T4-1)
# ============================================================================

@router.get("/sessions/{session_id}/download-zip")
async def download_project_zip(session_id: str, sm = Depends(get_session_manager)):
    """Download the entire generated project as a ZIP file."""
    import io
    import zipfile
    from fastapi.responses import StreamingResponse

    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    from pathlib import Path
    code_path = Path(session.project_path) / "code"
    if not code_path.exists():
        raise HTTPException(status_code=404, detail="No code generated yet")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in code_path.rglob("*"):
            if file_path.is_file() and "__pycache__" not in str(file_path):
                zf.write(file_path, file_path.relative_to(code_path))
    buf.seek(0)

    project_name = session.description[:30].replace(" ", "_").replace("/", "_")
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{project_name}.zip"'},
    )


@router.get("/sessions/{session_id}/estimated-time")
async def get_estimated_time(session_id: str, sm = Depends(get_session_manager)):
    """Return task progress and estimated time remaining."""
    import time
    session = await sm.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    from pathlib import Path
    from managers_os.core.memory.state_manager import AtomicFileWriter

    tasks_file = Path(session.project_path) / "brain" / "TASKS.json"
    if not tasks_file.exists():
        return {"tasks_done": 0, "tasks_total": 0, "estimated_seconds_remaining": 0}

    try:
        tasks_data = AtomicFileWriter.read(str(tasks_file))
        tasks = tasks_data.get("tasks", [])
        total = len(tasks)
        done = sum(1 for t in tasks if t.get("status") in ("completed", "skipped"))
        in_progress = sum(1 for t in tasks if t.get("status") == "in_progress")

        # Estimate: use session creation time and tasks completed so far
        elapsed = time.time() - session.created_at
        avg_per_task = (elapsed / done) if done > 0 else 120  # default 2 min/task
        remaining_tasks = total - done - in_progress
        estimated_remaining = max(0, int(avg_per_task * remaining_tasks))

        return {
            "tasks_done": done,
            "tasks_total": total,
            "tasks_in_progress": in_progress,
            "estimated_seconds_remaining": estimated_remaining,
            "elapsed_seconds": int(elapsed),
        }
    except Exception as e:
        logger.error(f"Failed to get estimated time: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# REFACTORING ENDPOINTS (T6-1)
# ============================================================================

@router.post("/refactor/analyze")
async def analyze_codebase(request: dict):
    """Analyze a codebase and return a health report + refactor plan.

    Body: {"target_path": "/absolute/path/to/project"}
    """
    target_path = request.get("target_path", "")
    if not target_path:
        raise HTTPException(status_code=400, detail="target_path is required")

    from pathlib import Path as _Path
    if not _Path(target_path).exists():
        raise HTTPException(status_code=404, detail=f"Path not found: {target_path}")

    try:
        from managers_os.main import registry as _registry
        from managers_os.core.brain.refactor_planner import RefactorPlanner
        planner = RefactorPlanner(_registry)
        plan = await planner.analyze(target_path)
        report = planner.format_health_report(plan)

        return {
            "summary": plan.summary,
            "files_analyzed": plan.files_analyzed,
            "steps_count": len(plan.steps),
            "estimated_total_tokens": plan.estimated_total_tokens,
            "health_report": report,
            "steps": [
                {
                    "step_id": s.step_id,
                    "file": s.file_path,
                    "type": s.refactor_type,
                    "description": s.description,
                    "risk_level": s.risk_level,
                    "checkpoint_branch": s.checkpoint_branch,
                }
                for s in plan.steps
            ],
            "health_scores": [
                {
                    "file": s.file_path,
                    "lines": s.lines,
                    "risk": s.overall_risk,
                    "issues": s.issues,
                    "complexity": round(s.complexity_score, 2),
                    "coupling": round(s.coupling_score, 2),
                }
                for s in plan.health_scores
            ],
        }
    except Exception as e:
        logger.error(f"Refactor analysis failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/refactor/ingest")
async def ingest_existing_project(request: dict, sm = Depends(get_session_manager)):
    """Ingest an existing codebase into project memory so Foreman knows what exists.

    Body: {"project_id": "...", "code_path": "/absolute/path/to/code"}
    """
    project_id = request.get("project_id", "")
    code_path = request.get("code_path", "")

    if not project_id or not code_path:
        raise HTTPException(status_code=400, detail="project_id and code_path are required")

    from pathlib import Path as _Path
    if not _Path(code_path).exists():
        raise HTTPException(status_code=404, detail=f"Code path not found: {code_path}")

    try:
        from managers_os.main import registry as _registry
        from managers_os.core.memory.project_memory import ProjectMemory
        workspace_path = str(_Path(__file__).parent.parent / "workspace")
        mem = ProjectMemory(project_id, workspace_path)
        features = mem.ingest_existing(code_path, _registry)
        git_history = mem.get_git_history(code_path, max_commits=10)

        return {
            "project_id": project_id,
            "features_ingested": len(features),
            "features": features[:20],
            "git_commits": len(git_history),
            "recent_commits": [
                {"hash": c.hash, "message": c.message, "files": len(c.files_changed)}
                for c in git_history[:5]
            ],
            "context_preview": mem.get_context_for_brain()[:500],
        }
    except Exception as e:
        logger.error(f"Ingest failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
