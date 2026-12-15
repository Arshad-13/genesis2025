"""WebSocket connection registry: any number of sockets per session id (one per open tab/page).

Several frontend pages share one session id, so a session can have more than one socket at a
time, and a page's late disconnect can arrive after its replacement has connected. Therefore
(FIX_PLAN P4-1):

- ``disconnect`` removes only the exact socket object that is closing; the session's other
  sockets keep receiving data.
- Closing a socket never touches per-session state such as the DeepLOB 100-snapshot window.
  That is cleaned up only when the session itself ends (the periodic cleanup task in
  ``app/main.py`` and ``DELETE /sessions/{id}``).
"""
import logging
from typing import Dict, Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self, metrics, inference_engine=None):
        self.metrics = metrics
        # Kept for backward compatibility with existing callers; the manager no longer cleans up
        # inference state on socket close (see module docstring).
        self.inference_engine = inference_engine
        # session_id -> open sockets. A session id is present only while it has >= 1 socket, so
        # len(active_connections) is the number of sessions with an open WebSocket.
        self.active_connections: Dict[str, Set[WebSocket]] = {}
        self.websocket_to_session: Dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket, session_id: str):
        await websocket.accept()
        self.active_connections.setdefault(session_id, set()).add(websocket)
        self.websocket_to_session[websocket] = session_id
        logger.info(
            f"WebSocket connected for session {session_id} "
            f"({len(self.active_connections[session_id])} open)"
        )

    def disconnect(self, websocket: WebSocket):
        """Forget exactly this socket. Safe to call twice or for an unknown socket."""
        session_id = self.websocket_to_session.pop(websocket, None)
        if session_id is None:
            return
        sockets = self.active_connections.get(session_id)
        if sockets is not None:
            sockets.discard(websocket)
            if not sockets:
                del self.active_connections[session_id]
        remaining = len(self.active_connections.get(session_id, ()))
        logger.info(f"WebSocket disconnected for session {session_id} ({remaining} still open)")

    def connection_count(self) -> int:
        """Total number of open sockets across all sessions."""
        return len(self.websocket_to_session)

    async def send_to_session(self, session_id: str, message: dict) -> bool:
        """Send a message to every socket of a session.

        Returns True if at least one socket received it. A socket whose send fails is dropped
        from the registry (it is closed or broken), so it can't hold up later sends.
        """
        sockets = self.active_connections.get(session_id)
        if not sockets:
            return False
        delivered = False
        for websocket in list(sockets):
            try:
                await websocket.send_json(message)
                self.metrics.record_websocket_send()
                delivered = True
            except Exception as e:
                self.metrics.record_error("websocket_send_failed")
                logger.warning(f"Send failed to session {session_id}: {e}")
                self.disconnect(websocket)
        return delivered

    async def broadcast(self, message: dict):
        """Broadcast to every open socket of every session."""
        for websocket, session_id in list(self.websocket_to_session.items()):
            try:
                await websocket.send_json(message)
                self.metrics.record_websocket_send()
            except Exception as e:
                self.metrics.record_error("websocket_broadcast_failed")
                logger.warning(f"Broadcast failed to session {session_id}: {e}")
                self.disconnect(websocket)
