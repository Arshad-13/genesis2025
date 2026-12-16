"""ConnectionManager: several sockets per session, exact-socket disconnect (FIX_PLAN P4-1)."""
import asyncio
import time
import uuid
from collections import deque

from fastapi.testclient import TestClient

from app.services.connections import ConnectionManager


class FakeMetrics:
    def __init__(self):
        self.sends = 0
        self.errors = []
        self.drops = []

    def record_websocket_send(self):
        self.sends += 1

    def record_error(self, kind):
        self.errors.append(kind)

    def record_drop(self, kind):
        self.drops.append(kind)


class FakeSocket:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []
        self.accepted = False

    async def accept(self):
        self.accepted = True

    async def send_json(self, message):
        if self.fail:
            raise RuntimeError("socket closed")
        self.sent.append(message)


class FakeInference:
    def __init__(self):
        self.cleaned = []

    def cleanup_session(self, sid):
        self.cleaned.append(sid)


def run(coro):
    return asyncio.run(coro)


def test_late_disconnect_of_old_socket_keeps_new_socket():
    """Old page's late disconnect must not remove the page that replaced it."""
    inference = FakeInference()
    mgr = ConnectionManager(FakeMetrics(), inference)
    old, new = FakeSocket(), FakeSocket()

    async def scenario():
        await mgr.connect(old, "s1")
        await mgr.connect(new, "s1")   # replacement connects first...
        mgr.disconnect(old)            # ...then the old page's disconnect arrives
        return await mgr.send_to_session("s1", {"type": "snapshot"})

    assert run(scenario()) is True
    assert new.sent == [{"type": "snapshot"}]
    assert mgr.active_connections == {"s1": {new}}
    assert inference.cleaned == []     # socket close never resets the model window


def test_send_reaches_every_socket_of_the_session_only():
    mgr = ConnectionManager(FakeMetrics())
    a, b, other = FakeSocket(), FakeSocket(), FakeSocket()

    async def scenario():
        await mgr.connect(a, "s1")
        await mgr.connect(b, "s1")
        await mgr.connect(other, "s2")
        await mgr.send_to_session("s1", {"n": 1})

    run(scenario())
    assert a.sent == [{"n": 1}] and b.sent == [{"n": 1}]
    assert other.sent == []
    assert len(mgr.active_connections) == 2      # sessions with an open socket
    assert mgr.connection_count() == 3           # open sockets


def test_last_disconnect_removes_session_and_double_disconnect_is_safe():
    mgr = ConnectionManager(FakeMetrics())
    ws = FakeSocket()
    run(mgr.connect(ws, "s1"))
    mgr.disconnect(ws)
    mgr.disconnect(ws)                 # second call: no error
    mgr.disconnect(FakeSocket())       # unknown socket: no error
    assert mgr.active_connections == {}
    assert mgr.connection_count() == 0
    assert run(mgr.send_to_session("s1", {"n": 1})) is False


def test_failed_socket_is_dropped_others_still_served():
    metrics = FakeMetrics()
    mgr = ConnectionManager(metrics)
    broken, good = FakeSocket(fail=True), FakeSocket()

    async def scenario():
        await mgr.connect(broken, "s1")
        await mgr.connect(good, "s1")
        return await mgr.send_to_session("s1", {"n": 1})

    assert run(scenario()) is True
    assert good.sent == [{"n": 1}]
    assert mgr.active_connections == {"s1": {good}}
    # A dead client is a drop, not a processing error (FIX_PLAN P4-21)
    assert metrics.drops == ["websocket_send_failed"] and metrics.errors == []


def test_broadcast_reaches_all_sockets():
    mgr = ConnectionManager(FakeMetrics())
    socks = [FakeSocket(), FakeSocket(), FakeSocket(fail=True)]

    async def scenario():
        await mgr.connect(socks[0], "s1")
        await mgr.connect(socks[1], "s1")
        await mgr.connect(socks[2], "s2")
        await mgr.broadcast({"b": 1})

    run(scenario())
    assert socks[0].sent == [{"b": 1}] and socks[1].sent == [{"b": 1}]
    assert "s2" not in mgr.active_connections


def _wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_two_tabs_on_one_session_through_the_endpoint():
    """End to end: closing one of two tabs keeps the other tab and the model window."""
    from app.main import app
    from app.state import inference_engine, manager

    sid = f"tabs-{uuid.uuid4()}"
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws/{sid}") as tab2:
            tab2.receive_json()
            with client.websocket_connect(f"/ws/{sid}") as tab1:
                tab1.receive_json()
                assert _wait_for(lambda: len(manager.active_connections.get(sid, ())) == 2)
                if hasattr(inference_engine, "session_buffers"):
                    inference_engine.session_buffers[sid] = deque([0] * 50, maxlen=100)
            # tab1 closed
            assert _wait_for(lambda: len(manager.active_connections.get(sid, ())) == 1)
            if hasattr(inference_engine, "session_buffers"):
                assert len(inference_engine.session_buffers[sid]) == 50
        assert _wait_for(lambda: sid not in manager.active_connections)
    if hasattr(inference_engine, "session_buffers"):
        inference_engine.cleanup_session(sid)
