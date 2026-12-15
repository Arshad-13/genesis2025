"""Paper-trading strategy control: start/stop/reset, per-strategy config and saved profiles."""
import json
import logging
import os

from fastapi import APIRouter

from app.config import REPORTS_DIR
from app.services.reports import csv_service
from app.state import session_manager, strategy_manager

router = APIRouter(tags=["Strategy"])
logger = logging.getLogger(__name__)



@router.post("/strategy/{session_id}/start")
async def start_strategy(session_id: str):
    """Start the paper trading strategy for a session"""
    strategy = strategy_manager.get_or_create(session_id)
    strategy.start()
    return {"status": "started", "session_id": session_id, "is_active": strategy.is_active}

@router.post("/strategy/{session_id}/stop")
async def stop_strategy(session_id: str):
    """Stop the paper trading strategy for a session and generate CSV report"""
    strategy = strategy_manager.get_or_create(session_id)
    
    # Generate CSV report if there are trades
    report_info = None
    if strategy.trades:
        try:
            strategy_stats = {
                'realized': strategy.pnl,
                'position': strategy.position
            }
            report_info = csv_service.generate_trades_csv(session_id, strategy.trades, strategy_stats)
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
async def reset_strategy(session_id: str):
    """Reset the paper trading strategy for a session"""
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

# Backward compatibility endpoints (no session_id in path)
@router.post("/strategy/start")
async def start_strategy_default():
    """Start strategy for default session (backward compatibility)"""
    # Use first active session or return error
    sessions = session_manager.sessions
    if not sessions:
        return {"status": "error", "message": "No active sessions found. Please establish a WebSocket connection first."}
    session_id = next(iter(sessions.keys()))
    return await start_strategy(session_id)

@router.post("/strategy/stop")
async def stop_strategy_default():
    """Stop strategy for default session (backward compatibility)"""
    sessions = session_manager.sessions
    if not sessions:
        return {"status": "error", "message": "No active sessions found."}
    session_id = next(iter(sessions.keys()))
    return await stop_strategy(session_id)

@router.post("/strategy/reset")
async def reset_strategy_default():
    """Reset strategy for default session (backward compatibility)"""
    sessions = session_manager.sessions
    if not sessions:
        return {"status": "error", "message": "No active sessions found."}
    session_id = next(iter(sessions.keys()))
    return await reset_strategy(session_id)


@router.post("/strategy/{session_id}/config")
def update_strategy_config(session_id: str, payload: dict):
    """Update per-strategy parameters (body: {strategy_name: {param: value}})."""
    strategy = strategy_manager.get_or_create(session_id)
    for strategy_key, params in payload.items():
        strategy.set_config(strategy_key, params)
    return {"status": "success", "message": "Configuration updated successfully"}

@router.get("/strategy/{session_id}/config")
def get_strategy_config(session_id: str):
    """Return every strategy's current parameters for a session."""
    strategy = strategy_manager.get_or_create(session_id)
    configs = {name: s.config for name, s in strategy.strategies.items()}
    return {"status": "success", "config": configs}

@router.post("/strategy/{session_id}/profile")
def save_or_load_profile(session_id: str, payload: dict):
    """Save or load a named strategy-parameter profile (body: {"action": "save"|"load", "name": ...}). Name is not validated yet (see FIX_PLAN P3-4)."""
    action = payload.get("action")  # "save" or "load"
    profile_name = payload.get("name", "default")
    strategy = strategy_manager.get_or_create(session_id)
    
    profile_path = os.path.join(str(REPORTS_DIR), f"strategy_profile_{profile_name}.json")
    
    if action == "save":
        configs = {name: s.config for name, s in strategy.strategies.items()}
        os.makedirs(os.path.dirname(profile_path), exist_ok=True)
        with open(profile_path, "w") as f:
            json.dump(configs, f)
        return {"status": "success", "message": f"Saved profile {profile_name}"}
    elif action == "load":
        if not os.path.exists(profile_path):
            return {"status": "error", "message": f"Profile {profile_name} not found"}
        with open(profile_path, "r") as f:
            configs = json.load(f)
        for key, params in configs.items():
            strategy.set_config(key, params)
        return {"status": "success", "message": f"Loaded profile {profile_name}"}
    return {"status": "error", "message": "Invalid action"}
