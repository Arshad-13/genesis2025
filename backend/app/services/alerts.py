"""User-defined threshold alert rules: cached in memory, persisted via SQLAlchemy, evaluated on every processed snapshot.

- Rules are loaded from the database lazily, the first time a session's rules are looked up or
  evaluated, so saved rules survive a backend restart (FIX_PLAN P4-4). ``get_rules`` and
  ``add_rule`` (HTTP routes, run in a worker thread) load synchronously; ``evaluate`` (runs on the
  event loop) only schedules the load on the background writer and sees the rules a moment later.
- A matching rule fires at most once per ``cooldown_seconds`` per session (P4-5).
- History rows are written by one background thread fed by a bounded queue, instead of a new
  thread per triggered alert (P4-5). The thread starts on first use; ``stop()`` drains and joins it.
"""
import logging
import queue
import threading
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Set, Tuple

from app.config import ALERT_COOLDOWN_SECONDS
from app.models.alert import CustomAlertRule, CustomAlertHistory
from app.core.database import SessionLocal

logger = logging.getLogger(__name__)

WRITE_QUEUE_SIZE = 10_000       # pending background DB jobs; further jobs are dropped (and counted)
LOAD_RETRY_SECONDS = 30.0       # after a failed rule load, wait this long before trying again
_STOP = object()                # sentinel that tells the writer thread to exit


class AlertSystem:
    def __init__(self, cooldown_seconds: Optional[float] = None):
        # Memory cache of active rules: session_id -> list of rule dicts
        self.rules_cache: Dict[str, List[dict]] = {}
        self._lock = threading.Lock()
        self.cooldown_seconds = ALERT_COOLDOWN_SECONDS if cooldown_seconds is None else float(cooldown_seconds)

        # Lazy loading state (all guarded by self._lock)
        self._loaded: Set[str] = set()              # sessions whose DB rules are in the cache
        self._load_pending: Set[str] = set()        # sessions with a load queued on the writer
        self._load_failed_at: Dict[str, float] = {}  # session -> monotonic time of last failed load

        # Cooldown: (session_id, rule key) -> monotonic time the rule last fired
        self._last_fired: Dict[Tuple, float] = {}

        # Background writer
        self._jobs: "queue.Queue" = queue.Queue(maxsize=WRITE_QUEUE_SIZE)
        self._worker: Optional[threading.Thread] = None
        self._worker_lock = threading.Lock()
        self.stats = {"suppressed_by_cooldown": 0, "jobs_dropped": 0, "jobs_failed": 0}

    # ------------------------------------------------------------------
    # Background writer
    # ------------------------------------------------------------------
    def start(self):
        """Start the background writer thread if it isn't running."""
        with self._worker_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run_worker, name="alert-writer", daemon=True)
                self._worker.start()

    def stop(self, timeout: float = 5.0):
        """Write what is queued, then stop the writer thread. It restarts on the next job."""
        with self._worker_lock:
            worker = self._worker
            self._worker = None
        if worker is None or not worker.is_alive():
            return
        try:
            self._jobs.put(_STOP, timeout=timeout)
        except queue.Full:
            logger.warning("Alert writer queue full at shutdown; pending alert history is lost")
            return
        worker.join(timeout)
        if worker.is_alive():
            logger.warning("Alert writer did not finish within %.1fs", timeout)

    def _submit(self, fn: Callable, *args) -> bool:
        self.start()
        try:
            self._jobs.put_nowait((fn, args))
            return True
        except queue.Full:
            self.stats["jobs_dropped"] += 1
            logger.warning("Alert writer queue full; dropping %s", getattr(fn, "__name__", fn))
            return False

    def _run_worker(self):
        while True:
            job = self._jobs.get()
            try:
                if job is _STOP:
                    return
                fn, args = job
                fn(*args)
            except Exception as e:  # never let one bad job kill the writer
                self.stats["jobs_failed"] += 1
                logger.error(f"Alert writer job failed: {e}")
            finally:
                self._jobs.task_done()

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until every queued job has run (tests and shutdown). Returns False on timeout."""
        deadline = time.monotonic() + timeout
        while self._jobs.unfinished_tasks:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    # ------------------------------------------------------------------
    # Loading rules
    # ------------------------------------------------------------------
    def _needs_load(self, session_id: str) -> bool:
        """Caller holds self._lock."""
        if session_id in self._loaded:
            return False
        failed_at = self._load_failed_at.get(session_id)
        return failed_at is None or time.monotonic() - failed_at >= LOAD_RETRY_SECONDS

    def _ensure_loaded(self, session_id: str):
        """Load the session's saved rules now, if that hasn't happened yet (blocking)."""
        with self._lock:
            needed = self._needs_load(session_id)
        if needed:
            self.load_rules_for_session(session_id)

    def _schedule_load(self, session_id: str):
        """Queue a load on the background writer, if needed (non-blocking)."""
        with self._lock:
            if session_id in self._load_pending or not self._needs_load(session_id):
                return
            self._load_pending.add(session_id)
        if not self._submit(self._background_load, session_id):
            with self._lock:
                self._load_pending.discard(session_id)

    def _background_load(self, session_id: str):
        try:
            self.load_rules_for_session(session_id)
        finally:
            with self._lock:
                self._load_pending.discard(session_id)

    def load_rules_for_session(self, session_id: str):
        """Load the session's active rules from the database into the cache.

        A load that finishes after the session's rules were already loaded or changed
        (``add_rule``/``clear_rules``) is discarded, so it can't overwrite newer state.
        """
        if SessionLocal is None:
            with self._lock:
                self._loaded.add(session_id)  # nothing to load; the cache is all there is
            return

        db = SessionLocal()
        try:
            rules = db.query(CustomAlertRule).filter(
                CustomAlertRule.session_id == session_id,
                CustomAlertRule.is_active == True  # noqa: E712 (SQLAlchemy expression)
            ).all()
            loaded = [
                {
                    "id": r.id,
                    "metric_name": r.metric_name,
                    "operator": r.operator,
                    "threshold_value": r.threshold_value
                }
                for r in rules
            ]
        except Exception as e:
            with self._lock:
                self._load_failed_at[session_id] = time.monotonic()
            logger.error(f"Error loading rules for session {session_id}: {e}")
            return
        finally:
            db.close()

        with self._lock:
            if session_id in self._loaded:
                return
            # Keep rules added while the DB load was failing or in flight (absent from the result).
            loaded_ids = {r["id"] for r in loaded}
            extra = [r for r in self.rules_cache.get(session_id, []) if r["id"] not in loaded_ids]
            self.rules_cache[session_id] = loaded + extra
            self._loaded.add(session_id)
            self._load_failed_at.pop(session_id, None)
        logger.info(f"Loaded {len(loaded)} alert rules for session {session_id}")

    # ------------------------------------------------------------------
    # Rule management
    # ------------------------------------------------------------------
    def add_rule(self, session_id: str, metric_name: str, operator: str, threshold_value: float) -> dict:
        """Add a new alert rule."""
        # Load saved rules first, so a later load can't drop them or this rule from the cache.
        self._ensure_loaded(session_id)

        rule_data = {
            "session_id": session_id,
            "metric_name": metric_name,
            "operator": operator,
            "threshold_value": threshold_value,
            "is_active": True
        }

        if SessionLocal is not None:
            db = SessionLocal()
            try:
                rule = CustomAlertRule(**rule_data)
                db.add(rule)
                db.commit()
                db.refresh(rule)
                rule_data["id"] = rule.id
            except Exception as e:
                logger.error(f"Failed to persist alert rule: {e}")
                rule_data["id"] = 999  # Fallback ID
            finally:
                db.close()
        else:
            rule_data["id"] = 999

        # Update cache
        with self._lock:
            if session_id not in self.rules_cache:
                self.rules_cache[session_id] = []
            self.rules_cache[session_id].append({
                "id": rule_data["id"],
                "metric_name": metric_name,
                "operator": operator,
                "threshold_value": threshold_value
            })

        return rule_data

    def get_rules(self, session_id: str) -> List[dict]:
        self._ensure_loaded(session_id)
        with self._lock:
            return list(self.rules_cache.get(session_id, []))

    def clear_rules(self, session_id: str):
        with self._lock:
            self.rules_cache[session_id] = []
            self._loaded.add(session_id)
            for key in [k for k in self._last_fired if k[0] == session_id]:
                del self._last_fired[key]

        if SessionLocal is not None:
            db = SessionLocal()
            try:
                db.query(CustomAlertRule).filter(CustomAlertRule.session_id == session_id).delete()
                db.commit()
            except Exception as e:
                logger.error(f"Failed to clear database alert rules: {e}")
            finally:
                db.close()

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------
    def evaluate(self, session_id: str, snapshot: dict) -> List[dict]:
        """Evaluate snapshot features against active rules. Returns triggered alerts.

        Never blocks on the database: the rule load and the history writes go to the background writer.
        """
        triggered = []

        with self._lock:
            loaded = session_id in self._loaded
            rules = list(self.rules_cache.get(session_id, []))
        if not loaded:
            self._schedule_load(session_id)

        if not rules:
            return triggered

        now = time.monotonic()
        for rule in rules:
            metric = rule["metric_name"]
            if metric not in snapshot:
                continue

            try:
                val = float(snapshot[metric])
                threshold = float(rule["threshold_value"])
            except (TypeError, ValueError):
                continue
            op = rule["operator"]

            is_triggered = False
            if op == ">":
                is_triggered = val > threshold
            elif op == "<":
                is_triggered = val < threshold
            elif op == "==":
                is_triggered = abs(val - threshold) < 1e-6

            if not is_triggered:
                continue

            # Per-rule cooldown. The key includes the rule definition because rules that failed
            # to persist all share the fallback id 999.
            key = (session_id, rule["id"], metric, op, threshold)
            with self._lock:
                last = self._last_fired.get(key)
                if last is not None and now - last < self.cooldown_seconds:
                    self.stats["suppressed_by_cooldown"] += 1
                    continue
                self._last_fired[key] = now

            msg = f"Alert: {metric} {op} {threshold} (Actual: {val:.4f})"
            alert_event = {
                "rule_id": rule["id"],
                "metric_name": metric,
                "actual_value": val,
                "threshold_value": threshold,
                "message": msg,
                "timestamp": datetime.utcnow().isoformat()
            }
            triggered.append(alert_event)

            # Persist on the background writer so the event loop never waits for the database
            if SessionLocal is not None:
                self._submit(self._persist_history, session_id, rule["id"], metric, val, threshold, msg)

        return triggered

    def _persist_history(self, session_id: str, rule_id: int, metric_name: str,
                         actual_val: float, threshold_val: float, message: str):
        db = SessionLocal()
        try:
            hist = CustomAlertHistory(
                session_id=session_id,
                rule_id=rule_id,
                metric_name=metric_name,
                actual_value=actual_val,
                threshold_value=threshold_val,
                message=message,
                timestamp=datetime.utcnow()
            )
            db.add(hist)
            db.commit()
        except Exception as e:
            logger.error(f"Error saving alert history to database: {e}")
        finally:
            db.close()

    def get_history(self, session_id: str, limit: int = 50) -> List[dict]:
        if SessionLocal is None:
            return []

        db = SessionLocal()
        try:
            hists = db.query(CustomAlertHistory).filter(
                CustomAlertHistory.session_id == session_id
            ).order_by(CustomAlertHistory.timestamp.desc()).limit(limit).all()

            return [
                {
                    "id": h.id,
                    "metric_name": h.metric_name,
                    "actual_value": h.actual_value,
                    "threshold_value": h.threshold_value,
                    "message": h.message,
                    "timestamp": h.timestamp.isoformat()
                }
                for h in hists
            ]
        except Exception as e:
            logger.error(f"Error getting alert history: {e}")
            return []
        finally:
            db.close()
