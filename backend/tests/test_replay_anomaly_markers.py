"""Replay timeline markers are anomalies the session's engine detected, never invented ones (FIX_PLAN P7-14)."""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api import replay
from app.core.security import create_access_token
from app.main import app
from app.services import session_lifecycle
from app.services.pipeline import get_session_processor
from app.services.sessions import UserSession
from app.state import session_manager
from tests.synthetic_data import SyntheticDataGenerator as G

OWNER, OTHER = 101, 202
START = datetime(2023, 1, 9, tzinfo=timezone.utc)
END = datetime(2023, 1, 20, tzinfo=timezone.utc)
DETECTED_AT = datetime(2023, 1, 12, 8, 30, tzinfo=timezone.utc)


class _FakeConn:
    """l2_orderbook with ordinary rows: any query for timestamps returns rows, none of them anomalies."""

    async def fetchrow(self, query, *args):
        return (3_730_870, START, END)

    async def fetch(self, query, *args):
        return [(START + timedelta(seconds=0.25 * i),) for i in range(15)]


@pytest.fixture
def client(monkeypatch):
    async def _get():
        return _FakeConn()

    async def _return(conn):
        return None

    async def _no_ingestor(symbols):
        return None

    monkeypatch.setattr(replay, "get_connection", _get)
    monkeypatch.setattr(replay, "return_connection", _return)
    monkeypatch.setattr(session_lifecycle, "_notify_ingestor", _no_ingestor)
    return TestClient(app)  # no lifespan: no DB pool, no workers


@pytest.fixture
def session():
    s = UserSession(f"t-{uuid.uuid4()}", user_id=OWNER)
    session_manager.sessions[s.session_id] = s
    return s


def _headers(user_id):
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user_id)})}"}


def _detect(session, ts):
    """Run a snapshot with real liquidity gaps through the session's own engine, as the worker does."""
    snapshot = {**G.generate_liquidity_crisis(), "timestamp": ts}
    processed, _, _ = get_session_processor(session).process(snapshot)
    return processed


def _markers(client, session, path, user_id=OWNER):
    r = client.get(f"/replay/{session.session_id}/{path}", headers=_headers(user_id))
    assert r.status_code == 200
    assert r.json()["status"] == "success"
    return r.json()["anomaly_markers"]


PATHS = ["metadata", "anomaly-markers"]


@pytest.mark.parametrize("path", PATHS)
def test_no_markers_when_nothing_was_detected(client, session, path):
    assert _markers(client, session, path) == []


def test_metadata_still_returns_the_dataset_bounds(client, session):
    body = client.get(f"/replay/{session.session_id}/metadata", headers=_headers(OWNER)).json()
    assert body["total_records"] == 3_730_870
    assert (body["start_time"], body["end_time"]) == (START.isoformat(), END.isoformat())


@pytest.mark.parametrize("path", PATHS)
def test_markers_are_detected_anomalies_at_snapshot_time(client, session, path):
    assert _detect(session, DETECTED_AT)["anomalies"]
    # Several alerts on one snapshot make one mark, at the snapshot's time and not the wall clock
    assert _markers(client, session, path) == [DETECTED_AT.isoformat()]


def test_markers_are_in_time_order_after_a_rewind(client, session):
    manager = get_session_processor(session).analytics_engine.alert_manager
    earlier = DETECTED_AT - timedelta(hours=1)
    for ts in (DETECTED_AT, earlier, DETECTED_AT):
        manager.log_alert({"type": "SPOOFING", "severity": "high", "message": "m"}, ts)
    assert _markers(client, session, "anomaly-markers") == [earlier.isoformat(), DETECTED_AT.isoformat()]


@pytest.mark.parametrize("path", PATHS)
def test_markers_are_per_session_and_owner_only(client, session, path):
    mine_too = UserSession(f"t-{uuid.uuid4()}", user_id=OWNER)
    session_manager.sessions[mine_too.session_id] = mine_too
    _detect(session, DETECTED_AT)
    assert _markers(client, mine_too, path) == []
    r = client.get(f"/replay/{session.session_id}/{path}", headers=_headers(OTHER))
    assert r.status_code == 404
    assert "anomaly_markers" not in r.json()


def test_live_and_csv_alerts_are_not_put_on_the_replay_timeline(client, session):
    """Their snapshots carry wall-clock time, not a position in the replayed dataset."""
    _detect(session, DETECTED_AT)
    session.replay_source = "CSV"
    assert _markers(client, session, "anomaly-markers") == []
    session.replay_source = "DB"

    async def live_and_back():
        await session_lifecycle.set_session_mode(session, "LIVE")
        _detect(session, datetime.now(timezone.utc).isoformat())
        assert replay.detected_anomaly_markers(session) == []
        await session_lifecycle.set_session_mode(session, "REPLAY")
        await session_lifecycle.stop_feeder(session)

    asyncio.run(live_and_back())
    assert _markers(client, session, "anomaly-markers") == []
