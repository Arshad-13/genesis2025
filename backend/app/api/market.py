"""Per-session data mode (LIVE/REPLAY) and the latest-snapshot views."""
import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.api.auth import get_current_user_id
from app.api.deps import owned_snapshots
from app.services.session_lifecycle import (
    MODES,
    SYMBOL_RE,
    get_owned_session,
    set_session_mode,
)
from app.state import runtime

router = APIRouter(tags=["Market"])
logger = logging.getLogger(__name__)


def _bad_request(message: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={"status": "error", "message": message})


@router.post("/mode")
async def set_mode(payload: dict, user_id: int = Depends(get_current_user_id)):
    """Switch one of the caller's sessions between REPLAY and LIVE (body: session_id, mode, symbol?, source?).

    Stops the session's replay feeder (or starts it again) and clears its buffers. LIVE sets the
    ingestor's symbol for the whole process: the most recent LIVE request wins, and every LIVE
    session receives that symbol.
    """
    session_id = payload.get("session_id")
    mode = payload.get("mode")
    symbol = payload.get("symbol")
    source = payload.get("source", "BINANCE")

    if not isinstance(session_id, str) or not session_id:
        return _bad_request("session_id is required")
    if mode not in MODES:
        return _bad_request("Invalid mode (expected REPLAY or LIVE)")
    if symbol is not None:
        if not isinstance(symbol, str) or not SYMBOL_RE.match(symbol.upper()):
            return _bad_request("Invalid symbol")
        symbol = symbol.upper()

    session = get_owned_session(session_id, user_id)  # 404 if missing or not the caller's
    await set_session_mode(session, mode, symbol=symbol, source=source)

    logger.info(f"Session {session_id}: MODE={session.mode}, SYMBOL={session.symbol}")
    return {
        "status": "success",
        "session_id": session_id,
        "mode": session.mode,
        "symbol": session.symbol,
        "source": runtime.active_source if session.mode == "LIVE" else None,
    }

@router.get("/features")
def get_features(snapshots: list = Depends(owned_snapshots)):
    """Recent processed snapshots of one of the caller's sessions (?session_id=), oldest first."""
    return snapshots

@router.get("/snapshot/latest")
def get_latest_snapshot(snapshots: list = Depends(owned_snapshots)):
    """The session's most recent processed snapshot (?session_id=), or {} if none yet."""
    return snapshots[-1] if snapshots else {}
