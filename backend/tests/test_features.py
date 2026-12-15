"""Tests for liquidity gaps, spoofing detection, and risk progression metrics."""
import pytest
from datetime import datetime
from app.services.analytics.core import AnalyticsEngine


class TestLiquidityGaps:
    def test_liquidity_gaps_with_metrics(self):
        engine = AnalyticsEngine()
        test_snapshot = {
            "timestamp": datetime.now().isoformat(),
            "mid_price": 100.0,
            "bids": [
                [99.95, 1000],
                [99.94, 20],
                [99.93, 15],
                [99.92, 800],
                [99.91, 5],
            ],
            "asks": [
                [100.05, 1200],
                [100.06, 30],
                [100.07, 900],
                [100.08, 10],
                [100.09, 600],
            ]
        }
        result = engine.process_snapshot(test_snapshot)
        gap_anomalies = [a for a in result.get('anomalies', []) if a['type'] == 'LIQUIDITY_GAP']
        assert len(gap_anomalies) > 0, f"Expected at least one liquidity gap anomaly, got: {result.get('anomalies', [])}"
        assert result.get('gap_count', 0) > 0, "Expected gap_count to be positive"


class TestSpoofingDetection:
    def test_spoofing_with_risk_metrics(self):
        engine = AnalyticsEngine()
        snapshot1 = {
            "timestamp": datetime.now().isoformat(),
            "mid_price": 100.0,
            "bids": [[99.95, 5000]],
            "asks": [[100.05, 1000]]
        }
        engine.process_snapshot(snapshot1)
        snapshot2 = {
            "timestamp": datetime.now().isoformat(),
            "mid_price": 100.0,
            "bids": [[99.95, 50]],
            "asks": [[100.05, 1000]]
        }
        result2 = engine.process_snapshot(snapshot2)
        spoof_anomalies = [a for a in result2.get('anomalies', []) if a['type'] == 'SPOOFING']
        assert len(spoof_anomalies) > 0, f"Expected spoofing anomaly, got: {result2.get('anomalies', [])}"


class TestRiskProgression:
    def test_risk_progression_over_snapshots(self):
        engine = AnalyticsEngine()
        snapshots = [
            {"timestamp": "2024-12-24T10:00:00", "mid_price": 100.0,
             "bids": [[99.95, 1000], [99.94, 500], [99.93, 400], [99.92, 300], [99.91, 200]],
             "asks": [[100.05, 1000], [100.06, 500], [100.07, 400], [100.08, 300], [100.09, 200]]},
            {"timestamp": "2024-12-24T10:00:01", "mid_price": 100.0,
             "bids": [[99.95, 1000], [99.94, 500], [99.93, 400], [99.92, 300], [99.91, 200]],
             "asks": [[100.05, 1000], [100.06, 500], [100.07, 400], [100.08, 300], [100.09, 200]]},
            {"timestamp": "2024-12-24T10:00:02", "mid_price": 100.0,
             "bids": [[99.95, 8000], [99.94, 500], [99.93, 400], [99.92, 300], [99.91, 200]],
             "asks": [[100.05, 1000], [100.06, 500], [100.07, 400], [100.08, 300], [100.09, 200]]},
            {"timestamp": "2024-12-24T10:00:03", "mid_price": 100.0,
             "bids": [[99.95, 10], [99.94, 5], [99.93, 15], [99.92, 8], [99.91, 20]],
             "asks": [[100.05, 15], [100.06, 8], [100.07, 20], [100.08, 10], [100.09, 5]]},
        ]

        risks = []
        gaps = []
        for snapshot in snapshots:
            result = engine.process_snapshot(snapshot)
            risks.append(result.get('spoofing_risk', 0))
            gaps.append(result.get('gap_count', 0))

        assert len(risks) == 4, "Should track risk for all 4 snapshots"
        assert len(set(risks)) >= 2, f"Risk values should vary across snapshots, got: {risks}"
        assert gaps[-1] > gaps[0], f"Expected gap count to increase, got: {gaps}"
