"""Per-session analytics state (FIX_PLAN P2-3, P2-4) and off-loop processing (P4-2)."""
import asyncio
import random
import threading
import time

import pytest

from app.services.analytics.core import AlertAuditLog, AnalyticsEngine
from app.services.analytics.processor import SnapshotProcessor
from app.services.sessions import UserSession
from tests.synthetic_data import SyntheticDataGenerator as G

FEATURES = ("ofi", "obi", "spoofing_risk", "volume_volatility", "regime_rule", "gap_count")


def _stream(seed, n=60):
    random.seed(seed)
    return G.generate_stress_test_sequence(n)


def _run(processor, snaps):
    return [{k: processor.process(s)[0].get(k) for k in FEATURES} for s in snaps]


class _Runtime:
    def __init__(self, mode="python", client=None):
        self.engine_mode = mode
        self.cpp_client = client


def test_interleaved_sessions_match_isolated_runs():
    a_snaps, b_snaps = _stream(1), _stream(2)
    solo_a = _run(SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime()), a_snaps)

    pa = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime(), session_id="a")
    pb = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime(), session_id="b")
    mixed_a = []
    for sa, sb in zip(a_snaps, b_snaps):
        mixed_a.append({k: pa.process(sa)[0].get(k) for k in FEATURES})
        pb.process(sb)
    assert mixed_a == solo_a


def test_shared_engine_would_mix_sessions():
    """Documents the old bug: one engine fed two streams gives different OFI than per-stream."""
    a_snaps, b_snaps = _stream(1), _stream(2)
    solo_a = [r["ofi"] for r in _run(SnapshotProcessor(AnalyticsEngine()), a_snaps)]
    shared = SnapshotProcessor(AnalyticsEngine())
    mixed = []
    for sa, sb in zip(a_snaps, b_snaps):
        mixed.append(shared.process(sa)[0]["ofi"])
        shared.process(sb)
    assert mixed != solo_a


def test_live_fan_out_each_session_sees_snapshot_once():
    """LIVE pushes the same dict to every session. Each session's OFI must equal a solo run
    (it used to come out ~0 because the shared engine saw each snapshot N times)."""
    snaps = _stream(3)
    solo = [r["ofi"] for r in _run(SnapshotProcessor(AnalyticsEngine()), snaps)]
    sessions = [SnapshotProcessor(AnalyticsEngine(), session_id=f"s{i}") for i in range(3)]
    per_session = [[] for _ in sessions]
    for snap in snaps:
        before = {k: v for k, v in snap.items()}
        for i, p in enumerate(sessions):
            per_session[i].append(p.process(snap)[0]["ofi"])
        assert snap == before, "the shared live snapshot must not be mutated"
    for ofis in per_session:
        assert ofis == solo
    assert any(abs(x) > 0 for x in solo)


class _FakeCpp:
    """Stands in for CppAnalyticsClient: runs the Python core with per-key state."""
    def __init__(self, fail=False):
        self.engines = {}
        self.fail = fail
        self.released = []
        self.calls = 0

    def process_snapshot(self, snapshot, session_id=""):
        self.calls += 1
        if self.fail:
            raise RuntimeError("cpp down")
        eng = self.engines.setdefault(session_id, AnalyticsEngine())
        return eng._compute_core(dict(snapshot))

    def release_session(self, session_id):
        self.released.append(session_id)
        return self.engines.pop(session_id, None) is not None


def test_cpp_path_uses_session_key_and_matches_python_schema():
    snaps = _stream(4, 40)
    fake = _FakeCpp()
    hybrid = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime("cpp", fake), session_id="sess")
    python = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime("python"))
    for s in snaps:
        h, _, h_engine = hybrid.process(s)
        p, _, p_engine = python.process(s)
        assert (h_engine, p_engine) == ("cpp", "python")
        assert set(h) == set(p)
        for k in FEATURES:
            assert h[k] == p[k]
    assert list(fake.engines) == [hybrid.session_key]
    assert hybrid.session_key.startswith("sess:")

    hybrid.release()
    assert fake.released == [hybrid.session_key] and not fake.engines


def test_cpp_failures_fall_back_then_switch_process_to_python():
    fake = _FakeCpp(fail=True)
    runtime = _Runtime("cpp", fake)
    p = SnapshotProcessor(AnalyticsEngine(), runtime=runtime, max_failures=3)
    engines = [p.process(s)[2] for s in _stream(5, 5)]
    assert engines[:3] == ["python_fallback"] * 3
    assert runtime.engine_mode == "python"
    assert engines[3:] == ["python", "python"]
    assert fake.calls == 3
    # /engine/switch/cpp re-enables C++; the session's counter was reset, so it retries
    fake.fail = False
    runtime.engine_mode = "cpp"
    assert p.process(_stream(6, 1)[0])[2] == "cpp"


def test_release_without_cpp_use_is_noop():
    fake = _FakeCpp()
    p = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime("python", fake))
    p.process(_stream(7, 1)[0])
    p.release()
    assert fake.released == []


def test_audit_log_is_process_wide_and_filterable():
    log = AlertAuditLog()
    crisis = G.generate_liquidity_crisis()
    for sid in ("alpha", "beta"):
        AnalyticsEngine(audit_log=log, session_id=sid).process_snapshot(crisis)
    sids = {e["session_id"] for e in log.get_history(100)}
    assert sids == {"alpha", "beta"}
    assert all(e["session_id"] == "alpha" for e in log.get_history(100, session_id="alpha"))
    stats = log.get_stats()
    assert stats["sessions"] == 2 and stats["total_alerts_logged"] == len(log.get_history(1000))
    assert log.get_history(0) == []


# ---------------------------------------------------------------------------
# Worker: off the event loop, in order, releases state on exit (P4-2, P2-3)
# ---------------------------------------------------------------------------

class _NoModel:
    def predict(self, session_id, snapshot):
        return None


def test_worker_runs_off_loop_in_order_and_releases(monkeypatch):
    from app.services import pipeline

    monkeypatch.setattr(pipeline, "inference_engine", _NoModel())

    session = UserSession("worker-test")
    threads = []
    original = SnapshotProcessor.process

    def slow_process(self, snapshot):
        threads.append(threading.current_thread().name)
        time.sleep(0.05)  # a blocking call; must not stall the loop
        return original(self, snapshot)

    monkeypatch.setattr(SnapshotProcessor, "process", slow_process)
    snaps = _stream(8, 8)
    for i, s in enumerate(snaps):
        s["seq"] = i
        session.raw_snapshot_queue.put(s)

    async def main():
        ticks = 0
        worker = asyncio.create_task(pipeline.session_analytics_worker_async(session))

        async def ticker():
            nonlocal ticks
            while not worker.done():
                ticks += 1
                await asyncio.sleep(0.005)

        tick_task = asyncio.create_task(ticker())
        deadline = time.time() + 10
        while session.processed_snapshot_queue.qsize() < len(snaps) and time.time() < deadline:
            await asyncio.sleep(0.01)
        assert session.analytics is not None
        session.shutdown()
        await asyncio.wait_for(worker, 5)
        await tick_task
        return ticks

    ticks = asyncio.run(main())
    out = [session.processed_snapshot_queue.get_nowait()[0] for _ in range(len(snaps))]
    assert [o["seq"] for o in out] == list(range(len(snaps)))     # per-session order kept
    assert all(name.startswith("analytics") for name in threads)  # ran in the executor
    assert ticks > len(snaps) * 3                                 # the loop kept running meanwhile
    assert session.analytics is None                              # released on exit


def test_reset_drops_in_flight_result_and_starts_fresh(monkeypatch):
    """reset_session_analytics (mode switch): a snapshot in flight is not published and the
    next snapshot runs on a new engine."""
    from app.services import pipeline

    monkeypatch.setattr(pipeline, "inference_engine", _NoModel())
    session = UserSession("reset-test")
    started, release_gate = threading.Event(), threading.Event()
    seen_processors = []
    original = SnapshotProcessor.process

    def gated_process(self, snapshot):
        seen_processors.append(self)
        if snapshot.get("seq") == 0:
            started.set()
            release_gate.wait(5)  # hold the first snapshot in flight
        return original(self, snapshot)

    monkeypatch.setattr(SnapshotProcessor, "process", gated_process)
    snaps = _stream(9, 3)
    for i, s in enumerate(snaps):
        s["seq"] = i

    async def main():
        worker = asyncio.create_task(pipeline.session_analytics_worker_async(session))
        session.raw_snapshot_queue.put(snaps[0])
        await asyncio.to_thread(started.wait, 5)
        old = session.analytics
        pipeline.reset_session_analytics(session)      # mode switch while seq 0 is in flight
        assert session.analytics is None
        release_gate.set()
        session.raw_snapshot_queue.put(snaps[1])
        session.raw_snapshot_queue.put(snaps[2])
        deadline = time.time() + 10
        while session.processed_snapshot_queue.qsize() < 2 and time.time() < deadline:
            await asyncio.sleep(0.01)
        session.shutdown()
        await asyncio.wait_for(worker, 5)
        return old

    old = asyncio.run(main())
    out = [session.processed_snapshot_queue.get_nowait()[0]["seq"] for _ in range(session.processed_snapshot_queue.qsize())]
    assert out == [1, 2]                         # the in-flight seq 0 was dropped
    assert seen_processors[0] is old
    assert all(p is not old for p in seen_processors[1:])  # fresh engine after the reset
    assert session.analytics_generation >= 2     # reset + release on worker exit
