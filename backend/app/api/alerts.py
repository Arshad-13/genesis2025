"""Alerts: the analytics engine's audit log plus user-defined threshold rules."""
from typing import Optional

from fastapi import APIRouter, Depends

from app.api.auth import get_current_user_id
from app.api.deps import owned_session_ids
from app.services.session_lifecycle import get_owned_session
from app.state import alert_audit_log, alert_system

router = APIRouter(tags=["Alerts"])



@router.get("/alerts/history")
def get_engine_alert_history(limit: int = 100, session_id: Optional[str] = None,
                             mine: set = Depends(owned_session_ids)):
    """Engine alerts from the caller's sessions (narrow with ?session_id=), newest last (FIX_PLAN P3-8)."""
    return alert_audit_log.get_history(limit, session_id=session_id, session_ids=mine)

@router.get("/alerts/stats")
def get_alert_stats(mine: set = Depends(owned_session_ids)):
    """Alert counts over the caller's sessions."""
    return alert_audit_log.get_stats(session_ids=mine)

@router.post("/alerts/rules")
def add_alert_rule(payload: dict, user_id: int = Depends(get_current_user_id)):
    """Create a custom threshold rule on one of the caller's sessions (body: session_id, metric_name, operator, threshold_value)."""
    session_id = payload.get("session_id")
    metric = payload.get("metric_name")
    op = payload.get("operator")
    threshold = payload.get("threshold_value")
    
    if not all([session_id, metric, op, threshold is not None]):
        return {"status": "error", "message": "Missing required fields"}

    get_owned_session(session_id, user_id)  # 404 if missing or not the caller's
    rule = alert_system.add_rule(session_id, metric, op, threshold)
    return {"status": "success", "rule": rule}

@router.get("/alerts/rules/{session_id}")
def get_alert_rules(session_id: str, user_id: int = Depends(get_current_user_id)):
    """List a session's custom alert rules."""
    get_owned_session(session_id, user_id)
    rules = alert_system.get_rules(session_id)
    return {"status": "success", "rules": rules}

@router.delete("/alerts/rules/{session_id}")
def clear_alert_rules(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Delete all custom alert rules for a session."""
    get_owned_session(session_id, user_id)
    alert_system.clear_rules(session_id)
    return {"status": "success", "message": "Rules cleared"}

@router.get("/alerts/history/{session_id}")
def get_alert_history(session_id: str, user_id: int = Depends(get_current_user_id)):
    """Return a session's triggered custom-alert history."""
    get_owned_session(session_id, user_id)
    history = alert_system.get_history(session_id)
    return {"status": "success", "history": history}
