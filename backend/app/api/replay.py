"""Per-session DB replay control: start/pause/resume/stop, speed, rewind, seek and metadata."""
import logging
from datetime import datetime

from fastapi import APIRouter, Path

from app.core.db_pool import get_connection, return_connection
from app.state import session_manager

router = APIRouter(tags=["Replay"])
logger = logging.getLogger(__name__)



@router.post("/replay/{session_id}/start")
async def start_replay(session_id: str):
    """Start (or restart) DB replay for a session."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
    
    session.start()
    session.replay_buffer.clear()
    return {"status": "started", **session.get_state()}

@router.post("/replay/{session_id}/pause")
async def pause_replay(session_id: str):
    """Pause DB replay for a session."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
    
    session.pause()
    return {"status": "paused", **session.get_state()}

@router.post("/replay/{session_id}/resume")
async def resume_replay(session_id: str):
    """Resume a paused DB replay."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
    
    session.resume()
    return {"status": "resumed", **session.get_state()}

@router.post("/replay/{session_id}/stop")
async def stop_replay(session_id: str):
    """Stop DB replay for a session."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
    
    session.stop()
    return {"status": "stopped", **session.get_state()}

@router.post("/replay/{session_id}/speed/{value}")
async def set_speed(
    session_id: str,
    value: int = Path(..., ge=1, le=10, description="Replay speed multiplier (1x-10x)")
):
    """Set the replay speed multiplier for a session."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}

    session.set_speed(value)
    return {"status": "success", "speed": session.speed, **session.get_state()}

@router.get("/replay/{session_id}/state")
async def get_replay_state(session_id: str):
    """Return a session's replay state (state, speed, cursor, counters)."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
    
    return session.get_state()

@router.post("/replay/{session_id}/goback/{seconds}")
async def go_back(session_id: str, seconds: float):
    """Rewind a session's replay by N seconds."""
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
    
    if session.go_back(seconds):
        return {"status": "success", "message": f"Rewound by {seconds}s", **session.get_state()}
    else:
        return {"status": "error", "message": "Cannot rewind"}


@router.get("/replay/{session_id}/metadata")
async def get_replay_metadata(session_id: str):
    """Return dataset bounds (row count, min/max ts) and timeline markers for the replay scrubber."""
    conn = None
    try:
        conn = await get_connection()
        row = await conn.fetchrow("SELECT COUNT(*), MIN(ts), MAX(ts) FROM l2_orderbook")
        total_records = row[0] if row else 0
        min_ts = row[1].isoformat() if row and row[1] else None
        max_ts = row[2].isoformat() if row and row[2] else None
        
        # Fetch mock anomaly timestamps for timeline markers
        anomaly_rows = await conn.fetch("SELECT DISTINCT ts FROM l2_orderbook ORDER BY ts LIMIT 15")
        anomaly_ts = [r[0].isoformat() for r in anomaly_rows]
        
        return {
            "status": "success",
            "total_records": total_records,
            "start_time": min_ts,
            "end_time": max_ts,
            "anomaly_markers": anomaly_ts
        }
    except Exception as e:
        logger.error(f"Error fetching replay metadata: {e}")
        return {"status": "error", "message": str(e)}
    finally:
        if conn:
            await return_connection(conn)

@router.post("/replay/{session_id}/seek")
async def seek_replay(session_id: str, payload: dict):
    """Jump a session's replay cursor to an ISO-8601 timestamp (body: {"timestamp": ...})."""
    timestamp_str = payload.get("timestamp")
    if not timestamp_str:
        return {"status": "error", "message": "Missing timestamp parameter"}
        
    session = await session_manager.get_session(session_id)
    if not session:
        return {"status": "error", "message": "Session not found"}
        
    try:
        # standard ISO format parsing
        dt_str = timestamp_str.replace('Z', '+00:00')
        target_dt = datetime.fromisoformat(dt_str)
        session.cursor_ts = target_dt
        session.replay_buffer.clear()
        return {"status": "success", "message": f"Seeked to {timestamp_str}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}
