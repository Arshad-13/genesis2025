"""Phase 3 access control: WebSocket auth, session ownership, per-user cap, per-session mode,
profile-name validation, per-user reports and the per-batch replay connection.

FIX_PLAN P3-1, P3-2, P3-3, P3-4, P3-6, P4-3.
"""
import asyncio
import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.security import create_access_token
from app.main import app
from app.services import pipeline, session_lifecycle
from app.state import session_manager

POLICY_VIOLATION = 1008


def _token(user_id: int) -> str:
    return create_access_token({"sub": str(user_id)})


def _cookie(user_id: int) -> dict:
    return {"cookie": f"access_token={_token(user_id)}"}


def _bearer(user_id: int) -> dict:
    return {"Authorization": f"Bearer {_token(user_id)}"}


def _sid() -> str:
    return f"t-{uuid.uuid4()}"


@pytest.fixture
def client(monkeypatch):
    # Don't let a LIVE switch try to reach a real market_ingestor.
    async def _no_ingestor(symbol):
        return None
    monkeypatch.setattr(session_lifecycle, "_notify_ingestor", _no_ingestor)
    with TestClient(app) as c:
        yield c


def _open(client, sid, user_id, query=""):
    """Open a WebSocket as user_id and read the history message."""
    ctx = client.websocket_connect(f"/ws/{sid}{query}", headers=_cookie(user_id))
    ws = ctx.__enter__()
    first = ws.receive_json()
    assert first["type"] == "history"
    return ctx, first


# --------------------------------------------------
# P3-1: WebSocket handshake authentication (bypass disabled)
# --------------------------------------------------
class TestWebSocketAuth:

    @pytest.fixture
    def strict_client(self, monkeypatch):
        monkeypatch.delenv("TEST_AUTH_BYPASS", raising=False)
        # No lifespan: we only exercise the handshake, so no DB pool or C++ connect.
        return TestClient(app)

    def _expect_refused(self, client, url, headers=None):
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(url, headers=headers or {}) as ws:
                ws.receive_json()
        assert exc.value.code == POLICY_VIOLATION
        return exc.value

    def test_rejects_without_cookie(self, strict_client):
        sid = _sid()
        self._expect_refused(strict_client, f"/ws/{sid}")
        assert sid not in session_manager.sessions

    def test_rejects_invalid_token(self, strict_client):
        self._expect_refused(strict_client, f"/ws/{_sid()}", {"cookie": "access_token=not.a.jwt"})

    def test_rejects_token_without_integer_sub(self, strict_client):
        tok = create_access_token({"sub": "not_a_number"})
        self._expect_refused(strict_client, f"/ws/{_sid()}", {"cookie": f"access_token={tok}"})

    def test_accepts_valid_cookie_and_records_owner(self, strict_client):
        sid = _sid()
        with strict_client.websocket_connect(f"/ws/{sid}", headers=_cookie(31)) as ws:
            assert ws.receive_json()["type"] == "history"
            assert session_manager.sessions[sid].user_id == 31
        asyncio.run(session_lifecycle.end_session(sid))

    def test_rejects_foreign_origin(self, strict_client):
        headers = {**_cookie(31), "origin": "https://evil.example"}
        self._expect_refused(strict_client, f"/ws/{_sid()}", headers)

    def test_rejects_unsafe_session_id(self, strict_client):
        self._expect_refused(strict_client, "/ws/bad..id%5C..", _cookie(31))

    def test_bypass_still_works_for_tests(self, monkeypatch):
        monkeypatch.setenv("TEST_AUTH_BYPASS", "true")
        sid = _sid()
        with TestClient(app).websocket_connect(f"/ws/{sid}") as ws:
            assert ws.receive_json()["session_id"] == sid
        assert session_manager.sessions[sid].user_id == 0
        asyncio.run(session_lifecycle.end_session(sid))


class TestIdentityHelpers:
    """app.api.auth helpers used by the middleware and the WebSocket (no NameError paths)."""

    def test_bypass_flag_and_resolution(self, monkeypatch):
        from app.api import auth
        monkeypatch.setenv("TEST_AUTH_BYPASS", "true")
        assert auth.auth_bypass_enabled() is True
        assert auth.resolve_user_id({}, {}) == auth.BYPASS_USER_ID
        assert auth.resolve_user_id({"access_token": _token(9)}, {}) == 9

        monkeypatch.delenv("TEST_AUTH_BYPASS")
        assert auth.auth_bypass_enabled() is False
        assert auth.resolve_user_id({}, {}) is None
        assert auth.resolve_user_id({}, {"authorization": f"Bearer {_token(8)}"}) == 8
        assert auth.resolve_user_id({"access_token": "garbage"}, {}) is None
        assert auth.user_id_from_token(create_access_token({"sub": "abc"})) is None

    def test_route_401_for_non_integer_sub(self, monkeypatch):
        monkeypatch.delenv("TEST_AUTH_BYPASS", raising=False)
        tok = create_access_token({"sub": "not_a_number"})
        r = TestClient(app).get("/sessions", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 401


# --------------------------------------------------
# P3-2: ownership
# --------------------------------------------------
class TestOwnership:

    def test_non_owner_gets_404_everywhere(self, client):
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=101)
        try:
            other = _bearer(202)
            owner = _bearer(101)
            checks = [
                ("post", f"/replay/{sid}/start", None),
                ("post", f"/replay/{sid}/pause", None),
                ("post", f"/replay/{sid}/speed/2", None),
                ("get", f"/replay/{sid}/state", None),
                ("get", f"/replay/{sid}/metadata", None),
                ("post", f"/replay/{sid}/seek", {"timestamp": "2023-01-10T00:00:00"}),
                ("get", f"/strategy/{sid}/config", None),
                ("post", f"/strategy/{sid}/start", None),
                ("post", f"/strategy/{sid}/profile", {"action": "save", "name": "x"}),
                ("get", f"/alerts/rules/{sid}", None),
                ("delete", f"/alerts/rules/{sid}", None),
                ("get", f"/alerts/history/{sid}", None),
                ("post", "/alerts/rules", {"session_id": sid, "metric_name": "spread",
                                           "operator": ">", "threshold_value": 1}),
                ("post", "/mode", {"session_id": sid, "mode": "LIVE"}),
                ("delete", f"/sessions/{sid}", None),
            ]
            for method, url, body in checks:
                kwargs = {"headers": other}
                if body is not None:
                    kwargs["json"] = body
                r = client.request(method.upper(), url, **kwargs)
                assert r.status_code == 404, f"{method} {url} -> {r.status_code}"
                assert r.json()["status"] == "error"

            # The owner still gets through.
            assert client.get(f"/replay/{sid}/state", headers=owner).status_code == 200
            assert client.get(f"/strategy/{sid}/config", headers=owner).status_code == 200
            assert sid in session_manager.sessions  # the foreign DELETE did nothing
        finally:
            ctx.__exit__(None, None, None)

    def test_other_user_cannot_attach_websocket(self, client):
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=103)
        try:
            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect(f"/ws/{sid}", headers=_cookie(204)) as ws:
                    ws.receive_json()
            assert exc.value.code == POLICY_VIOLATION
        finally:
            ctx.__exit__(None, None, None)

    def test_sessions_lists_only_callers_sessions(self, client):
        mine, theirs = _sid(), _sid()
        c1, _ = _open(client, mine, user_id=105)
        c2, _ = _open(client, theirs, user_id=206)
        try:
            listed = client.get("/sessions", headers=_bearer(105)).json()
            ids = {s["session_id"] for s in listed["sessions"]}
            assert ids == {mine}
            assert listed["total_sessions"] == 1
            assert all(s["user_id"] == 105 for s in listed["sessions"])
        finally:
            c1.__exit__(None, None, None)
            c2.__exit__(None, None, None)

    def test_strategy_compat_route_uses_callers_session(self, client):
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=107)
        try:
            r = client.post("/strategy/start", headers=_bearer(107))
            assert r.json()["session_id"] == sid
            assert client.post("/strategy/start", headers=_bearer(208)).status_code == 404
        finally:
            ctx.__exit__(None, None, None)


# --------------------------------------------------
# P3-1: per-user session cap
# --------------------------------------------------
def test_session_cap_refuses_then_evicts_detached(client, monkeypatch):
    monkeypatch.setattr(session_lifecycle, "MAX_SESSIONS_PER_USER", 2)
    user = 309
    a, b, c = _sid(), _sid(), _sid()
    ca, _ = _open(client, a, user)
    cb, _ = _open(client, b, user)
    try:
        # Both sessions have an open socket: a third one is refused.
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"/ws/{c}", headers=_cookie(user)) as ws:
                ws.receive_json()
        assert exc.value.code == POLICY_VIOLATION
        assert c not in session_manager.sessions

        # Another user is unaffected by this user's cap.
        cd, _ = _open(client, _sid(), 410)
        cd.__exit__(None, None, None)
    finally:
        ca.__exit__(None, None, None)

    # `a` is now detached, so opening `c` evicts it.
    cc, _ = _open(client, c, user)
    try:
        assert a not in session_manager.sessions
        assert {b, c} <= set(session_manager.sessions)
    finally:
        cb.__exit__(None, None, None)
        cc.__exit__(None, None, None)


# --------------------------------------------------
# P3-3 / P4-3: per-session mode
# --------------------------------------------------
class TestPerSessionMode:

    def test_mode_requires_session_id_and_valid_mode(self, client):
        assert client.post("/mode", json={"mode": "LIVE"}).status_code == 400
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=0)
        try:
            for bad in ({"session_id": sid, "mode": "SIMULATION"},
                        {"session_id": sid, "mode": "live!"},
                        {"session_id": sid, "mode": "LIVE", "symbol": "../x"}):
                assert client.post("/mode", json=bad).status_code == 400
        finally:
            ctx.__exit__(None, None, None)

    def test_switch_to_live_stops_replay_feeder_and_back(self, client):
        sid, other = _sid(), _sid()
        ctx, hist = _open(client, sid, user_id=0)
        ctx2, _ = _open(client, other, user_id=0)
        try:
            assert hist["mode"] == "REPLAY"
            session = session_manager.sessions[sid]
            replay_task = session.feeder_task
            assert replay_task is not None and not replay_task.done()

            r = client.post("/mode", json={"session_id": sid, "mode": "LIVE", "symbol": "ethusdt"})
            assert r.status_code == 200
            body = r.json()
            assert body["mode"] == "LIVE" and body["symbol"] == "ETHUSDT"

            assert replay_task.done()            # the DB replay loop was cancelled
            assert session.feeder_task is None   # LIVE is fed by the dispatcher
            assert session.mode == "LIVE"
            # The other session is untouched (mode is no longer global).
            assert session_manager.sessions[other].mode == "REPLAY"
            assert not session_manager.sessions[other].feeder_task.done()

            metrics = client.get("/metrics").json()
            assert metrics["mode"] == "MIXED"
            assert metrics["sessions_by_mode"]["LIVE"] >= 1
            assert client.get("/health").json()["mode"] == "MIXED"
            state = client.get(f"/replay/{sid}/state").json()
            assert state["mode"] == "LIVE" and state["symbol"] == "ETHUSDT"

            r = client.post("/mode", json={"session_id": sid, "mode": "REPLAY"})
            assert r.json()["mode"] == "REPLAY"
            assert session.feeder_task is not None and not session.feeder_task.done()
            assert session.feeder_task is not replay_task
        finally:
            ctx.__exit__(None, None, None)
            ctx2.__exit__(None, None, None)

    def test_websocket_initial_mode_query(self, client):
        sid = _sid()
        ctx, hist = _open(client, sid, user_id=0, query="?mode=LIVE&symbol=SOLUSDT")
        try:
            assert hist["mode"] == "LIVE" and hist["symbol"] == "SOLUSDT"
            assert session_manager.sessions[sid].feeder_task is None
        finally:
            ctx.__exit__(None, None, None)

    def test_model_test_session_uses_csv_feeder(self, client):
        sid = f"model-test-{uuid.uuid4().hex[:8]}"
        ctx, _ = _open(client, sid, user_id=0)
        try:
            s = session_manager.sessions[sid]
            assert s.replay_source == "CSV"
            assert s.feeder_task is not None
        finally:
            ctx.__exit__(None, None, None)


async def test_set_session_mode_cancels_feeder_and_drains_queues(monkeypatch):
    from app.services.sessions import UserSession

    started = []

    async def fake_replay(session):
        started.append(session.session_id)
        while True:
            session.raw_snapshot_queue.put_nowait({"replay": True})
            await asyncio.sleep(0.01)

    async def no_ingestor(symbol):
        return None

    monkeypatch.setattr(session_lifecycle, "session_replay_loop", fake_replay)
    monkeypatch.setattr(session_lifecycle, "_notify_ingestor", no_ingestor)

    s = UserSession("unit-mode", user_id=1)
    session_manager.sessions[s.session_id] = s
    try:
        session_lifecycle.start_feeder(s)
        await asyncio.sleep(0.05)
        feeder = s.feeder_task
        assert not feeder.done() and s.raw_snapshot_queue.qsize() > 0
        old_processor = pipeline.get_session_processor(s)   # the session's replay-mode analytics
        generation = s.analytics_generation

        await session_lifecycle.set_session_mode(s, "LIVE", "BTCUSDT")
        assert feeder.cancelled()
        # Analytics restart from fresh state (P2-3 x P3-3): replay baselines don't leak into LIVE
        assert s.analytics is None and s.analytics_generation == generation + 1
        assert pipeline.get_session_processor(s) is not old_processor
        assert s.raw_snapshot_queue.qsize() == 0      # no replay leftovers mixed into LIVE
        assert s.feeder_task is None
        assert session_manager.has_live_sessions()

        await asyncio.sleep(0.05)
        assert s.raw_snapshot_queue.qsize() == 0      # nothing feeds it any more

        await session_lifecycle.set_session_mode(s, "REPLAY")
        assert s.feeder_task is not None
        await asyncio.sleep(0.02)  # let the new feeder task start
        assert len(started) == 2
    finally:
        session_manager.sessions.pop(s.session_id, None)
        await session_lifecycle.release_session(s)


async def test_live_dispatcher_feeds_only_live_sessions():
    from app.services.pipeline import live_data_dispatcher
    from app.services.sessions import UserSession
    from app.state import raw_snapshot_queue

    live, replay = UserSession("unit-live", 1), UserSession("unit-replay", 1)
    live.mode, live.symbol = "LIVE", "BTCUSDT"
    for s in (live, replay):
        session_manager.sessions[s.session_id] = s
    task = asyncio.create_task(live_data_dispatcher())
    try:
        raw_snapshot_queue.put_nowait({"timestamp": "now", "bids": [], "asks": [], "symbol": "BTCUSDT"})
        for _ in range(100):
            if live.raw_snapshot_queue.qsize():
                break
            await asyncio.sleep(0.01)
        assert live.raw_snapshot_queue.qsize() == 1
        assert replay.raw_snapshot_queue.qsize() == 0
    finally:
        task.cancel()
        for s in (live, replay):
            session_manager.sessions.pop(s.session_id, None)
            s.shutdown()


# --------------------------------------------------
# P3-7: one live symbol per session
# --------------------------------------------------
async def test_live_dispatcher_routes_by_symbol():
    from app.services.pipeline import live_data_dispatcher
    from app.services.sessions import UserSession
    from app.state import raw_snapshot_queue

    btc, eth = UserSession("unit-btc", 1), UserSession("unit-eth", 2)
    btc.mode, btc.symbol = "LIVE", "BTCUSDT"
    eth.mode, eth.symbol = "LIVE", "ETHUSDT"
    for s in (btc, eth):
        session_manager.sessions[s.session_id] = s
    task = asyncio.create_task(live_data_dispatcher())
    try:
        for symbol in ("BTCUSDT", "ETHUSDT", "ETHUSDT", "SOLUSDT"):
            raw_snapshot_queue.put_nowait({"timestamp": "now", "bids": [], "asks": [], "symbol": symbol})
        for _ in range(100):
            if btc.raw_snapshot_queue.qsize() + eth.raw_snapshot_queue.qsize() >= 3:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.02)
        assert btc.raw_snapshot_queue.qsize() == 1
        assert eth.raw_snapshot_queue.qsize() == 2
        assert {btc.raw_snapshot_queue.get_nowait()["symbol"]} == {"BTCUSDT"}
    finally:
        task.cancel()
        for s in (btc, eth):
            session_manager.sessions.pop(s.session_id, None)
            s.shutdown()


async def test_ingestor_streams_the_union_of_live_symbols(monkeypatch):
    """A second user's LIVE symbol no longer replaces the first user's (FIX_PLAN P3-7)."""
    from app.services.sessions import UserSession
    from app.state import runtime

    sent = []

    async def fake_notify(symbols):
        sent.append(list(symbols))

    monkeypatch.setattr(session_lifecycle, "_notify_ingestor", fake_notify)
    monkeypatch.setattr(runtime, "active_symbols", [])
    a, b = UserSession("unit-sym-a", 1), UserSession("unit-sym-b", 2)
    for s in (a, b):
        session_manager.sessions[s.session_id] = s
    try:
        await session_lifecycle.set_session_mode(a, "LIVE", "BTCUSDT")
        await session_lifecycle.set_session_mode(b, "LIVE", "ETHUSDT")
        assert a.symbol == "BTCUSDT" and b.symbol == "ETHUSDT"
        assert sent == [["BTCUSDT"], ["BTCUSDT", "ETHUSDT"]]

        await session_lifecycle.set_session_mode(b, "LIVE", "BTCUSDT")   # same set again: no call
        await session_lifecycle.set_session_mode(a, "LIVE")              # default symbol, still BTC
        assert sent[-1] == ["BTCUSDT"] and len(sent) == 3

        await session_lifecycle.set_session_mode(a, "REPLAY")
        assert len(sent) == 3                                            # b still needs BTC
        session_manager.sessions.pop(b.session_id)
        await session_lifecycle.release_session(b)
        assert sent[-1] == [] and runtime.active_symbols == []
    finally:
        for s in (a, b):
            session_manager.sessions.pop(s.session_id, None)
            await session_lifecycle.release_session(s)


# --------------------------------------------------
# P3-1: the DB replay feeder holds a connection only per batch
# --------------------------------------------------
async def test_replay_loop_releases_connection_between_batches(monkeypatch):
    from app.services import pipeline
    from app.services.sessions import UserSession

    held = {"now": 0, "acquired": 0, "released": 0, "max": 0}
    batches = [[{"ts": datetime(2023, 1, 10, 0, 0, i)} for i in range(3)], []]

    class FakeConn:
        async def fetch(self, query, last_ts, limit):
            return batches.pop(0) if batches else []

    async def fake_get_connection():
        held["now"] += 1
        held["acquired"] += 1
        held["max"] = max(held["max"], held["now"])
        return FakeConn()

    async def fake_return_connection(conn):
        held["now"] -= 1
        held["released"] += 1

    monkeypatch.setattr(pipeline, "get_connection", fake_get_connection)
    monkeypatch.setattr(pipeline, "return_connection", fake_return_connection)
    monkeypatch.setattr(pipeline, "db_row_to_snapshot", lambda row: {"ts": row["ts"]})

    s = UserSession("unit-replay-conn", 1)
    s.speed = 10
    s.start()
    task = asyncio.create_task(pipeline.session_replay_loop(s))
    try:
        for _ in range(200):
            if s.state == "STOPPED":  # second (empty) batch ends the replay
                break
            await asyncio.sleep(0.01)
        assert s.state == "STOPPED"
        assert s.raw_snapshot_queue.qsize() == 3
        assert held["acquired"] == held["released"] == 2
        assert held["now"] == 0 and held["max"] == 1   # nothing held while idle
    finally:
        s.shutdown()
        task.cancel()


# --------------------------------------------------
# P3-4: strategy profile names
# --------------------------------------------------
class TestStrategyProfiles:

    @pytest.fixture
    def reports_dir(self, tmp_path, monkeypatch):
        import app.api.strategy as strategy_api
        import app.services.reports as reports_service
        monkeypatch.setattr(reports_service, "REPORTS_DIR", tmp_path)
        monkeypatch.setattr(strategy_api, "REPORTS_DIR", tmp_path)
        return tmp_path

    @pytest.mark.parametrize("name", [
        "../evil", "..", "a/b", "a\\b", "..\\..\\x", "x" * 65, "", "with space", "name.json", "ü", 5,
    ])
    def test_traversal_and_bad_names_rejected(self, client, reports_dir, name):
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=0)
        try:
            r = client.post(f"/strategy/{sid}/profile", json={"action": "save", "name": name})
            assert r.status_code == 400
            assert r.json()["status"] == "error"
        finally:
            ctx.__exit__(None, None, None)
        assert list(reports_dir.rglob("*.json")) == []

    def test_profiles_are_per_user(self, client, reports_dir):
        s1, s2 = _sid(), _sid()
        c1, _ = _open(client, s1, user_id=111)
        c2, _ = _open(client, s2, user_id=212)
        try:
            r = client.post(f"/strategy/{s1}/profile", headers=_bearer(111),
                            json={"action": "save", "name": "my_prof-1"})
            assert r.json()["status"] == "success"
            assert (reports_dir / "users" / "111" / "profiles" / "strategy_profile_my_prof-1.json").is_file()

            r = client.post(f"/strategy/{s1}/profile", headers=_bearer(111),
                            json={"action": "load", "name": "my_prof-1"})
            assert r.json()["status"] == "success"
            r = client.post(f"/strategy/{s2}/profile", headers=_bearer(212),
                            json={"action": "load", "name": "my_prof-1"})
            assert r.json()["status"] == "error"   # user 212 has no such profile
        finally:
            c1.__exit__(None, None, None)
            c2.__exit__(None, None, None)


# --------------------------------------------------
# P3-2: per-user reports
# --------------------------------------------------
class TestReports:

    @pytest.fixture
    def reports_dir(self, tmp_path, monkeypatch):
        import app.services.reports as reports_service
        monkeypatch.setattr(reports_service, "REPORTS_DIR", tmp_path)
        header = "id,timestamp,side,price,size,type,pnl,confidence\n"
        for uid, name in ((121, "trades_s-a_20260101_000000.csv"), (222, "trades_s-b_20260101_000000.csv")):
            d = tmp_path / "users" / str(uid)
            d.mkdir(parents=True)
            (d / name).write_text(header + "1,2026-01-01T00:00:00,BUY,1,1,OPEN,0.5,0.9\n")
        (tmp_path / "trades_legacy_20250101_000000.csv").write_text(header)
        return tmp_path

    def test_listing_is_per_user(self, client, reports_dir):
        names = [r["filename"] for r in client.get("/reports", headers=_bearer(121)).json()["reports"]]
        assert names == ["trades_s-a_20260101_000000.csv"]   # not user 222's, not the legacy file

    def test_download_other_users_report_is_404(self, client, reports_dir):
        own = client.get("/reports/download/trades_s-a_20260101_000000.csv", headers=_bearer(121))
        assert own.status_code == 200 and "BUY" in own.text
        foreign = client.get("/reports/download/trades_s-b_20260101_000000.csv", headers=_bearer(121))
        assert foreign.status_code == 404
        legacy = client.get("/reports/download/trades_legacy_20250101_000000.csv", headers=_bearer(121))
        assert legacy.status_code == 404

    def test_download_rejects_bad_names(self, client, reports_dir):
        for bad in ("trades_..%5C..%5Cx.csv", "notes.csv", "trades_a.txt"):
            assert client.get(f"/reports/download/{bad}", headers=_bearer(121)).status_code in (400, 404)

    def test_stop_strategy_writes_report_in_users_folder(self, client, reports_dir):
        from app.state import strategy_manager
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=121)
        try:
            strategy = strategy_manager.get_or_create(sid)
            strategy.trades.append({"id": 1, "timestamp": "2026-01-01T00:00:00", "side": "BUY",
                                    "price": 1.0, "size": 1, "type": "OPEN", "pnl": 0.0, "confidence": 0.9})
            r = client.post(f"/strategy/{sid}/stop", headers=_bearer(121)).json()
            assert r["report"]["user_id"] == 121
            assert (reports_dir / "users" / "121" / r["report"]["filename"]).is_file()
        finally:
            ctx.__exit__(None, None, None)


# --------------------------------------------------
# P3-8 / P4-10: data endpoints serve only the caller's session
# --------------------------------------------------
SESSION_DATA_ENDPOINTS = [
    "/features", "/snapshot/latest", "/anomalies", "/anomalies/summary",
    "/anomalies/liquidity-gaps", "/anomalies/spoofing", "/anomalies/quote-stuffing", "/anomalies/layering",
    "/anomalies/momentum-ignition", "/anomalies/wash-trading", "/anomalies/iceberg-orders",
    "/trades/classification", "/trades/spreads", "/trades/vpin", "/trades/anomalies", "/lab/correlations",
]


def _processed(i, anomaly_message):
    return {
        "timestamp": f"2023-01-19T12:00:{i:02d}", "mid_price": 20000.0 + i, "obi": 0.1 * i, "vpin": 0.0,
        "spoofing_risk": 0.1, "bids": [[20000.0 + i - 0.05, 1.0]], "asks": [[20000.0 + i + 0.05, 1.0]],
        "anomalies": [{"type": "SPOOFING", "severity": "high", "message": anomaly_message, "side": "BID"}],
    }


class TestSessionScopedData:

    def test_endpoints_require_session_id(self, client):
        for url in SESSION_DATA_ENDPOINTS:
            r = client.get(url, headers=_bearer(101))
            assert r.status_code == 422, f"{url} without session_id -> {r.status_code}"

    def test_only_the_owner_reads_a_sessions_data(self, client):
        sid = _sid()
        ctx, _ = _open(client, sid, user_id=101)
        try:
            session = session_manager.sessions[sid]
            for i in range(3):
                session.data_buffer.append(_processed(i, "owner-only anomaly"))
            for url in SESSION_DATA_ENDPOINTS:
                r = client.get(f"{url}?session_id={sid}", headers=_bearer(202))
                assert r.status_code == 404, f"foreign {url} -> {r.status_code}"
                assert "owner-only" not in r.text
                assert client.get(f"{url}?session_id={sid}", headers=_bearer(101)).status_code == 200, url

            anomalies = client.get(f"/anomalies?session_id={sid}", headers=_bearer(101)).json()
            assert [a["message"] for a in anomalies] == ["owner-only anomaly"] * 3
            latest = client.get(f"/snapshot/latest?session_id={sid}", headers=_bearer(101)).json()
            assert latest["timestamp"] == "2023-01-19T12:00:02"
            lab = client.get(f"/lab/correlations?session_id={sid}", headers=_bearer(101)).json()
            assert "OBI" in lab["features"] and "OFI" not in lab["features"]
        finally:
            ctx.__exit__(None, None, None)

    def test_sessions_do_not_see_each_others_snapshots(self, client):
        sid_a, sid_b = _sid(), _sid()
        ctx_a, _ = _open(client, sid_a, user_id=101)
        ctx_b, _ = _open(client, sid_b, user_id=101)
        try:
            session_manager.sessions[sid_a].data_buffer.append(_processed(1, "from A"))
            features_b = client.get(f"/features?session_id={sid_b}", headers=_bearer(101)).json()
            assert all("from A" not in str(s) for s in features_b)
        finally:
            ctx_a.__exit__(None, None, None)
            ctx_b.__exit__(None, None, None)

    def test_alert_audit_views_are_per_user(self, client):
        from app.state import alert_audit_log
        sid_mine, sid_theirs = _sid(), _sid()
        ctx_m, _ = _open(client, sid_mine, user_id=101)
        ctx_t, _ = _open(client, sid_theirs, user_id=202)
        try:
            alert_audit_log.append({"timestamp": "t1", "type": "SPOOFING", "severity": "high",
                                    "message": "mine", "session_id": sid_mine})
            alert_audit_log.append({"timestamp": "t2", "type": "LAYERING", "severity": "high",
                                    "message": "theirs", "session_id": sid_theirs})
            history = client.get("/alerts/history?limit=1000", headers=_bearer(101)).json()
            assert {e["message"] for e in history if e["session_id"] in (sid_mine, sid_theirs)} == {"mine"}
            assert all(e["session_id"] == sid_mine for e in history)
            # Asking for another user's session by id returns nothing
            assert client.get(f"/alerts/history?session_id={sid_theirs}", headers=_bearer(101)).json() == []
            stats = client.get("/alerts/stats", headers=_bearer(101)).json()
            assert stats["alert_counts_by_type"].get("LAYERING", 0) == 0
            assert stats["alert_counts_by_type"]["SPOOFING"] >= 1
        finally:
            ctx_m.__exit__(None, None, None)
            ctx_t.__exit__(None, None, None)


def test_live_dispatcher_does_not_write_a_process_wide_buffer():
    """P4-10: raw LIVE ticks used to be appended to a shared buffer next to processed snapshots."""
    import app.state as state
    assert not hasattr(state, "data_buffer")
    assert "data_buffer" not in pipeline.__dict__
