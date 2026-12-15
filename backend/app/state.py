"""Process-wide singletons shared by the API routes and the background pipeline.

Everything that used to be a module-level global in the old monolithic main.py lives here.
Mutable scalar state (mode, active symbol, selected engine) is kept on ``runtime`` so every
module reads the current value instead of a stale copy bound at import time.

Note: these objects are shared by *all* sessions/users (one analytics engine). That is current
behaviour, tracked as a known issue in docs/FIX_PLAN.md. The data mode is per session
(UserSession.mode); ``runtime.mode`` is only a summary of it.
"""
import queue
import threading

from app import config
from app.services.alerts import AlertSystem
from app.services.analytics.core import AnalyticsEngine
from app.services.analytics.processor import SnapshotProcessor
from app.services.buffers import SafeDataBuffer
from app.services.connections import ConnectionManager
from app.services.inference import ModelInference
from app.services.metrics import AdaptiveProcessor, MetricsCollector
from app.services.sessions import SessionManager
from app.services.strategy_manager import SessionStrategyManager


class RuntimeState:
    """Mutable runtime flags (previously ``global`` variables in main.py)."""

    def __init__(self):
        self.active_source = None     # e.g. "BINANCE"; set by the latest LIVE request
        self.active_symbol = None     # symbol the ingestor streams (process-wide, last LIVE request wins)
        self.engine_mode = "unknown"  # "cpp" | "python" | "unknown"
        self.cpp_client = None        # CppAnalyticsClient once connected

    # The data mode is per session since FIX_PLAN P3-3 (UserSession.mode). These summarise it for
    # /health and /metrics, which used to report a single global mode.
    def mode_counts(self) -> dict:
        """Active sessions per mode, e.g. {"LIVE": 1, "REPLAY": 2}."""
        return session_manager.mode_counts()

    @property
    def mode(self) -> str:
        """REPLAY, LIVE or MIXED, summarising the active sessions (REPLAY when there are none)."""
        counts = self.mode_counts()
        if counts.get("LIVE") and counts.get("REPLAY"):
            return "MIXED"
        return "LIVE" if counts.get("LIVE") else "REPLAY"


runtime = RuntimeState()

# Custom (user-defined) alert rules
alert_system = AlertSystem()

# Analytics: Python engine (always available) + C++/Python failover processor
engine = AnalyticsEngine()
engine_state_lock = threading.Lock()  # guards engine switching
snapshot_processor = SnapshotProcessor(cpp_client=None, analytics_engine=engine, max_failures=5)

# Sessions, model inference and paper trading
session_manager = SessionManager()
inference_engine = ModelInference()
strategy_manager = SessionStrategyManager()

# Process-wide data path
data_buffer = SafeDataBuffer(max_size=config.MAX_BUFFER_SIZE)            # latest snapshots (all sessions)
raw_snapshot_queue = queue.Queue(maxsize=config.RAW_QUEUE_SIZE)           # LIVE ingest -> dispatcher

# Monitoring and WebSocket fan-out
adaptive_processor = AdaptiveProcessor()
metrics = MetricsCollector(runtime, adaptive_processor)
manager = ConnectionManager(metrics, inference_engine)
