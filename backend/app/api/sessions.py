"""Session listing and deletion (the caller's own sessions only)."""
from fastapi import APIRouter, Depends

from app.api.auth import get_current_user_id
from app.services.session_lifecycle import end_session, get_owned_session
from app.state import session_manager

router = APIRouter(tags=["Sessions"])



@router.get("/sessions")
async def get_all_sessions(user_id: int = Depends(get_current_user_id)):
    """List the caller's sessions (counts plus each session's state)."""
    return await session_manager.get_stats(user_id=user_id)

@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Delete one of the caller's sessions: stop its feeder and workers, free model and strategy state."""
    get_owned_session(session_id, user_id)  # 404 if missing or not the caller's
    await end_session(session_id)
    return {"status": "success", "message": f"Session {session_id} deleted"}
