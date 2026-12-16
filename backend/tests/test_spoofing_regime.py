"""spoofing_risk scale (FIX_PLAN P2-1) and regime fields (P2-2)."""
import copy
import random

from app.services.analytics.core import AnalyticsEngine
from app.services.strategy import SpoofingCounterStrategy
from tests.synthetic_data import SyntheticDataGenerator

RULE_LABELS = {"Calm", "Stressed", "Trending", "Manipulated"}


def _book(bid_l1_vol=1000, ask_l1_vol=1000, mid=100.0):
    bids = [[round(mid - 0.05 - 0.01 * i, 2), bid_l1_vol if i == 0 else 1000] for i in range(10)]
    asks = [[round(mid + 0.05 + 0.01 * i, 2), ask_l1_vol if i == 0 else 1000] for i in range(10)]
    return {"timestamp": "2026-01-01T00:00:00", "mid_price": mid, "bids": bids, "asks": asks}


def test_spoofing_risk_is_between_zero_and_one():
    random.seed(1)
    engine = AnalyticsEngine()
    snaps = [SyntheticDataGenerator.generate_normal_market() for _ in range(50)]
    snaps += SyntheticDataGenerator.generate_spoofing_scenario() * 5
    for s in snaps:
        risk = engine.process_snapshot(s)["spoofing_risk"]
        assert 0.0 <= risk <= 1.0, risk


def test_spoofing_events_raise_risk_on_unit_scale():
    engine = AnalyticsEngine()
    for _ in range(30):
        engine.process_snapshot(_book())
    baseline = engine.process_snapshot(_book())["spoofing_risk"]
    risks = []
    for _ in range(4):
        # large order appears ... and vanishes at the same price
        risks.append(engine.process_snapshot(_book(bid_l1_vol=20000))["spoofing_risk"])
        risks.append(engine.process_snapshot(_book(bid_l1_vol=10))["spoofing_risk"])
    assert baseline < 0.3
    assert max(risks) > 0.6, risks   # crosses the default strategy threshold
    assert max(risks) <= 1.0


def test_spoofing_strategy_threshold_matches_scale():
    strat = SpoofingCounterStrategy()
    strat.start()
    calm = {**_book(), "spoofing_risk": 0.3}
    hot = {**_book(), "spoofing_risk": 0.7}
    assert strat.process_signal({"up": 0.3, "neutral": 0.4, "down": 0.3}, calm) is None
    trade = strat.process_signal({"up": 0.3, "neutral": 0.4, "down": 0.3}, hot)
    assert trade is not None and strat.position < 0


def test_regime_label_always_matches_regime():
    random.seed(2)
    engine = AnalyticsEngine()
    for _ in range(120):
        out = engine.process_snapshot(SyntheticDataGenerator.generate_normal_market())
        assert out["regime_label"] == engine.regime_labels[out["regime"]]
        assert out["regime_rule"] in RULE_LABELS


def test_rule_label_manipulated_when_spoof_risk_high():
    engine = AnalyticsEngine()
    for _ in range(30):
        engine.process_snapshot(_book())
    out = None
    for _ in range(4):
        engine.process_snapshot(_book(bid_l1_vol=10))
        out = engine.process_snapshot(_book(bid_l1_vol=20000))
        if out["spoofing_risk"] > 0.6:
            break
    assert out["spoofing_risk"] > 0.6
    assert out["regime_rule"] == "Manipulated"
    # The cluster label is not overwritten by the rule
    assert out["regime_label"] == engine.regime_labels[out["regime"]]


def test_engine_does_not_mutate_input_snapshot():
    engine = AnalyticsEngine()
    snap = _book()
    before = copy.deepcopy(snap)
    engine.process_snapshot(snap)
    assert snap == before
