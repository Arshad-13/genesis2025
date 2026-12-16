"""/health: database checks, 503 when degraded, idle backend stays healthy (FIX_PLAN P4-9)."""
import asyncio
import time
from collections import defaultdict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

import app.api.monitoring as monitoring
from app.main import app
from app.state import metrics, session_manager


class FakeSession:
    """Minimal stand-in for UserSession: what /health and the mode summary read."""

    def __init__(self, state, mode="REPLAY"):
        self.state = state
        self.mode = mode

    def is_active(self):
        return True


@pytest.fixture
def client():
    return TestClient(app)  # no lifespan needed for /health


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    # Isolate from sessions and metrics left behind by other tests' TestClients.
    monkeypatch.setattr(metrics, "last_snapshot_time", None)
    monkeypatch.setattr(metrics, "total_errors", 0)
    monkeypatch.setattr(metrics, "total_snapshots_processed", 0)
    monkeypatch.setattr(monitoring, "_error_samples", monitoring.deque())
    monkeypatch.setattr(session_manager, "sessions", {})
    yield []


def test_test_mode_is_healthy_and_keeps_fields(client):
    r = client.get("/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "healthy"
    for field in ("issues", "mode", "uptime", "snapshots_processed"):
        assert field in data
    assert data["checks"]["market_db"]["status"] == "skipped"       # TEST_AUTH_BYPASS: no DB
    assert data["checks"]["auth_db"]["status"] == "not_configured"  # DATABASE_URL empty


def test_market_db_down_returns_503(client, monkeypatch):
    monkeypatch.setenv("TEST_AUTH_BYPASS", "false")

    async def no_pool():
        raise ConnectionRefusedError("connection refused")

    monkeypatch.setattr(monitoring, "get_connection_pool", no_pool)
    r = client.get("/health", headers={})
    assert r.status_code == 503
    data = r.json()
    assert data["status"] == "degraded"
    assert data["checks"]["market_db"]["status"] == "unreachable"
    assert any("Market database" in issue for issue in data["issues"])


def test_market_db_hanging_is_bounded_by_timeout(client, monkeypatch):
    monkeypatch.setenv("TEST_AUTH_BYPASS", "false")
    monkeypatch.setattr(monitoring, "HEALTH_DB_TIMEOUT_SECONDS", 0.1)

    async def hang():
        await asyncio.sleep(10)

    monkeypatch.setattr(monitoring, "get_connection_pool", hang)
    start = time.time()
    r = client.get("/health")
    assert time.time() - start < 3
    assert r.status_code == 503


def test_market_db_ok(client, monkeypatch):
    monkeypatch.setenv("TEST_AUTH_BYPASS", "false")

    class Conn:
        async def fetchval(self, q):
            return 1

    class Acquire:
        async def __aenter__(self):
            return Conn()

        async def __aexit__(self, *exc):
            return False

    class Pool:
        def get_idle_size(self): return 1
        def get_size(self): return 2
        def get_max_size(self): return 10
        def acquire(self): return Acquire()

    async def pool():
        return Pool()

    monkeypatch.setattr(monitoring, "get_connection_pool", pool)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["checks"]["market_db"]["status"] == "ok"


def test_auth_db_configured_ok_and_unreachable(client, monkeypatch, tmp_path):
    monkeypatch.setattr(monitoring, "db_engine", create_engine("sqlite://"))
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["checks"]["auth_db"]["status"] == "ok"

    missing = tmp_path / "no_such_dir" / "x.db"
    monkeypatch.setattr(monitoring, "db_engine", create_engine(f"sqlite:///{missing}"))
    r = client.get("/health")
    assert r.status_code == 503
    assert r.json()["checks"]["auth_db"]["status"] == "unreachable"


def test_no_data_yet_is_healthy(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["checks"]["last_snapshot_ago_seconds"] is None


def test_stale_data_without_playing_session_is_only_a_warning(client, monkeypatch):
    monkeypatch.setattr(metrics, "last_snapshot_time", time.time() - 120)
    session_manager.sessions["health-test-paused"] = FakeSession("PAUSED")
    r = client.get("/health")
    assert r.status_code == 200
    assert any("no session is playing" in issue for issue in r.json()["issues"])


def test_stale_data_with_playing_session_is_degraded(client, monkeypatch):
    monkeypatch.setattr(metrics, "last_snapshot_time", time.time() - 120)
    session_manager.sessions["health-test-playing"] = FakeSession("PLAYING")
    session_manager.sessions["health-test-paused"] = FakeSession("PAUSED")
    r = client.get("/health")
    assert r.status_code == 503
    assert r.json()["checks"]["playing_sessions"] == 1


def test_error_rate_uses_recent_window(monkeypatch):
    monkeypatch.setattr(monitoring, "ERROR_RATE_WINDOW_SECONDS", 0.05)
    # Startup: no baseline yet -> totals since start
    assert monitoring._recent_error_rate({"total_errors": 500, "total_snapshots_processed": 1000}) == (500, 1000)
    # Later calls measure against the oldest sample still covering the window, so the 500 errors
    # from before it no longer count.
    time.sleep(0.06)
    assert monitoring._recent_error_rate({"total_errors": 500, "total_snapshots_processed": 2000}) == (0, 1000)
    time.sleep(0.06)
    monitoring._recent_error_rate({"total_errors": 510, "total_snapshots_processed": 2500})
    assert monitoring._recent_error_rate({"total_errors": 520, "total_snapshots_processed": 3000}) == (20, 1000)
    assert len(monitoring._error_samples) <= 3   # old samples are pruned


def test_drops_do_not_count_as_errors(client, monkeypatch):
    """Backpressure and full-queue drops are load shedding, not failures (FIX_PLAN P4-21)."""
    monkeypatch.setattr(metrics, "total_drops", 0)
    monkeypatch.setattr(metrics, "drop_counts", defaultdict(int))
    monkeypatch.setattr(metrics, "error_counts", defaultdict(int))
    monkeypatch.setattr(metrics, "total_snapshots_processed", 1000)
    for _ in range(500):
        metrics.record_drop("queue_backpressure")
    stats = metrics.get_stats()
    assert stats["total_errors"] == 0 and stats["total_drops"] == 500
    assert stats["drop_breakdown"] == {"queue_backpressure": 500}
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["checks"]["dropped_total"] == 500


def test_health_reports_sessions_by_mode(client):
    """Mode is per session (P3-3); /health shows the per-mode counts next to the summary (FIX_PLAN P4-14)."""
    session_manager.sessions["h-replay-1"] = FakeSession("PLAYING", mode="REPLAY")
    session_manager.sessions["h-replay-2"] = FakeSession("PAUSED", mode="REPLAY")
    session_manager.sessions["h-live"] = FakeSession("PAUSED", mode="LIVE")
    data = client.get("/health").json()
    assert data["sessions_by_mode"] == {"REPLAY": 2, "LIVE": 1}
    assert data["mode"] == "MIXED"
