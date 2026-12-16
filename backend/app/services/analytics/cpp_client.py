"""gRPC client for the C++ analytics engine (proto/analytics.proto)."""
import grpc
import time
from app.grpc_stubs import analytics_pb2, analytics_pb2_grpc


class CppAnalyticsClient:
    def __init__(self, host="localhost", port=50051, timeout_ms=500):
        self.channel = grpc.insecure_channel(f"{host}:{port}")
        self.stub = analytics_pb2_grpc.AnalyticsServiceStub(self.channel)
        self.timeout = timeout_ms / 1000.0

    def close(self):
        """Close the gRPC channel to prevent resource leaks."""
        if self.channel:
            self.channel.close()

    def process_snapshot(self, snapshot: dict, session_id: str = ""):
        """Run the C++ core for one snapshot, using the engine state kept for ``session_id``.

        Returns the core fields (the keys of ``analytics.core.CORE_FIELDS``) plus the C++
        heuristic ``regime``/``regime_label``, its own ``anomalies`` and ``latency_ms``.
        The backend feeds this to ``AnalyticsEngine.enrich`` (see SnapshotProcessor).
        """
        def _to_price_levels(levels):
            return [
                analytics_pb2.PriceLevel(price=float(p), volume=float(v))
                for p, v in levels
            ]

        req = analytics_pb2.Snapshot(
            timestamp=str(snapshot["timestamp"]),
            bids=_to_price_levels(snapshot["bids"]),
            asks=_to_price_levels(snapshot["asks"]),
            mid_price=float(snapshot["mid_price"]),
            session_id=session_id or "",
        )

        start = time.time()
        resp = self.stub.ProcessSnapshot(req, timeout=self.timeout)
        latency_ms = (time.time() - start) * 1000

        spoofing = None
        if resp.spoofing_detected:
            spoofing = {
                "side": resp.spoofing_side,
                "volume_ratio": resp.spoofing_volume_ratio,
                "price_level": resp.spoofing_price_level,
            }

        return {
            "timestamp": resp.timestamp or snapshot.get("timestamp"),
            "exchange_ts": snapshot.get("exchange_ts"),
            "ingest_ts": snapshot.get("ingest_ts"),
            "mid_price": resp.mid_price,
            "spread": resp.spread,
            "ofi": resp.ofi,
            "obi": resp.obi,
            "microprice": resp.microprice,
            "divergence": resp.divergence,
            "directional_prob": resp.directional_prob,
            "regime": resp.regime,
            "regime_label": resp.regime_label,
            "vpin": resp.vpin,
            "best_bid": resp.best_bid,
            "best_ask": resp.best_ask,
            "q_bid": resp.q_bid,
            "q_ask": resp.q_ask,
            "gap_count": resp.gap_count,
            "gap_severity_score": resp.gap_severity_score,
            "spoofing_risk": resp.spoofing_risk,
            "volume_volatility": resp.volume_volatility,
            "volatility": resp.volatility,
            "spread_z": resp.spread_z,
            "spread_std": resp.spread_std,
            "prev_avg_spread": resp.prev_avg_spread,
            "avg_l1_vol": resp.avg_l1_vol,
            "spoofing": spoofing,
            "bids": snapshot.get("bids", []),  # Pass through original L2 data
            "asks": snapshot.get("asks", []),  # Pass through original L2 data
            "anomalies": [
                {
                    "type": a.type,
                    "severity": a.severity,
                    "message": a.message
                }
                for a in resp.anomalies
            ],
            "latency_ms": latency_ms
        }

    def release_session(self, session_id: str) -> bool:
        """Drop the C++ engine state kept for ``session_id``. Returns True if it existed."""
        resp = self.stub.ReleaseSession(
            analytics_pb2.SessionRef(session_id=session_id), timeout=self.timeout
        )
        return resp.released
