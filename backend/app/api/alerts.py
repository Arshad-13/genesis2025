"""Alerts: the analytics engine's audit log plus user-defined threshold rules."""
from fastapi import APIRouter

from app.state import alert_system, engine

router = APIRouter(tags=["Alerts"])



@router.get("/alerts/history")
def get_engine_alert_history(limit: int = 100):
    """Get alert audit log with optional limit."""
    return engine.alert_manager.get_alert_history(limit)

@router.get("/alerts/stats")
def get_alert_stats():
    """Get alert statistics and counts."""
    return engine.alert_manager.get_alert_stats()

@router.post("/alerts/rules")
def add_alert_rule(payload: dict):
    """Create a custom threshold rule (body: session_id, metric_name, operator, threshold_value)."""
    session_id = payload.get("session_id")
    metric = payload.get("metric_name")
    op = payload.get("operator")
    threshold = payload.get("threshold_value")
    
    if not all([session_id, metric, op, threshold is not None]):
        return {"status": "error", "message": "Missing required fields"}
        
    rule = alert_system.add_rule(session_id, metric, op, threshold)
    return {"status": "success", "rule": rule}

@router.get("/alerts/rules/{session_id}")
def get_alert_rules(session_id: str):
    """List a session's custom alert rules."""
    rules = alert_system.get_rules(session_id)
    return {"status": "success", "rules": rules}

@router.delete("/alerts/rules/{session_id}")
def clear_alert_rules(session_id: str):
    """Delete all custom alert rules for a session."""
    alert_system.clear_rules(session_id)
    return {"status": "success", "message": "Rules cleared"}

@router.get("/alerts/history/{session_id}")
def get_alert_history(session_id: str):
    """Return a session's triggered custom-alert history."""
    history = alert_system.get_history(session_id)
    return {"status": "success", "history": history}
