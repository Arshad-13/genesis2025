"""WebSocket endpoint: authenticates the handshake, creates or attaches to the caller's session.

Session creation, the per-user cap and the feeder tasks live in app/services/session_lifecycle.py.
"""
import logging
from datetime import datetime
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from app.api.auth import resolve_user_id
from app.config import ALLOWED_ORIGINS
from app.services.session_lifecycle import (
    MODES,
    SYMBOL_RE,
    SessionAccessError,
    is_valid_session_id,
    open_session_for_websocket,
)
from app.state import manager

router = APIRouter(tags=["WebSocket"])
logger = logging.getLogger(__name__)

POLICY_VIOLATION = status.WS_1008_POLICY_VIOLATION


def _origin_allowed(websocket: WebSocket) -> bool:
    """Block cross-site WebSocket hijacking: a browser Origin must be an allowed frontend or this host."""
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # non-browser clients send no Origin; the cookie/token check still applies
    if origin.rstrip("/") in ALLOWED_ORIGINS:
        return True
    return urlparse(origin).netloc == websocket.headers.get("host")


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    session_id: str,
    mode: Optional[str] = None,
    symbol: Optional[str] = None,
):
    """Stream a session's snapshots. Needs the access_token cookie; closes with 1008 if refused.

    The first connect creates the session for the caller. Optional query ``mode=LIVE|REPLAY``
    (and ``symbol`` for LIVE) sets a new session's initial mode; it's ignored for an existing one.
    """
    async def refuse(reason: str):
        # Accept, then close with 1008: closing before accept() makes the server answer the
        # handshake with HTTP 403, which browsers report only as close code 1006 (no reason).
        # Nothing is sent between the two, so a refused client never sees session data.
        logger.warning(f"WebSocket refused for session {session_id!r}: {reason}")
        await websocket.accept()
        await websocket.close(code=POLICY_VIOLATION, reason=reason)

    if not _origin_allowed(websocket):
        return await refuse("Origin not allowed")

    user_id = resolve_user_id(websocket.cookies, websocket.headers)
    if user_id is None:
        return await refuse("Not authenticated")

    if not is_valid_session_id(session_id):
        return await refuse("Invalid session id")

    initial_mode = mode.upper() if mode else None
    if initial_mode is not None and initial_mode not in MODES:
        return await refuse("Invalid mode")
    symbol = symbol.upper() if symbol else None
    if symbol is not None and not SYMBOL_RE.match(symbol):
        return await refuse("Invalid symbol")

    try:
        session = await open_session_for_websocket(session_id, user_id, initial_mode, symbol)
    except SessionAccessError as e:
        return await refuse(e.reason)

    session.ws_connections += 1
    session.detached_since = None
    try:
        await manager.connect(websocket, session_id)

        # Send initial history
        await websocket.send_json({
            "type": "history",
            "data": session.data_buffer.get_all(),
            "session_id": session_id,
            "mode": session.mode,
            "symbol": session.symbol,
        })

        while True:
            data = await websocket.receive_text()
            logger.debug(f"Received message from session {session_id}: {data}")

    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)
        session.ws_connections = max(0, session.ws_connections - 1)
        if session.ws_connections == 0:
            session.detached_since = datetime.now()
