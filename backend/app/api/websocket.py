"""WebSocket endpoint: creates the session on first connect and starts its pipeline tasks."""
import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.config import REPLAY_CSV_PATH
from app.services.pipeline import (
    session_analytics_worker_async,
    session_broadcast_loop,
    session_csv_replay_loop,
    session_replay_loop,
)
from app.state import manager, runtime, session_manager

router = APIRouter(tags=["WebSocket"])
logger = logging.getLogger(__name__)



@router.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    """WebSocket endpoint with session support."""
    # Get or create session
    session = await session_manager.get_session(session_id)
    if not session:
        session = await session_manager.create_session(session_id)
        
        # Start session-specific tasks with async worker
        asyncio.create_task(session_analytics_worker_async(session))
        
        # Special case for ModelTest: Use CSV Replay
        # Special case for ModelTest: Use CSV Replay ONLY if not in LIVE mode
        if "model-test" in session_id and runtime.mode != "LIVE":
            logger.info(f"Session {session_id} identified as ModelTest and MODE={runtime.mode}. Using CSV Replay.")
            asyncio.create_task(session_csv_replay_loop(session, str(REPLAY_CSV_PATH)))
        else:
            # In LIVE mode, or normal replay, we don't force CSV replay loop for model-test
            # If LIVE, the live_data_dispatcher will feed the queue.
            # If REPLAY, session_replay_loop will feed it from DB.
            if runtime.mode == "LIVE":
                 logger.info(f"Session {session_id} started in LIVE mode. Listening for live data.")
            else:
                 asyncio.create_task(session_replay_loop(session))
            
        asyncio.create_task(session_broadcast_loop(session))
    
    await manager.connect(websocket, session_id)
    
    try:
        # Send initial history
        await websocket.send_json({
            "type": "history",
            "data": list(session.data_buffer),
            "session_id": session_id
        })
        
        while True:
            data = await websocket.receive_text()
            logger.debug(f"Received message from session {session_id}: {data}")
    
    except WebSocketDisconnect:
        manager.disconnect(websocket)
