"""Per-session DB replay control: start/pause/resume/stop, speed, rewind, seek and metadata.

Every route answers 404 unless the session exists and belongs to the caller (P3-2).
"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, Path

from app.api.auth import get_current_user_id
from app.core.db_pool import get_connection, return_connection
from app.services.session_lifecycle import get_owned_session
from app.services.sessions import UserSession

router = APIRouter(tags=["Replay"])
logger = logging.getLogger(__name__)



@router.post("/replay/{session_id}/start")
async def start_replay(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Start (or restart) DB replay for a session."""
    session = get_owned_session(session_id, user_id)
    
    session.start()
    session.replay_buffer.clear()
    return {"status": "started", **session.get_state()}

@router.post("/replay/{session_id}/pause")
async def pause_replay(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Pause DB replay for a session."""
    session = get_owned_session(session_id, user_id)
    
    session.pause()
    return {"status": "paused", **session.get_state()}

@router.post("/replay/{session_id}/resume")
async def resume_replay(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Resume a paused DB replay."""
    session = get_owned_session(session_id, user_id)
    
    session.resume()
    return {"status": "resumed", **session.get_state()}

@router.post("/replay/{session_id}/stop")
async def stop_replay(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Stop DB replay for a session."""
    session = get_owned_session(session_id, user_id)
    
    session.stop()
    return {"status": "stopped", **session.get_state()}

@router.post("/replay/{session_id}/speed/{value}")
async def set_speed(
    session_id: str,
    value: int = Path(..., ge=1, le=10, description="Replay speed multiplier (1x-10x)"),
    user_id: int = Depends(get_current_user_id),
):
    """Set the replay speed multiplier for a session."""
    session = get_owned_session(session_id, user_id)

    session.set_speed(value)
    return {"status": "success", "speed": session.speed, **session.get_state()}

@router.get("/replay/{session_id}/state")
async def get_replay_state(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Return a session's replay state (state, speed, cursor, counters)."""
    session = get_owned_session(session_id, user_id)
    
    return session.get_state()

@router.post("/replay/{session_id}/goback/{seconds}")
async def go_back(session_id: str, seconds: float, user_id: int = Depends(get_current_user_id)):
    """Rewind a session's replay by N seconds."""
    session = get_owned_session(session_id, user_id)
    
    if session.go_back(seconds):
        return {"status": "success", "message": f"Rewound by {seconds}s", **session.get_state()}
    else:
        return {"status": "error", "message": "Cannot rewind"}


def detected_anomaly_markers(session: UserSession) -> list[str]:
    """Snapshot times (ISO-8601, ascending, unique) at which this session's engine raised an anomaly.

    Read from the session's own alert history (its latest 1000 alerts), which stores each snapshot's
    timestamp and is reset on a mode switch. Only DB replay has a place on the timeline: CSV and
    LIVE snapshots carry wall-clock time. Empty until something is detected.
    """
    processor = session.analytics
    if processor is None or session.mode != "REPLAY" or session.replay_source != "DB":
        return []
    alerts = processor.analytics_engine.alert_manager.get_alert_history(limit=1000)
    return [ts.isoformat() for ts in sorted({a["timestamp"] for a in alerts})]


@router.get("/replay/{session_id}/anomaly-markers")
async def get_anomaly_markers(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Return the times of anomalies detected so far in a session's DB replay (cheap to poll: no DB query)."""
    session = get_owned_session(session_id, user_id)
    return {"status": "success", "anomaly_markers": detected_anomaly_markers(session)}


@router.get("/replay/{session_id}/metadata")
async def get_replay_metadata(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Return dataset bounds (row count, min/max ts) and detected-anomaly markers for the replay scrubber."""
    session = get_owned_session(session_id, user_id)
    conn = None
    try:
        conn = await get_connection()
        row = await conn.fetchrow("SELECT COUNT(*), MIN(ts), MAX(ts) FROM l2_orderbook")
        total_records = row[0] if row else 0
        min_ts = row[1].isoformat() if row and row[1] else None
        max_ts = row[2].isoformat() if row and row[2] else None
        
        return {
            "status": "success",
            "total_records": total_records,
            "start_time": min_ts,
            "end_time": max_ts,
            "anomaly_markers": detected_anomaly_markers(session)
        }
    except Exception as e:
        logger.error(f"Error fetching replay metadata: {e}")
        return {"status": "error", "message": str(e)}
    finally:
        if conn:
            await return_connection(conn)

@router.post("/replay/{session_id}/seek")
async def seek_replay(session_id: str, payload: dict, user_id: int = Depends(get_current_user_id)):
    """Jump a session's replay cursor to an ISO-8601 timestamp (body: {"timestamp": ...})."""
    session = get_owned_session(session_id, user_id)
    timestamp_str = payload.get("timestamp")
    if not timestamp_str:
        return {"status": "error", "message": "Missing timestamp parameter"}
        
    try:
        # standard ISO format parsing
        dt_str = timestamp_str.replace('Z', '+00:00')
        target_dt = datetime.fromisoformat(dt_str)
        session.cursor_ts = target_dt
        session.replay_buffer.clear()
        return {"status": "success", "message": f"Seeked to {timestamp_str}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}
