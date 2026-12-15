"""
Snapshot Processing Service: one SnapshotProcessor per session.

Engine selection is read from ``runtime`` at call time:

* ``runtime.engine_mode == "cpp"`` and a connected ``runtime.cpp_client``: the C++ engine
  computes the core features with this session's C++ state (``Snapshot.session_id``), then the
  session's Python ``AnalyticsEngine.enrich`` adds the Python-only features, so the snapshot
  schema is the same as on the Python path (FIX_PLAN P2-5).
* otherwise, or when the C++ call fails: the session's Python engine computes everything.

After ``max_failures`` consecutive C++ errors the processor switches the process to the Python
engine (``runtime.engine_mode = "python"``); ``POST /engine/switch/cpp`` re-enables C++.
"""
import logging
import time
import uuid
from typing import Any, Dict, Tuple

from app.core.serialization import sanitize

logger = logging.getLogger(__name__)


class SnapshotProcessor:
    """Per-session analytics with C++ → Python fallback."""

    def __init__(self, analytics_engine, runtime=None, cpp_client=None, session_id: str = "",
                 max_failures: int = 5):
        if analytics_engine is None:
            raise RuntimeError("Analytics engine not initialized")
        self.analytics_engine = analytics_engine
        self.runtime = runtime          # app.state.runtime (read at call time)
        self._cpp_client = cpp_client   # explicit client, used when no runtime is given (tests)
        self.max_failures = max_failures
        self.consecutive_failures = 0
        # Unique per processor, so a restarted backend or a reused session id never picks up
        # C++ state left behind by an earlier engine.
        self.session_key = f"{session_id or 'anon'}:{uuid.uuid4().hex[:8]}"
        self._cpp_state_used = False

    # ------------------------------------------------------------------
    def _active_cpp_client(self):
        if self.runtime is not None:
            if self.runtime.engine_mode == "cpp":
                return self.runtime.cpp_client
            return None
        return self._cpp_client

    @property
    def engine_mode(self) -> str:
        return "cpp" if self._active_cpp_client() is not None else "python"

    def process(self, snapshot: Dict[str, Any]) -> Tuple[Dict[str, Any], float, str]:
        """Process one snapshot. Returns ``(processed, processing_time_ms, engine_used)``.

        ``engine_used`` is ``cpp``, ``python`` or ``python_fallback``. Blocking (gRPC, numpy,
        sklearn): call it from a worker thread, not the event loop (FIX_PLAN P4-2).
        """
        start = time.time()
        engine = self.analytics_engine
        ok, prepared = engine.prepare_snapshot(snapshot)
        if not ok:
            return sanitize(prepared), (time.time() - start) * 1000, "python"

        client = self._active_cpp_client()
        if client is not None:
            try:
                core = client.process_snapshot(prepared, session_id=self.session_key)
            except Exception as e:
                self.consecutive_failures += 1
                logger.warning(
                    f"C++ engine failed ({self.consecutive_failures}/{self.max_failures}) "
                    f"for {self.session_key}: {e}"
                )
                if self.consecutive_failures >= self.max_failures:
                    logger.error("C++ engine exceeded max failures. Switching to the Python engine.")
                    if self.runtime is not None:
                        self.runtime.engine_mode = "python"  # process-wide; /engine/switch/cpp undoes it
                    else:
                        self._cpp_client = None
                    self.consecutive_failures = 0
                processed = engine.process_prepared(prepared)
                return sanitize(processed), (time.time() - start) * 1000, "python_fallback"

            self.consecutive_failures = 0
            self._cpp_state_used = True
            processed = engine.enrich(prepared, core)
            return sanitize(processed), (time.time() - start) * 1000, "cpp"

        processed = engine.process_prepared(prepared)
        return sanitize(processed), (time.time() - start) * 1000, "python"

    def release(self) -> None:
        """Free this session's C++ state (the Python engine is freed with the processor)."""
        if not self._cpp_state_used:
            return
        client = self.runtime.cpp_client if self.runtime is not None else self._cpp_client
        if client is None:
            return
        try:
            client.release_session(self.session_key)
        except Exception as e:  # the C++ side also evicts idle sessions after 15 minutes
            logger.debug(f"C++ release_session({self.session_key}) failed: {e}")
        self._cpp_state_used = False

    def get_stats(self) -> Dict[str, Any]:
        """Get processor statistics"""
        return {
            "engine_mode": self.engine_mode,
            "cpp_available": self._active_cpp_client() is not None,
            "consecutive_failures": self.consecutive_failures,
            "max_failures": self.max_failures,
        }
