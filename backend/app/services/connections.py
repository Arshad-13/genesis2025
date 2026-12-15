"""WebSocket connection registry: one socket per session id."""
import logging
from typing import Dict

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self, metrics, inference_engine=None):
        self.metrics = metrics
        self.inference_engine = inference_engine
        self.active_connections: Dict[str, WebSocket] = {}
        self.websocket_to_session: Dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket, session_id: str):
        await websocket.accept()
        self.active_connections[session_id] = websocket
        self.websocket_to_session[websocket] = session_id
        logger.info(f"WebSocket connected for session {session_id}")

    def disconnect(self, websocket: WebSocket):
        session_id = self.websocket_to_session.get(websocket)
        if session_id:
            if session_id in self.active_connections:
                del self.active_connections[session_id]
            del self.websocket_to_session[websocket]
            
            # Cleanup inference buffers for this session
            if self.inference_engine:
                self.inference_engine.cleanup_session(session_id)
            
            logger.info(f"WebSocket disconnected for session {session_id}")

    async def send_to_session(self, session_id: str, message: dict):
        """Send message to specific session."""
        websocket = self.active_connections.get(session_id)
        if websocket:
            try:
                await websocket.send_json(message)
                self.metrics.record_websocket_send()
                return True
            except Exception as e:
                self.metrics.record_error("websocket_send_failed")
                logger.warning(f"Send failed to session {session_id}: {e}")
                return False
        return False

    async def broadcast(self, message: dict):
        """Broadcast to all connected sessions."""
        for session_id, ws in list(self.active_connections.items()):
            try:
                await ws.send_json(message)
                self.metrics.record_websocket_send()
            except Exception as e:
                self.metrics.record_error("websocket_broadcast_failed")
                logger.warning(f"Broadcast failed to session {session_id}: {e}")
