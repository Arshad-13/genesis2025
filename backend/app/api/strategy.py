"""Paper-trading strategy control: start/stop/reset, per-strategy config and saved profiles.

Every route needs a session the caller owns (404 otherwise, P3-2). Profiles are stored per user
in ``REPORTS_DIR/users/<user_id>/profiles/`` and their names are validated (P3-4).
"""
import json
import logging
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.api.auth import get_current_user_id
from app.config import REPORTS_DIR
from app.services.reports import csv_service, user_reports_dir
from app.services.session_lifecycle import SessionNotFound, get_owned_session
from app.state import session_manager, strategy_manager

PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def profile_path(user_id: int, name) -> Path | None:
    """Path of a user's saved profile, or None if ``name`` is not a safe profile name."""
    if not isinstance(name, str) or not PROFILE_NAME_RE.match(name):
        return None
    base = (user_reports_dir(user_id) / "profiles").resolve()
    path = (base / f"strategy_profile_{name}.json").resolve()
    # Belt and braces: the regex already rules out separators and "..".
    if not path.is_relative_to(base) or not path.is_relative_to(Path(REPORTS_DIR).resolve()):
        return None
    return path

router = APIRouter(tags=["Strategy"])
logger = logging.getLogger(__name__)



@router.post("/strategy/{session_id}/start")
async def start_strategy(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Start the paper trading strategy for a session"""
    get_owned_session(session_id, user_id)
    strategy = strategy_manager.get_or_create(session_id)
    strategy.start()
    return {"status": "started", "session_id": session_id, "is_active": strategy.is_active}

@router.post("/strategy/{session_id}/stop")
async def stop_strategy(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Stop the paper trading strategy for a session and generate CSV report"""
    get_owned_session(session_id, user_id)
    strategy = strategy_manager.get_or_create(session_id)
    
    # Generate CSV report if there are trades
    report_info = None
    if strategy.trades:
        try:
            strategy_stats = {
                'realized': strategy.pnl,  # net of fees
                'fees': sum(s.fees for s in strategy.strategies.values()),
                'position': strategy.position
            }
            report_info = csv_service.generate_trades_csv(session_id, strategy.trades, strategy_stats, user_id=user_id)
            logger.info(f"Generated CSV report for session {session_id}: {report_info['filename']}")
        except Exception as e:
            logger.error(f"Failed to generate CSV report for session {session_id}: {e}")
    
    strategy.stop()
    
    response = {
        "status": "stopped", 
        "session_id": session_id, 
        "is_active": strategy.is_active
    }
    
    if report_info:
        response["report"] = report_info
    
    return response

@router.post("/strategy/{session_id}/reset")
async def reset_strategy(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Reset the paper trading strategy for a session"""
    get_owned_session(session_id, user_id)
    strategy = strategy_manager.get_or_create(session_id)
    strategy.reset()
    return {
        "status": "reset",
        "session_id": session_id,
        "is_active": strategy.is_active,
        "pnl": {
            "realized": strategy.pnl,
            "unrealized": 0.0,
            "total": strategy.pnl,
            "position": strategy.position
        }
    }

# Backward compatibility endpoints (no session_id in path): act on the caller's most recently
# active session.
def _default_session_id(user_id: int) -> str:
    mine = session_manager.sessions_for_user(user_id)
    if not mine:
        raise SessionNotFound("No active sessions found. Please establish a WebSocket connection first.")
    return max(mine, key=lambda s: s.last_activity).session_id

@router.post("/strategy/start")
async def start_strategy_default(user_id: int = Depends(get_current_user_id)):
    """Start strategy for the caller's most recent session (backward compatibility)"""
    return await start_strategy(_default_session_id(user_id), user_id)

@router.post("/strategy/stop")
async def stop_strategy_default(user_id: int = Depends(get_current_user_id)):
    """Stop strategy for the caller's most recent session (backward compatibility)"""
    return await stop_strategy(_default_session_id(user_id), user_id)

@router.post("/strategy/reset")
async def reset_strategy_default(user_id: int = Depends(get_current_user_id)):
    """Reset strategy for the caller's most recent session (backward compatibility)"""
    return await reset_strategy(_default_session_id(user_id), user_id)


@router.post("/strategy/{session_id}/config")
def update_strategy_config(session_id: str, payload: dict, user_id: int = Depends(get_current_user_id)):
    """Update per-strategy parameters (body: {strategy_name: {param: value}})."""
    get_owned_session(session_id, user_id)
    strategy = strategy_manager.get_or_create(session_id)
    for strategy_key, params in payload.items():
        strategy.set_config(strategy_key, params)
    return {"status": "success", "message": "Configuration updated successfully"}

@router.get("/strategy/{session_id}/config")
def get_strategy_config(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Return every strategy's current parameters for a session."""
    get_owned_session(session_id, user_id)
    strategy = strategy_manager.get_or_create(session_id)
    configs = {name: s.config for name, s in strategy.strategies.items()}
    return {"status": "success", "config": configs}

@router.post("/strategy/{session_id}/profile")
def save_or_load_profile(session_id: str, payload: dict, user_id: int = Depends(get_current_user_id)):
    """Save or load one of the caller's strategy-parameter profiles (body: {"action": "save"|"load", "name": [A-Za-z0-9_-]{1,64}})."""
    get_owned_session(session_id, user_id)
    action = payload.get("action")  # "save" or "load"
    profile_name = payload.get("name", "default")
    path = profile_path(user_id, profile_name)
    if path is None:
        return JSONResponse(status_code=400, content={
            "status": "error",
            "message": "Invalid profile name: use 1-64 letters, digits, '_' or '-'",
        })
    strategy = strategy_manager.get_or_create(session_id)
    
    if action == "save":
        configs = {name: s.config for name, s in strategy.strategies.items()}
        os.makedirs(path.parent, exist_ok=True)
        with open(path, "w") as f:
            json.dump(configs, f)
        return {"status": "success", "message": f"Saved profile {profile_name}"}
    elif action == "load":
        if not path.is_file():
            return {"status": "error", "message": f"Profile {profile_name} not found"}
        with open(path, "r") as f:
            configs = json.load(f)
        for key, params in configs.items():
            strategy.set_config(key, params)
        return {"status": "success", "message": f"Loaded profile {profile_name}"}
    return {"status": "error", "message": "Invalid action"}
