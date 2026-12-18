import logging
import asyncio
from fastapi import WebSocket, WebSocketDisconnect
from managers_os.core.events.event_bridge import SafeEventBridge
from managers_os.core.events.event_archiver import EventArchiver

logger = logging.getLogger(__name__)


async def websocket_handler(
    websocket: WebSocket,
    session_id: str,
    session_manager,
    archiver_registry: dict
):
    """WebSocket handler for real-time events.

    T6-4: Supports token_stream events for live LLM output streaming.
    When the Brain makes an LLM call with streaming enabled, each token
    is pushed as a {"type": "token_stream", "token": "...", "worker_id": "..."}
    event. The frontend EventStream renders these progressively.
    """
    await websocket.accept()
    logger.info(f"WebSocket connected: {session_id}")
    
    # Get session
    session = await session_manager.get(session_id)
    if not session:
        await websocket.send_json({"error": "Session not found"})
        await websocket.close()
        return
    
    # Get the event bridge for this session (created when session was created)
    bridge = session_manager.get_bridge(session_id)
    if not bridge:
        logger.warning(f"No event bridge found for session {session_id}, creating new one")
        bridge = SafeEventBridge()
        session_manager.register_bridge(session_id, bridge)
    
    # Attach bridge to THIS WebSocket connection's event loop
    bridge.attach_to_connection()  # CRITICAL: Captures asyncio.get_running_loop()
    logger.info(f"Event bridge attached to WebSocket loop for session {session_id}")
    
    # Create event archiver
    from pathlib import Path
    archive_dir = Path(session.project_path) / "archive"
    archiver = EventArchiver(session_id, str(archive_dir))
    archiver_registry[session_id] = archiver
    
    try:
        # Send initial state
        await websocket.send_json({
            "type": "initial_state",
            "hot_events": archiver.get_hot_events(),
            "archive_manifest": archiver.get_archive_manifest(),
            "session_state": session.state
        })
        
        # Consume and forward events
        async for event in bridge.consume():
            # Archive event
            enriched = archiver.add_event(event)
            
            # Send to client
            await websocket.send_json(enriched)
    
    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected: {session_id}")
    
    except Exception as e:
        logger.error(f"WebSocket error: {e}", exc_info=True)
    
    finally:
        # Cleanup
        archiver.flush_all()
        if session_id in archiver_registry:
            del archiver_registry[session_id]
        logger.info(f"WebSocket cleanup complete for session {session_id}")
