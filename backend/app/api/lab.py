"""Microstructure Lab: rolling correlation matrix of indicators."""
import pandas as pd
from fastapi import APIRouter

from app.state import data_buffer

router = APIRouter(tags=["Lab"])



@router.get("/lab/correlations")
def get_lab_correlations():
    """Return the correlation matrix of microstructure indicators over the last 100 snapshots."""
    snaps = data_buffer.get_last(100)
    if not snaps:
        return {"correlations": [], "features": []}
        
    metrics_list = []
    for s in snaps:
        bids = s.get("bids", [])
        asks = s.get("asks", [])
        best_bid = bids[0][0] if bids else 0.0
        best_ask = asks[0][0] if asks else 0.0
        spread = best_ask - best_bid
        
        metrics_list.append({
            "Mid Price": s.get("mid_price", 0),
            "Spread": spread,
            "VPIN": s.get("vpin", 0),
            "OFI": s.get("obi", 0),
            "Spoof Risk": s.get("spoofing_risk", 0),
            "Volatility": s.get("volatility_10s", 0),
            "GARCH Vol": s.get("garch_volatility", 0),
            "Gap Severity": s.get("gap_severity_score", 0)
        })
        
    df = pd.DataFrame(metrics_list)
    corr = df.corr().fillna(0).to_numpy().tolist()
    features = list(df.columns)
    
    return {
        "correlations": corr,
        "features": features
    }
