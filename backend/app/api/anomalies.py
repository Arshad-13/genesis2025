"""Anomaly views derived from one session's recent processed snapshots (?session_id=, caller's own; FIX_PLAN P3-8)."""
from fastapi import APIRouter, Depends

from app.api.deps import owned_snapshots

router = APIRouter(tags=["Anomalies"])



@router.get("/anomalies")
def get_anomalies(snapshots: list = Depends(owned_snapshots)):
    """Return recent anomalies from the snapshot buffer, with per-type detail fields whitelisted."""
    ALLOWED_KEYS = {
        "LIQUIDITY_GAP": {"gap_count", "affected_levels", "total_gap_volume", "gap_severity_score"},
        "SPOOFING": {"volume_ratio", "price_level", "side", "risk_score"},
        "LAYERING": {"side", "score", "large_order_count"},
        "QUOTE_STUFFING": {"update_rate", "avg_rate"},
        "MOMENTUM_IGNITION": {"price_change_pct", "volume", "direction"},
        "WASH_TRADING": {"avg_volume", "volume_variance", "pattern_count"},
        "ICEBERG_ORDER": {"price", "side", "fill_count", "total_volume", "avg_fill_size"},
        "HEAVY_IMBALANCE": {"side", "severity_score"},
        "SPREAD_SHOCK": {"spread_value", "avg_spread"},
        "DEPTH_SHOCK": {"depth_loss_percent"},
        "RAPID_TRADING": {"trade_count", "avg_interval_ms"},
        "UNUSUAL_TRADE_SIZE": {"trade_volume", "avg_volume", "z_score"},
        "DATA_VALIDATION_ERROR": set(),
    }

    anomalies = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                anomaly_type = a.get("type", "UNKNOWN")
                allowed_keys = ALLOWED_KEYS.get(anomaly_type, set())
                safe_extras = {k: v for k, v in a.items() if k in allowed_keys}
                anomalies.append({
                    "timestamp": snap.get("timestamp"),
                    "type": anomaly_type,
                    "severity": a.get("severity"),
                    "message": a.get("message"),
                    **safe_extras
                })
    return anomalies

@router.get("/anomalies/liquidity-gaps")
def get_liquidity_gaps(snapshots: list = Depends(owned_snapshots)):
    """Get recent liquidity gap events with detailed information."""
    gaps = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "LIQUIDITY_GAP":
                    gaps.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "gap_count": a.get("gap_count", 0),
                        "affected_levels": a.get("affected_levels", []),
                        "total_gap_volume": a.get("total_gap_volume", 0),
                        "mid_price": snap.get("mid_price")
                    })
    return gaps

@router.get("/anomalies/spoofing")
def get_spoofing_events(snapshots: list = Depends(owned_snapshots)):
    """Get recent spoofing-like behavior events."""
    spoofing = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "SPOOFING":
                    spoofing.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "side": a.get("side"),
                        "volume_ratio": a.get("volume_ratio", 0),
                        "price_level": a.get("price_level"),
                        "mid_price": snap.get("mid_price")
                    })
    return spoofing

@router.get("/anomalies/quote-stuffing")
def get_quote_stuffing_events(snapshots: list = Depends(owned_snapshots)):
    """Get recent quote stuffing events (rapid order fire/cancel)."""
    events = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "QUOTE_STUFFING":
                    events.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "update_rate": a.get("update_rate"),
                        "avg_rate": a.get("avg_rate"),
                        "mid_price": snap.get("mid_price")
                    })
    return events

@router.get("/anomalies/layering")
def get_layering_events(snapshots: list = Depends(owned_snapshots)):
    """Get recent layering/spoofing events (stacked fake orders)."""
    events = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "LAYERING":
                    events.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "side": a.get("side"),
                        "score": a.get("score"),
                        "large_order_count": a.get("large_order_count"),
                        "mid_price": snap.get("mid_price")
                    })
    return events

@router.get("/anomalies/momentum-ignition")
def get_momentum_ignition_events(snapshots: list = Depends(owned_snapshots)):
    """Get recent momentum ignition events (aggressive orders triggering algos)."""
    events = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "MOMENTUM_IGNITION":
                    events.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "price_change_pct": a.get("price_change_pct"),
                        "volume": a.get("volume"),
                        "direction": a.get("direction"),
                        "mid_price": snap.get("mid_price")
                    })
    return events

@router.get("/anomalies/wash-trading")
def get_wash_trading_events(snapshots: list = Depends(owned_snapshots)):
    """Get recent wash trading events (self-trading patterns)."""
    events = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "WASH_TRADING":
                    events.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "avg_volume": a.get("avg_volume"),
                        "volume_variance": a.get("volume_variance"),
                        "pattern_count": a.get("pattern_count"),
                        "mid_price": snap.get("mid_price")
                    })
    return events

@router.get("/anomalies/iceberg-orders")
def get_iceberg_order_events(snapshots: list = Depends(owned_snapshots)):
    """Get recent iceberg order detections (hidden large orders)."""
    events = []
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                if a.get("type") == "ICEBERG_ORDER":
                    events.append({
                        "timestamp": snap.get("timestamp"),
                        "severity": a.get("severity"),
                        "message": a.get("message"),
                        "price": a.get("price"),
                        "side": a.get("side"),
                        "fill_count": a.get("fill_count"),
                        "total_volume": a.get("total_volume"),
                        "avg_fill_size": a.get("avg_fill_size"),
                        "mid_price": snap.get("mid_price")
                    })
    return events

@router.get("/anomalies/summary")
def get_anomalies_summary(snapshots: list = Depends(owned_snapshots)):
    """Get summary statistics of all advanced anomaly types."""
    summary = {
        "quote_stuffing": 0,
        "layering": 0,
        "momentum_ignition": 0,
        "wash_trading": 0,
        "iceberg_orders": 0,
        "spoofing": 0,
        "liquidity_gaps": 0
    }
    
    for snap in snapshots:
        if "anomalies" in snap:
            for a in snap["anomalies"]:
                anomaly_type = a.get("type", "").lower().replace("_", "")
                if "quotestuffing" in anomaly_type:
                    summary["quote_stuffing"] += 1
                elif "layering" in anomaly_type:
                    summary["layering"] += 1
                elif "momentumignition" in anomaly_type:
                    summary["momentum_ignition"] += 1
                elif "washtrading" in anomaly_type:
                    summary["wash_trading"] += 1
                elif "icebergorder" in anomaly_type:
                    summary["iceberg_orders"] += 1
                elif "spoofing" in anomaly_type:
                    summary["spoofing"] += 1
                elif "liquiditygap" in anomaly_type:
                    summary["liquidity_gaps"] += 1
    
    return summary
