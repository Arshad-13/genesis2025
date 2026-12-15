"""C++ analytics engine lifecycle: connect, smoke-test and publish the client on ``runtime``.

Each session's SnapshotProcessor reads ``runtime.cpp_client``/``runtime.engine_mode`` at call time.
"""
import logging

import grpc

from app.config import CPP_ENGINE_HOST, CPP_ENGINE_PORT, USE_CPP_ENGINE
from app.services.analytics.cpp_client import CppAnalyticsClient
from app.state import engine_state_lock, runtime

logger = logging.getLogger(__name__)


def initialize_cpp_engine():
    """Initialize C++ engine with connection test and fallback."""
    
    with engine_state_lock:
        if not USE_CPP_ENGINE:
            logger.info("C++ engine disabled via config, using Python engine")
            runtime.engine_mode = "python"
            return False
        
        try:
            temp_client = CppAnalyticsClient(host=CPP_ENGINE_HOST, port=CPP_ENGINE_PORT, timeout_ms=100)
            
            # Test connection with dummy snapshot
            test_snapshot = {
                "timestamp": "2024-01-01T00:00:00",
                "bids": [[100.0, 10.0], [99.9, 20.0]],
                "asks": [[100.1, 15.0], [100.2, 25.0]],
                "mid_price": 100.05
            }
            result = temp_client.process_snapshot(test_snapshot, session_id="__healthcheck__")
            temp_client.release_session("__healthcheck__")
            
            logger.info(f"✅ C++ engine connected at {CPP_ENGINE_HOST}:{CPP_ENGINE_PORT} (latency: {result.get('latency_ms', 0):.2f}ms)")
            # Only assign to global after successful test; close the client it replaces
            old_client = runtime.cpp_client
            runtime.cpp_client = temp_client
            runtime.engine_mode = "cpp"
            if old_client is not None and old_client is not temp_client:
                old_client.close()
            return True
            
        except grpc.RpcError as e:
            logger.warning(f"⚠️  C++ engine unavailable ({e.code()}), falling back to Python engine")
            runtime.engine_mode = "python"
            runtime.cpp_client = None
            return False
        except Exception as e:
            logger.warning(f"⚠️  C++ engine initialization failed: {e}, falling back to Python engine")
            runtime.engine_mode = "python"
            runtime.cpp_client = None
            return False
