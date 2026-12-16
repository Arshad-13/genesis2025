"""Health, metrics, DB-pool stats and analytics-engine status/switching/benchmarks."""
import asyncio
import logging
import os
import time
from collections import deque
import uuid

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import CPP_ENGINE_HOST, CPP_ENGINE_PORT, USE_CPP_ENGINE
from app.core.database import engine as db_engine
from app.core.db_pool import get_connection_pool, get_pool_stats
from app.services.analytics.core import AnalyticsEngine
from app.services.engine_control import initialize_cpp_engine
from app.state import engine_state_lock, manager, metrics, runtime, session_manager

router = APIRouter(tags=["Monitoring"])
logger = logging.getLogger(__name__)



@router.get("/metrics")
def get_metrics():
    """Prometheus-compatible metrics endpoint."""
    stats = metrics.get_stats()
    return stats

# /health tuning (FIX_PLAN P4-9)
HEALTH_DB_TIMEOUT_SECONDS = 3.0   # budget per database (both run concurrently); Docker allows 5 s
STALE_DATA_SECONDS = 10           # no snapshot for this long while a session is PLAYING = degraded
ERROR_RATE_WINDOW_SECONDS = 300   # error rate is judged over roughly this window, not since startup
_error_samples: deque = deque()   # (monotonic time, total_errors, total_snapshots) per /health call


async def _probe_market_db() -> dict:
    # Creates the pool if startup couldn't (e.g. the DB came up later), so health can recover.
    pool = await get_connection_pool()
    if pool.get_idle_size() == 0 and pool.get_size() >= pool.get_max_size():
        # Every connection is in use (each REPLAY session holds one, P3-1): the DB is reachable,
        # but probing would just wait for a free connection.
        return {"status": "saturated", "healthy": True, "size": pool.get_size()}
    async with pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ok", "healthy": True}


async def _check_market_db() -> dict:
    """asyncpg pool for l2_orderbook: create it if needed, then run SELECT 1."""
    if os.getenv("TEST_AUTH_BYPASS", "").lower() == "true":
        return {"status": "skipped", "healthy": True}  # tests run without a database, like the lifespan
    try:
        return await asyncio.wait_for(_probe_market_db(), HEALTH_DB_TIMEOUT_SECONDS)
    except Exception as e:  # includes asyncio.TimeoutError
        return {"status": "unreachable", "healthy": False, "error": str(e) or type(e).__name__}


def _ping_auth_db():
    with db_engine.connect() as conn:
        conn.execute(text("SELECT 1"))


async def _check_auth_db() -> dict:
    """SQLAlchemy database (users, alert rules), if DATABASE_URL is configured."""
    if db_engine is None:
        return {"status": "not_configured", "healthy": True}
    try:
        await asyncio.wait_for(asyncio.to_thread(_ping_auth_db), HEALTH_DB_TIMEOUT_SECONDS)
        return {"status": "ok", "healthy": True}
    except Exception as e:
        return {"status": "unreachable", "healthy": False, "error": str(e) or type(e).__name__}


def _recent_error_rate(stats: dict):
    """(errors, snapshots) over the last ERROR_RATE_WINDOW_SECONDS, measured between /health calls.

    Before a baseline sample exists this is the total since startup.
    """
    now = time.monotonic()
    errors, snapshots = stats["total_errors"], stats["total_snapshots_processed"]
    _error_samples.append((now, errors, snapshots))
    while len(_error_samples) > 1 and now - _error_samples[1][0] >= ERROR_RATE_WINDOW_SECONDS:
        _error_samples.popleft()
    _, base_errors, base_snapshots = _error_samples[0]
    if len(_error_samples) == 1:
        base_errors = base_snapshots = 0
    return errors - base_errors, snapshots - base_snapshots


@router.get("/health")
async def health_check():
    """Health check for load balancers and monitoring: 200 when healthy, 503 when degraded."""
    stats = metrics.get_stats()

    is_healthy = True
    issues = []

    # Check 1: databases. The market-data pool, and the users/alerts DB if configured.
    market_db, auth_db = await asyncio.gather(_check_market_db(), _check_auth_db())
    if not market_db["healthy"]:
        is_healthy = False
        issues.append(f"Market database unreachable: {market_db.get('error')}")
    elif market_db["status"] == "saturated":
        issues.append("Market database pool fully in use")
    if not auth_db["healthy"]:
        is_healthy = False
        issues.append(f"Auth database unreachable: {auth_db.get('error')}")

    # Check 2: are we processing data? Only a PLAYING session is expected to produce data, so an
    # idle backend (fresh start, no sessions, everything paused) is not degraded.
    playing = sum(1 for s in list(session_manager.sessions.values()) if s.state == "PLAYING")
    stale_for = stats["last_snapshot_ago_seconds"]
    if stale_for is not None and stale_for > STALE_DATA_SECONDS:
        if playing:
            is_healthy = False
            issues.append(f"No data processed in {stale_for}s while {playing} session(s) are playing")
        else:
            issues.append(f"No data processed in {stale_for}s (no session is playing)")

    # Check 3: error rate over the recent window
    window_errors, window_snapshots = _recent_error_rate(stats)
    if window_snapshots > 100:
        error_rate = window_errors / window_snapshots
        if error_rate > 0.05:  # More than 5% errors
            is_healthy = False
            issues.append(f"High error rate: {error_rate*100:.1f}%")

    # Check 4: latency (informational)
    if stats["p99_latency_ms"] > 1000:  # P99 > 1 second
        issues.append(f"High P99 latency: {stats['p99_latency_ms']}ms")

    body = {
        "status": "healthy" if is_healthy else "degraded",
        "issues": issues,
        "mode": runtime.mode,
        "sessions_by_mode": stats["sessions_by_mode"],  # per-session modes (P3-3); "mode" is only a summary
        "uptime": stats["uptime_seconds"],
        "snapshots_processed": stats["total_snapshots_processed"],
        "checks": {
            "market_db": market_db,
            "auth_db": auth_db,
            "playing_sessions": playing,
            "dropped_total": stats["total_drops"],  # informational: drops don't count toward the error rate
            "last_snapshot_ago_seconds": stale_for,
        },
    }
    return JSONResponse(status_code=200 if is_healthy else 503, content=body)



@router.get("/metrics/dashboard")
def metrics_dashboard():
    """Return metrics plus WebSocket count, buffer size and DB-pool stats as JSON for the UI."""
    stats = metrics.get_stats()
    stats["active_websocket_connections"] = manager.connection_count()   # open sockets
    stats["active_websocket_sessions"] = len(manager.active_connections)  # sessions with >= 1 socket
    stats["buffer_size"] = sum(len(s.data_buffer) for s in list(session_manager.sessions.values()))  # all sessions
    stats["db_pool"] = get_pool_stats()
    return stats

@router.get("/db/pool")
def database_pool_stats():
    """Get detailed database connection pool statistics."""
    return get_pool_stats()

@router.get("/db/health")
def database_health():
    """Check database connection pool health."""
    pool_stats = get_pool_stats()
    
    is_healthy = True
    issues = []
    
    if pool_stats["status"] != "active":
        is_healthy = False
        issues.append("Pool not initialized")
    elif pool_stats["failed_acquisitions"] > 10:
        is_healthy = False
        issues.append(f"High failure rate: {pool_stats['failed_acquisitions']} failed acquisitions")
    elif pool_stats["utilization_percent"] > 90:
        issues.append(f"High utilization: {pool_stats['utilization_percent']}%")
    
    if pool_stats["status"] == "active" and pool_stats.get("avg_acquisition_time_ms", 0) > 50:
        issues.append(f"Slow acquisitions: {pool_stats['avg_acquisition_time_ms']}ms avg")
    
    return {
        "status": "healthy" if is_healthy else "degraded",
        "issues": issues,
        "pool_stats": pool_stats
    }

@router.get("/benchmark/latency")
def latency_benchmark():
    """Compare Python vs C++ engine performance."""
    def avg(x): return sum(x) / len(x) if x else 0

    return {
        "python_avg_ms": round(avg(metrics.py_latency), 3),
        "cpp_avg_ms": round(avg(metrics.cpp_latency), 3),
        "python_samples": len(metrics.py_latency),
        "cpp_samples": len(metrics.cpp_latency),
        "winner": "cpp" if avg(metrics.cpp_latency) < avg(metrics.py_latency) else "python"
    }

@router.get("/engine/status")
def engine_status():
    """Get current analytics engine status and configuration."""
    return {
        "active_engine": runtime.engine_mode,
        "cpp_enabled": USE_CPP_ENGINE,
        "cpp_host": CPP_ENGINE_HOST,
        "cpp_port": CPP_ENGINE_PORT,
        "cpp_available": runtime.cpp_client is not None,
        "fallback_available": True,  # Python engine always available
        # Analytics state is per session (FIX_PLAN P2-3): one engine per active session
        "session_engines": sum(1 for s in list(session_manager.sessions.values()) if s.analytics is not None),
    }

@router.post("/engine/switch/{target_engine}")
def switch_engine(target_engine: str):
    """Manually switch between C++ and Python engines."""
    
    if target_engine not in ["cpp", "python"]:
        return {"status": "error", "message": "Invalid engine. Choose 'cpp' or 'python'"}
    
    if target_engine == "cpp":
        if not USE_CPP_ENGINE:
            return {"status": "error", "message": "C++ engine disabled in configuration"}
        
        # Try to reinitialize C++ engine (uses lock internally)
        success = initialize_cpp_engine()
        if success:
            return {"status": "success", "message": "Switched to C++ engine", "engine": runtime.engine_mode}
        else:
            return {"status": "error", "message": "C++ engine unavailable, using Python", "engine": runtime.engine_mode}
    
    elif target_engine == "python":
        with engine_state_lock:
            runtime.engine_mode = "python"
        logger.info("Manually switched to Python engine")
        return {"status": "success", "message": "Switched to Python engine", "engine": runtime.engine_mode}

@router.post("/engine/benchmark")
def run_benchmark():
    """Time the full Python engine against the C++ core alone, on a synthetic snapshot (throwaway state).

    Not an end-to-end comparison: on the C++ path the Python extended analytics still run after the
    gRPC call. For that, use backend/scripts/benchmark/engine_end_to_end.py (FIX_PLAN P2-10).
    """
    if runtime.engine_mode != "cpp" or runtime.cpp_client is None:
        return {"status": "error", "message": "C++ engine not available for benchmarking"}
    # Never touch a session's state: a fresh Python engine and a one-off C++ key
    engine = AnalyticsEngine()
    cpp_client = runtime.cpp_client
    bench_key = f"__benchmark__:{uuid.uuid4().hex[:8]}"
    try:
        return _run_benchmark(engine, cpp_client, bench_key)
    finally:
        try:
            cpp_client.release_session(bench_key)
        except Exception:
            pass


def _run_benchmark(engine, cpp_client, bench_key):
    
    test_snapshot = {
        "timestamp": "2024-01-01T00:00:00",
        "bids": [[100.0 - i*0.01, 100 + i*10] for i in range(10)],
        "asks": [[100.0 + i*0.01, 100 + i*10] for i in range(10)],
        "mid_price": 100.0
    }
    
    # Warmup
    for _ in range(10):
        engine.process_snapshot(test_snapshot)
        cpp_client.process_snapshot(test_snapshot, session_id=bench_key)
    
    # Benchmark Python
    py_times = []
    for _ in range(100):
        start = time.time()
        engine.process_snapshot(test_snapshot)
        py_times.append((time.time() - start) * 1000)
    
    # Benchmark C++
    cpp_times = []
    for _ in range(100):
        try:
            result = cpp_client.process_snapshot(test_snapshot, session_id=bench_key)
            cpp_times.append(result.get("latency_ms", 0))
        except Exception as e:
            return {"status": "error", "message": f"C++ benchmark failed: {e}"}
    
    py_avg = sum(py_times) / len(py_times)
    cpp_avg = sum(cpp_times) / len(cpp_times)
    
    return {
        "status": "success",
        "python": {
            "avg_ms": round(py_avg, 3),
            "min_ms": round(min(py_times), 3),
            "max_ms": round(max(py_times), 3),
            "p50_ms": round(sorted(py_times)[50], 3),
            "p95_ms": round(sorted(py_times)[95], 3),
            "p99_ms": round(sorted(py_times)[99], 3)
        },
        "cpp": {
            "avg_ms": round(cpp_avg, 3),
            "min_ms": round(min(cpp_times), 3),
            "max_ms": round(max(cpp_times), 3),
            "p50_ms": round(sorted(cpp_times)[50], 3),
            "p95_ms": round(sorted(cpp_times)[95], 3),
            "p99_ms": round(sorted(cpp_times)[99], 3)
        },
        "speedup": round(py_avg / cpp_avg, 2) if cpp_avg > 0 else 0,
        "winner": "cpp" if cpp_avg < py_avg else "python"
    }
