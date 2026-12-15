"""Session listing and deletion."""
from fastapi import APIRouter

from app.state import inference_engine, session_manager, strategy_manager

router = APIRouter(tags=["Sessions"])



@router.get("/sessions")
async def get_all_sessions():
    """Get all active sessions."""
    return await session_manager.get_stats()

@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str):
    """Delete a specific session and cleanup resources."""
    # Cleanup session
    await session_manager.delete_session(session_id)
    
    # Cleanup model buffers
    inference_engine.cleanup_session(session_id)
    
    # Cleanup strategy
    strategy_manager.cleanup_session(session_id)
    
    return {"status": "success", "message": f"Session {session_id} deleted"}
