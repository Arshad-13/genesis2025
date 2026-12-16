"""Session lifecycle: ownership, the per-user cap, per-session data mode and teardown.

FIX_PLAN P3-1 / P3-2 / P3-3 / P4-3.

- A session is created by the first WebSocket connect for its id and belongs to the user who
  opened it (``UserSession.user_id``). HTTP routes look sessions up with ``get_owned_session``,
  which raises ``SessionNotFound`` (rendered as 404 by app.main) for a missing *or* foreign id.
- Each user may hold ``MAX_SESSIONS_PER_USER`` sessions. Opening one more ends the user's least
  recently active sessions that have no open WebSocket; if all of them are connected, the new
  WebSocket is refused.
- The data mode (REPLAY | LIVE) is per session. ``set_session_mode`` cancels the session's feeder
  task (DB or CSV replay), drains its queues and starts the feeder for the new mode. LIVE sessions
  have no feeder task: ``live_data_dispatcher`` pushes ingestor snapshots to every session whose
  mode is LIVE.
- Each LIVE session has its own symbol (FIX_PLAN P3-7). The ingestor streams the union of the LIVE
  sessions' symbols (``runtime.active_symbols``, sent with SetSymbols whenever it changes), and
  ``live_data_dispatcher`` gives each session only the snapshots for its symbol.
"""
import asyncio
import logging
import queue
import re
from datetime import datetime, timedelta
from typing import Optional

import grpc

from app.config import (
    MARKET_INGESTOR_HOST,
    MARKET_INGESTOR_PORT,
    MAX_SESSIONS_PER_USER,
    REPLAY_CSV_PATH,
    SESSION_DETACHED_TTL_SECONDS,
)
from app.grpc_stubs import live_pb2, live_pb2_grpc
from app.services.pipeline import (
    reset_session_analytics,
    session_analytics_worker_async,
    session_broadcast_loop,
    session_csv_replay_loop,
    session_replay_loop,
)
from app.services.sessions import UserSession
from app.state import inference_engine, runtime, session_manager, strategy_manager

logger = logging.getLogger(__name__)

MODES = ("REPLAY", "LIVE")
DEFAULT_LIVE_SYMBOL = "BTCUSDT"

# Session ids end up in report file names and log lines, so keep them to a safe alphabet.
# Covers the frontend's `session_<ms>_<rand>`, `model-test-<rand>` and UUIDs.
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")


class SessionNotFound(Exception):
    """The session doesn't exist or belongs to another user (both are reported as 404)."""

    def __init__(self, message: str = "Session not found"):
        super().__init__(message)
        self.message = message


class SessionAccessError(Exception):
    """A WebSocket may not open or attach to a session. ``reason`` is sent with close code 1008."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def is_valid_session_id(session_id: str) -> bool:
    return bool(SESSION_ID_RE.match(session_id or ""))


def get_owned_session(session_id: str, user_id: int) -> UserSession:
    """Return the caller's session or raise SessionNotFound (missing and foreign look the same)."""
    session = session_manager.sessions.get(session_id)
    if session is None or session.user_id is None or session.user_id != user_id:
        raise SessionNotFound()
    return session


# --------------------------------------------------
# Feeder task (the one task that fills session.raw_snapshot_queue)
# --------------------------------------------------
def start_feeder(session: UserSession) -> None:
    """Start the feeder for the session's current mode. LIVE needs none (the dispatcher feeds it)."""
    if session.feeder_task is not None and not session.feeder_task.done():
        return
    if session.mode == "LIVE":
        session.feeder_task = None
        return
    if session.replay_source == "CSV":
        coro = session_csv_replay_loop(session, str(REPLAY_CSV_PATH))
    else:
        coro = session_replay_loop(session)
    session.feeder_task = asyncio.create_task(coro, name=f"feeder:{session.session_id}")


async def stop_feeder(session: UserSession) -> None:
    """Cancel the session's feeder task and wait for it to finish (its DB connection is released)."""
    task, session.feeder_task = session.feeder_task, None
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception as e:  # the feeder failed on its own before the cancel landed
        logger.warning(f"Session {session.session_id}: feeder ended with error: {e}")


def _drain(q: "queue.Queue") -> int:
    n = 0
    while True:
        try:
            q.get_nowait()
            n += 1
        except queue.Empty:
            return n


async def _notify_ingestor(symbols: list) -> None:
    """Ask the market ingestor to stream exactly ``symbols``. Failures are logged, not raised.

    An ingestor built before SetSymbols answers UNIMPLEMENTED; it then gets ChangeSymbol with the
    first symbol, so it streams one symbol as before.
    """
    try:
        async with grpc.aio.insecure_channel(f"{MARKET_INGESTOR_HOST}:{MARKET_INGESTOR_PORT}") as channel:
            stub = live_pb2_grpc.LiveFeedServiceStub(channel)
            try:
                response = await stub.SetSymbols(live_pb2.SetSymbolsRequest(symbols=symbols), timeout=5.0)
            except grpc.aio.AioRpcError as e:
                if e.code() != grpc.StatusCode.UNIMPLEMENTED or not symbols:
                    raise
                logger.warning("market_ingestor has no SetSymbols; streaming only %s", symbols[0])
                response = await stub.ChangeSymbol(live_pb2.ChangeSymbolRequest(symbol=symbols[0]), timeout=5.0)
            if not response.success:
                logger.warning(f"market_ingestor refused symbols {symbols}: {response.message}")
    except Exception as e:
        logger.error(f"Error communicating with market_ingestor: {e}")


def live_symbols() -> list:
    """Symbols of the active LIVE sessions, sorted."""
    return sorted({s.symbol for s in list(session_manager.sessions.values())
                   if s.is_active() and s.mode == "LIVE" and s.symbol})


async def sync_ingestor_symbols() -> None:
    """Tell the ingestor the current set of LIVE symbols, if it changed."""
    wanted = live_symbols()
    if wanted == runtime.active_symbols:
        return
    runtime.active_symbols = wanted
    if not wanted:
        runtime.active_source = None
    await _notify_ingestor(wanted)


async def set_session_mode(
    session: UserSession,
    mode: str,
    symbol: Optional[str] = None,
    source: str = "BINANCE",
) -> None:
    """Switch one session between REPLAY and LIVE.

    Stops the current feeder, drops queued snapshots and the session's buffers (so replay and
    live data never mix), resets the session's DeepLOB window, then starts the feeder for the
    new mode. LIVE uses ``symbol`` if given, else BTCUSDT; the ingestor is then asked to stream
    every LIVE session's symbol (P3-7), so other sessions keep theirs.
    """
    if mode not in MODES:
        raise ValueError(f"Invalid mode {mode!r}")
    async with session.mode_lock:
        await stop_feeder(session)
        dropped = _drain(session.raw_snapshot_queue) + _drain(session.processed_snapshot_queue)
        session.replay_buffer.clear()
        session.data_buffer.clear()
        inference_engine.cleanup_session(session.session_id)
        # Fresh analytics engine (OFI deltas, baselines, VPIN, regime model) for the new data; a
        # snapshot still in flight from the old mode is dropped by the worker's generation check.
        reset_session_analytics(session)

        previous = session.mode
        session.mode = mode
        if mode == "LIVE":
            session.symbol = symbol or DEFAULT_LIVE_SYMBOL
            runtime.active_source = source
        else:
            session.symbol = None
        await sync_ingestor_symbols()

        session.last_activity = datetime.now()
        start_feeder(session)
        logger.info(
            f"Session {session.session_id}: mode {previous} -> {mode}"
            f" (symbol={session.symbol}, dropped {dropped} queued snapshots)"
        )


# --------------------------------------------------
# Open / close
# --------------------------------------------------
async def open_session_for_websocket(
    session_id: str,
    user_id: int,
    initial_mode: Optional[str] = None,
    symbol: Optional[str] = None,
) -> UserSession:
    """Create the session (first connect) or attach to it (same owner). Raises SessionAccessError."""
    session, evicted, created = await session_manager.create_session_capped(
        session_id, user_id, MAX_SESSIONS_PER_USER
    )
    for victim in evicted:
        await release_session(victim)

    if session is None:
        raise SessionAccessError(
            f"Session limit reached ({MAX_SESSIONS_PER_USER} per user); close another tab and retry"
        )
    if not created:
        if session.user_id != user_id:
            raise SessionAccessError("Session belongs to another user")
        return session

    session.replay_source = "CSV" if "model-test" in session_id else "DB"
    session.worker_tasks = [
        asyncio.create_task(session_analytics_worker_async(session), name=f"analytics:{session_id}"),
        asyncio.create_task(session_broadcast_loop(session), name=f"broadcast:{session_id}"),
    ]
    if initial_mode == "LIVE":
        await set_session_mode(session, "LIVE", symbol)
    else:
        start_feeder(session)
    logger.info(f"Session {session_id} opened for user {user_id} in {session.mode} mode ({session.replay_source} replay)")
    return session


async def release_session(session: UserSession) -> None:
    """Stop a session that is already out of the registry and free its model/strategy state."""
    session.shutdown()  # workers exit on their next is_active() check
    await stop_feeder(session)
    inference_engine.cleanup_session(session.session_id)
    strategy_manager.cleanup_session(session.session_id)
    if session.mode == "LIVE":
        await sync_ingestor_symbols()


async def end_session(session_id: str) -> bool:
    """Remove a session from the registry and release it. Returns False if it didn't exist."""
    session = session_manager.sessions.get(session_id)
    if session is None:
        return False
    await session_manager.delete_session(session_id)
    await release_session(session)
    return True


async def cleanup_stale_sessions() -> int:
    """End sessions that are inactive, or have had no WebSocket for SESSION_DETACHED_TTL_SECONDS."""
    cutoff = datetime.now() - timedelta(seconds=SESSION_DETACHED_TTL_SECONDS)
    stale = [
        sid for sid, s in list(session_manager.sessions.items())
        if not s.is_active()
        or (s.ws_connections <= 0 and s.detached_since is not None and s.detached_since < cutoff)
    ]
    for sid in stale:
        logger.info(f"Cleaning up stale session {sid}")
        await end_session(sid)
    return len(stale)


async def end_all_sessions() -> None:
    """Shutdown hook: stop every session's tasks."""
    for sid in list(session_manager.sessions.keys()):
        await end_session(sid)
