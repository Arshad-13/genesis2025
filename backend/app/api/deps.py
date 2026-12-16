"""Shared FastAPI dependencies for routes that read one session's data (FIX_PLAN P3-8)."""
from fastapi import Depends, Query

from app.api.auth import get_current_user_id
from app.services.session_lifecycle import get_owned_session
from app.state import session_manager


def owned_snapshots(
    session_id: str = Query(..., description="One of the caller's sessions"),
    user_id: int = Depends(get_current_user_id),
) -> list[dict]:
    """The session's recent processed snapshots, oldest first. 404 if the session is missing or not the caller's."""
    session = get_owned_session(session_id, user_id)
    return session.data_buffer.get_all()


def owned_session_ids(user_id: int = Depends(get_current_user_id)) -> set[str]:
    """Ids of the caller's current sessions."""
    return {s.session_id for s in session_manager.sessions_for_user(user_id)}
