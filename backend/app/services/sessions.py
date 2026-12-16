"""Per-user replay sessions (state machine, queues, cursor) and the SessionManager registry."""
import asyncio
import logging
from typing import Dict, List, Optional, Tuple
from datetime import datetime
from collections import deque
import queue

from app.config import MAX_BUFFER_SIZE
from app.services.buffers import SafeDataBuffer

logger = logging.getLogger(__name__)


class UserSession:
    """Individual user's replay session."""
    
    def __init__(self, session_id: str, user_id: Optional[int] = None):
        self.session_id = session_id
        self.user_id = user_id
        self.state = "STOPPED"  # STOPPED, PLAYING, PAUSED
        self.speed = 1
        self.cursor_ts = None
        # Recent processed snapshots: WebSocket history message and the per-session data endpoints (P3-8)
        self.data_buffer = SafeDataBuffer(max_size=MAX_BUFFER_SIZE)
        self.replay_buffer = deque()
        self.created_at = datetime.now()
        self.last_activity = datetime.now()
        
        # Session lifecycle flag for async workers
        self._running = True

        # This session's analytics (SnapshotProcessor wrapping its own AnalyticsEngine).
        # Created lazily by the analytics worker, released when the worker exits (FIX_PLAN P2-3).
        # Reset it with app.services.pipeline.reset_session_analytics(session).
        self.analytics = None
        # Bumped on every analytics reset; the worker drops results computed under an older
        # generation (a snapshot in flight while e.g. the mode switched).
        self.analytics_generation = 0
        
        # Session-specific queues - LIVE MODE: Unlimited
        self.raw_snapshot_queue = queue.Queue(maxsize=0)  # Unlimited for LIVE mode
        self.processed_snapshot_queue = queue.Queue(maxsize=0)  # Unlimited for LIVE mode

        # Data mode is per session (FIX_PLAN P3-3). REPLAY reads from `replay_source`
        # ("DB" = l2_orderbook, "CSV" = REPLAY_CSV_PATH); LIVE receives the ingestor feed through
        # live_data_dispatcher. Change it only through session_lifecycle.set_session_mode, which
        # stops and restarts the feeder task.
        self.mode = "REPLAY"
        self.symbol: Optional[str] = None   # symbol requested for LIVE
        self.replay_source = "DB"
        self.feeder_task: Optional[asyncio.Task] = None
        self.worker_tasks: List[asyncio.Task] = []   # analytics worker + broadcast loop
        self.mode_lock = asyncio.Lock()

        # Open WebSockets on this session, and when the last one closed (for the cap and cleanup).
        self.ws_connections = 0
        self.detached_since: Optional[datetime] = datetime.now()
    
    def start(self):
        """Start replay."""
        self.state = "PLAYING"
        self.last_activity = datetime.now()
        logger.info(f"Session {self.session_id}: Started")
    
    def pause(self):
        """Pause replay."""
        if self.state == "PLAYING":
            self.state = "PAUSED"
            self.last_activity = datetime.now()
            logger.info(f"Session {self.session_id}: Paused")
    
    def resume(self):
        """Resume replay."""
        if self.state == "PAUSED":
            self.state = "PLAYING"
            self.last_activity = datetime.now()
            logger.info(f"Session {self.session_id}: Resumed")
    
    def stop(self):
        """Stop replay."""
        self.state = "STOPPED"
        self.cursor_ts = None
        self.data_buffer.clear()
        self.replay_buffer.clear()
        self.last_activity = datetime.now()
        logger.info(f"Session {self.session_id}: Stopped")
    
    def shutdown(self):
        """Shutdown session and stop all workers."""
        self._running = False
        self.stop()
        logger.info(f"Session {self.session_id}: Shutdown initiated")
    
    def set_speed(self, speed: int):
        """Set replay speed."""
        # Validate input type
        try:
            speed = int(speed)
        except (TypeError, ValueError):
            logger.warning(f"Session {self.session_id}: Invalid speed type {type(speed)}, defaulting to 1")
            speed = 1
        
        self.speed = max(1, min(speed, 10))
        self.last_activity = datetime.now()
        logger.info(f"Session {self.session_id}: Speed set to {self.speed}x")
    
    def go_back(self, seconds: float) -> bool:
        """Rewind replay by specified seconds."""
        if self.cursor_ts:
            from datetime import timedelta
            self.cursor_ts = self.cursor_ts - timedelta(seconds=seconds)
            self.replay_buffer.clear()
            self.data_buffer.clear()
            self.last_activity = datetime.now()
            logger.info(f"Session {self.session_id}: Rewound by {seconds}s")
            return True
        return False
    
    def detach_analytics(self):
        """Detach this session's analytics so the next snapshot starts from fresh state.

        Returns the old processor (or None); the caller must release it
        (``app.services.pipeline.reset_session_analytics`` does both).
        """
        processor, self.analytics = self.analytics, None
        self.analytics_generation += 1
        return processor

    def get_state(self) -> dict:
        """Get session state."""
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "mode": self.mode,
            "symbol": self.symbol,
            "replay_source": self.replay_source,
            "state": self.state,
            "speed": self.speed,
            "cursor_ts": self.cursor_ts.isoformat() if self.cursor_ts else None,
            "buffer_size": len(self.data_buffer),
            "created_at": self.created_at.isoformat(),
            "last_activity": self.last_activity.isoformat()
        }
    
    def is_active(self) -> bool:
        """Check if session is still active (has running flag and recent activity)."""
        if not self._running:
            return False
        from datetime import timedelta
        return (datetime.now() - self.last_activity) < timedelta(minutes=30)


class SessionManager:
    """Manages all user sessions."""
    
    def __init__(self):
        self.sessions: Dict[str, UserSession] = {}
        self._lock = asyncio.Lock()
    
    async def create_session(self, session_id: str, user_id: Optional[int] = None) -> UserSession:
        """Create a new session."""
        async with self._lock:
            if session_id in self.sessions:
                logger.warning(f"Session {session_id} already exists, returning existing")
                return self.sessions[session_id]
            
            session = UserSession(session_id, user_id)
            self.sessions[session_id] = session
            logger.info(f"Created session {session_id} for user {user_id}")
            return session
    
    async def create_session_capped(
        self, session_id: str, user_id: int, max_per_user: int
    ) -> Tuple[Optional[UserSession], List[UserSession], bool]:
        """Create a session for ``user_id`` under a per-user cap, atomically.

        Returns ``(session, evicted, created)``. If the id already exists, returns it with
        ``created=False`` (the caller checks ownership). At the cap, the user's least recently
        active sessions with no open WebSocket are removed and returned in ``evicted`` (the caller
        must release their resources). ``session`` is None when the cap can't be met.
        """
        async with self._lock:
            existing = self.sessions.get(session_id)
            if existing is not None:
                return existing, [], False

            mine = [s for s in self.sessions.values() if s.user_id == user_id]
            evicted: List[UserSession] = []
            excess = len(mine) - max_per_user + 1
            if excess > 0:
                detached = sorted(
                    (s for s in mine if s.ws_connections == 0),
                    key=lambda s: s.last_activity,
                )
                if len(detached) < excess:
                    return None, [], False
                for victim in detached[:excess]:
                    victim.shutdown()
                    del self.sessions[victim.session_id]
                    evicted.append(victim)
                    logger.info(f"Evicted session {victim.session_id} of user {user_id} (session cap {max_per_user})")

            session = UserSession(session_id, user_id)
            self.sessions[session_id] = session
            logger.info(f"Created session {session_id} for user {user_id}")
            return session, evicted, True

    def sessions_for_user(self, user_id: int) -> List[UserSession]:
        """Every session owned by ``user_id``."""
        return [s for s in list(self.sessions.values()) if s.user_id == user_id]

    def mode_counts(self) -> Dict[str, int]:
        """Number of active sessions per data mode, e.g. {"LIVE": 1, "REPLAY": 3}."""
        counts = {"LIVE": 0, "REPLAY": 0}
        for s in list(self.sessions.values()):
            if s.is_active():
                counts[s.mode] = counts.get(s.mode, 0) + 1
        return counts

    def has_live_sessions(self) -> bool:
        """True if any active session is in LIVE mode (the gRPC loop consumes only then)."""
        return any(s.mode == "LIVE" and s.is_active() for s in list(self.sessions.values()))

    async def get_session(self, session_id: str) -> Optional[UserSession]:
        """Get existing session."""
        return self.sessions.get(session_id)
    
    async def delete_session(self, session_id: str):
        """Delete a session."""
        async with self._lock:
            if session_id in self.sessions:
                session = self.sessions[session_id]
                session.shutdown()  # Properly shutdown workers
                del self.sessions[session_id]
                logger.info(f"Deleted session {session_id}")
    
    async def cleanup_inactive_sessions(self):
        """Remove inactive sessions (called periodically)."""
        async with self._lock:
            inactive = [
                sid for sid, session in self.sessions.items()
                if not session.is_active()
            ]
            
            for sid in inactive:
                logger.info(f"Cleaning up inactive session {sid}")
                self.sessions[sid].shutdown()
                del self.sessions[sid]
            
            if inactive:
                logger.info(f"Cleaned up {len(inactive)} inactive sessions")
    
    async def get_stats(self, user_id: Optional[int] = None) -> dict:
        """Get session statistics, for every session or only those owned by ``user_id``."""
        async with self._lock:
            sessions = [
                s for s in self.sessions.values()
                if user_id is None or s.user_id == user_id
            ]
            return {
                "total_sessions": len(sessions),
                "active_sessions": sum(1 for s in sessions if s.state == "PLAYING"),
                "paused_sessions": sum(1 for s in sessions if s.state == "PAUSED"),
                "sessions": [s.get_state() for s in sessions]
            }