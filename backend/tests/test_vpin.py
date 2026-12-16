"""VPIN: unavailable without trade prints, held between buckets (FIX_PLAN P2-11)."""
from datetime import datetime, timedelta

from app.services.analytics.core import AnalyticsEngine

T0 = datetime(2023, 1, 19, 12, 0, 0)


def book(i, trade_volume=0, buy=True):
    bid, ask = 20000.0, 20000.1
    snap = {
        "timestamp": (T0 + timedelta(milliseconds=250 * i)).isoformat(),
        "bids": [[bid - 0.1 * k, 1.0 + k] for k in range(10)],
        "asks": [[ask + 0.1 * k, 1.0 + k] for k in range(10)],
        "mid_price": (bid + ask) / 2,
    }
    if trade_volume:
        snap["trade_volume"] = trade_volume
        snap["last_trade_price"] = ask if buy else bid
    return snap


def test_no_trades_means_vpin_unavailable():
    engine = AnalyticsEngine(session_id="vpin-none")
    for i in range(50):
        out = engine.process_snapshot(book(i))
    assert out["vpin"] == 0 and out["vpin_available"] is False


def test_vpin_from_trades_is_held_between_buckets():
    engine = AnalyticsEngine(session_id="vpin-trades")
    i = 0
    # 12 buckets of 1000 volume, all buyer-initiated: order imbalance 1 per bucket
    for _ in range(24):
        out = engine.process_snapshot(book(i, trade_volume=500, buy=True))
        i += 1
    assert out["vpin_available"] is True
    assert out["vpin"] == 1.0
    # Snapshots without trades keep the last value (it used to drop back to 0)
    for _ in range(5):
        out = engine.process_snapshot(book(i))
        i += 1
    assert out["vpin_available"] is True and out["vpin"] == 1.0
