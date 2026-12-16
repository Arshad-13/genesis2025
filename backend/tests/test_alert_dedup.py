"""AlertManager dedup key and severity normalisation (FIX_PLAN P2-7)."""
from datetime import datetime, timedelta

from app.services.analytics.core import (
    SEVERITY_LEVELS,
    AlertManager,
    AnalyticsEngine,
    AnomalyDetectionUtils,
    normalize_severity,
)


def test_dedup_ignores_changing_message_and_numbers():
    m = AlertManager(dedup_window_seconds=5)
    now = datetime.now()
    a1 = {"type": "LIQUIDITY_GAP", "severity": "high", "message": "Gaps at 4 levels", "gap_count": 4}
    a2 = {"type": "LIQUIDITY_GAP", "severity": "high", "message": "Gaps at 5 levels", "gap_count": 5}
    assert m.should_suppress(a1, now) is False
    assert m.should_suppress(a2, now + timedelta(seconds=1)) is True


def test_dedup_distinguishes_severity_and_side():
    m = AlertManager(dedup_window_seconds=5)
    now = datetime.now()
    assert m.should_suppress({"type": "LIQUIDITY_GAP", "severity": "high", "message": "x"}, now) is False
    assert m.should_suppress({"type": "LIQUIDITY_GAP", "severity": "critical", "message": "x"}, now) is False
    assert m.should_suppress({"type": "SPOOFING", "severity": "critical", "message": "a", "side": "BID"}, now) is False
    assert m.should_suppress({"type": "SPOOFING", "severity": "critical", "message": "b", "side": "ASK"}, now) is False
    assert m.should_suppress({"type": "SPOOFING", "severity": "critical", "message": "c", "side": "BID"}, now) is True


def test_dedup_window_expires():
    m = AlertManager(dedup_window_seconds=5)
    now = datetime.now()
    alert = {"type": "DEPTH_SHOCK", "severity": "high", "message": "x"}
    assert m.should_suppress(dict(alert), now) is False
    assert m.should_suppress(dict(alert), now + timedelta(seconds=6)) is False


def test_severity_casing_is_normalised():
    m = AlertManager(dedup_window_seconds=5)
    now = datetime.now()
    upper = {"type": "RAPID_TRADING", "severity": "MEDIUM", "message": "x"}
    lower = {"type": "RAPID_TRADING", "severity": "medium", "message": "y"}
    assert m.should_suppress(upper, now) is False
    assert upper["severity"] == "medium"
    # Same key once casing is normalised
    assert m.should_suppress(lower, now) is True


def test_escalation_works_with_uppercase_input():
    m = AlertManager()
    now = datetime(2026, 1, 1, 12, 0, 0)
    for i in range(2):
        m.escalate_severity({"type": "SPOOFING", "severity": "HIGH", "message": "s"}, now + timedelta(seconds=i))
    escalated = m.escalate_severity({"type": "SPOOFING", "severity": "HIGH", "message": "s"}, now + timedelta(seconds=2))
    assert escalated["severity"] == "critical"


def test_escalation_resets_after_quiet_window():
    """Escalation counts recent occurrences, not the session lifetime (FIX_PLAN P2-9)."""
    m = AlertManager(escalation_window_seconds=60)
    now = datetime(2026, 1, 1, 12, 0, 0)

    def spoof(seconds):
        return m.escalate_severity({"type": "SPOOFING", "severity": "high", "message": "s"},
                                   now + timedelta(seconds=seconds))

    assert [spoof(0)["severity"], spoof(10)["severity"], spoof(20)["severity"]] == ["high", "high", "critical"]
    # 10 minutes later: the earlier burst has aged out, so a new spoofing alert starts at its own severity
    assert spoof(620)["severity"] == "high"
    assert spoof(630)["severity"] == "high"
    assert spoof(640)["severity"] == "critical"
    assert m.get_alert_stats()["alert_counts_by_type"]["SPOOFING"] == 6  # lifetime count still kept


def test_normalize_severity():
    assert normalize_severity("CRITICAL") == "critical"
    assert normalize_severity(" High ") == "high"
    assert normalize_severity(None) == "medium"
    assert normalize_severity("bogus") == "medium"


def test_producers_emit_lowercase_severity():
    vols = [100.0] * 19 + [101.0]
    res = AnomalyDetectionUtils.detect_volume_anomaly(vols, 10_000.0)
    assert res is not None and res["severity"] in ("medium", "high")


def test_history_limit_zero_returns_empty():
    m = AlertManager()
    m.log_alert({"type": "T", "severity": "low", "message": "m"}, "t")
    assert m.get_alert_history(0) == []
    assert len(m.get_alert_history(1)) == 1


def test_engine_suppresses_repeated_gap_alerts():
    """A persistent thin book used to re-alert every tick because the message changed."""
    engine = AnalyticsEngine()
    def snap(thin_levels):
        bids = [[100.0 - 0.01 * (i + 1), 10 if i < thin_levels else 1000] for i in range(10)]
        asks = [[100.0 + 0.01 * (i + 1), 1000] for i in range(10)]
        return {"timestamp": "t", "mid_price": 100.0, "bids": bids, "asks": asks}
    first = engine.process_snapshot(snap(4))
    second = engine.process_snapshot(snap(5))  # message changes, severity stays 'critical'
    assert any(a["type"] == "LIQUIDITY_GAP" for a in first["anomalies"])
    assert not any(a["type"] == "LIQUIDITY_GAP" for a in second["anomalies"])
    for result in (first, second):
        for a in result["anomalies"]:
            assert a["severity"] in SEVERITY_LEVELS
