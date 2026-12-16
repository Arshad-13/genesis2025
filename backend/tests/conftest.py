import os
import sys
from pathlib import Path

os.environ["TEST_AUTH_BYPASS"] = "true"
os.environ["SECRET_KEY"] = "0123456789abcdef0123456789abcdef"
os.environ["DATABASE_URL"] = ""
# Never reach real services from the unit suite (FIX_PLAN P4-24). An empty DB_HOST made asyncpg fall back to
# localhost, so a local TimescaleDB on 5433 (or a running market ingestor on 6000) changed test results.
# Port 9 (discard) is closed on dev machines and CI. One DB attempt, no backoff: Windows takes ~2 s to refuse a
# connection, and the default 3 retries with backoff made the suite ~2.5x slower. tests/requires_services undoes this.
_UNREACHABLE = {
    "DB_HOST": "127.0.0.1", "DB_PORT": "9", "DB_MAX_RETRIES": "1", "DB_RETRY_DELAY": "0",
    "MARKET_INGESTOR_HOST": "127.0.0.1", "MARKET_INGESTOR_PORT": "9",
}
os.environ.update(_UNREACHABLE)

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest


@pytest.fixture(autouse=True)
def _drop_sessions_after_test():
    """Sessions created through one TestClient must not leak into the next test (FIX_PLAN P4-24)."""
    yield
    from app.state import session_manager
    session_manager.sessions.clear()


@pytest.fixture
def sample_snapshot():
    return {
        "timestamp": "2025-12-24T12:00:00",
        "mid_price": 100.0,
        "bids": [
            [99.95, 1000], [99.90, 1500], [99.85, 2000], [99.80, 2500], [99.75, 3000],
            [99.70, 1000], [99.65, 1500], [99.60, 2000], [99.55, 2500], [99.50, 3000]
        ],
        "asks": [
            [100.05, 1000], [100.10, 1500], [100.15, 2000], [100.20, 2500], [100.25, 3000],
            [100.30, 1000], [100.35, 1500], [100.40, 2000], [100.45, 2500], [100.50, 3000]
        ]
    }


@pytest.fixture
def invalid_snapshot():
    return {
        "timestamp": "2025-12-24T12:00:00",
        "mid_price": float('nan'),
        "bids": [[99.95, float('inf')], [99.90, -100]],
        "asks": [[100.05, 0], [100.10, float('nan')]]
    }


@pytest.fixture
def wide_spread_snapshot():
    return {
        "timestamp": "2025-12-24T12:00:00",
        "mid_price": 100.0,
        "bids": [[95.0, 1000]],
        "asks": [[105.0, 1000]]
    }


@pytest.fixture
def crossed_book_snapshot():
    return {
        "timestamp": "2025-12-24T12:00:00",
        "mid_price": 100.0,
        "bids": [[100.10, 1000]],
        "asks": [[99.90, 1000]]
    }
