"""C++ / Python engine parity (FIX_PLAN P2-5, P2-6).

Both engines must compute the same core features (``CORE_FIELDS``) from the same snapshot
sequence. Two checks:

* ``test_python_core_matches_recorded_cpp`` always runs. It replays the inputs stored in
  ``tests/fixtures/cpp_core_parity.json`` through the Python core and compares the result
  with the C++ output recorded in the same file (``scripts/record_cpp_parity_fixture.py``).
* ``test_python_core_matches_live_cpp`` runs only when a C++ engine is reachable at
  ``CPP_PARITY_ADDR`` (``host:port``); it is skipped otherwise.
"""
import json
import math
import os
import uuid
from pathlib import Path

import pytest

from app.services.analytics.core import CORE_FIELDS, AnalyticsEngine

FIXTURE = Path(__file__).parent / "fixtures" / "cpp_core_parity.json"
NUMERIC_FIELDS = [f for f in CORE_FIELDS if f != "spoofing"]


def _close(a, b):
    return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-9)


def _compare(py_core, cpp_core, where):
    mismatches = [
        f"{f}: py={py_core[f]!r} cpp={cpp_core[f]!r}"
        for f in NUMERIC_FIELDS
        if not _close(py_core[f], cpp_core[f])
    ]
    py_sp, cpp_sp = py_core["spoofing"], cpp_core["spoofing"]
    if (py_sp is None) != (cpp_sp is None):
        mismatches.append(f"spoofing: py={py_sp!r} cpp={cpp_sp!r}")
    elif py_sp is not None:
        if py_sp["side"] != cpp_sp["side"] or not _close(py_sp["volume_ratio"], cpp_sp["volume_ratio"]) \
                or not _close(py_sp["price_level"], cpp_sp["price_level"]):
            mismatches.append(f"spoofing: py={py_sp!r} cpp={cpp_sp!r}")
    assert not mismatches, f"{where}: " + "; ".join(mismatches)


def _load_fixture():
    return json.loads(FIXTURE.read_text())


def test_fixture_covers_every_core_field():
    data = _load_fixture()
    assert set(data["core_fields"]) == set(CORE_FIELDS), (
        "CORE_FIELDS changed: re-record tests/fixtures/cpp_core_parity.json "
        "with scripts/record_cpp_parity_fixture.py"
    )
    assert sum(len(v) for v in data["sequences"].values()) > 200


@pytest.mark.parametrize("sequence", ["synthetic", "l2_orderbook"])
def test_python_core_matches_recorded_cpp(sequence):
    data = _load_fixture()
    if sequence not in data["sequences"]:
        pytest.skip(f"fixture has no {sequence} sequence")
    engine = AnalyticsEngine()
    spoof_events = 0
    for i, rec in enumerate(data["sequences"][sequence]):
        ok, prepared = engine.prepare_snapshot(rec["snapshot"])
        assert ok, f"{sequence}[{i}] no longer passes validation"
        py_core = engine._compute_core(prepared)
        _compare(py_core, rec["cpp"], f"{sequence}[{i}]")
        spoof_events += py_core["spoofing"] is not None
    if sequence == "synthetic":
        assert spoof_events > 0, "the synthetic sequence should exercise the spoofing rule"


def test_enrich_on_cpp_core_has_same_schema_as_python_path():
    """Whichever engine computes the core, the snapshot carries the same fields."""
    data = _load_fixture()
    records = data["sequences"]["synthetic"][:80]
    py_engine, hybrid_engine = AnalyticsEngine(), AnalyticsEngine()
    for rec in records:
        py_out = py_engine.process_snapshot(rec["snapshot"])
        ok, prepared = hybrid_engine.prepare_snapshot(rec["snapshot"])
        assert ok
        hy_out = hybrid_engine.enrich(prepared, rec["cpp"])
        assert set(py_out) == set(hy_out)
        for f in ("spread", "ofi", "obi", "microprice", "divergence", "directional_prob",
                  "gap_count", "gap_severity_score", "spoofing_risk", "regime_rule"):
            assert py_out[f] == pytest.approx(hy_out[f], rel=1e-6, abs=1e-9) if not isinstance(py_out[f], str) \
                else py_out[f] == hy_out[f], f
        assert {a["type"] for a in py_out["anomalies"]} == {a["type"] for a in hy_out["anomalies"]}


def test_recorded_cpp_anomalies_match_python_rules():
    """C++ emits only the anomalies the core decides; check them against the Python core values."""
    data = _load_fixture()
    for rec in data["sequences"]["synthetic"]:
        c = rec["cpp"]
        types = {t for t, _ in rec["cpp_anomalies"]}
        assert ("LIQUIDITY_GAP" in types) == (c["gap_count"] > 0)
        assert ("HEAVY_IMBALANCE" in types) == (abs(c["obi"]) > 0.5)
        assert ("SPOOFING" in types) == (c["spoofing"] is not None)
        assert ("SPREAD_SHOCK" in types) == (c["spread"] > 3 * c["prev_avg_spread"] > 0)
        assert all(sev in ("low", "medium", "high", "critical") for _, sev in rec["cpp_anomalies"])


def test_cpp_defaults_on_empty_book_recorded():
    """P2-6: the C++ default OBI is 0.0 (it was 20.0). Checked live when available."""
    addr = os.getenv("CPP_PARITY_ADDR")
    if not addr:
        pytest.skip("set CPP_PARITY_ADDR=host:port to run against a live C++ engine")
    from app.services.analytics.cpp_client import CppAnalyticsClient
    host, port = addr.rsplit(":", 1)
    client = CppAnalyticsClient(host=host, port=int(port), timeout_ms=2000)
    key = f"empty-{uuid.uuid4().hex[:6]}"
    try:
        out = client.process_snapshot({"timestamp": "t", "bids": [], "asks": [], "mid_price": 100.0},
                                      session_id=key)
        assert out["obi"] == 0.0
        assert out["spoofing_risk"] == 0.0
    finally:
        client.release_session(key)
        client.close()


def test_python_core_matches_live_cpp():
    addr = os.getenv("CPP_PARITY_ADDR")
    if not addr:
        pytest.skip("set CPP_PARITY_ADDR=host:port to run against a live C++ engine")
    from app.services.analytics.cpp_client import CppAnalyticsClient
    host, port = addr.rsplit(":", 1)
    client = CppAnalyticsClient(host=host, port=int(port), timeout_ms=2000)
    data = _load_fixture()
    try:
        for name, records in data["sequences"].items():
            key = f"parity-test-{uuid.uuid4().hex[:8]}"
            engine = AnalyticsEngine()
            for i, rec in enumerate(records):
                ok, prepared = engine.prepare_snapshot(rec["snapshot"])
                py_core = engine._compute_core(prepared)
                cpp_core = client.process_snapshot(prepared, session_id=key)
                _compare(py_core, cpp_core, f"live {name}[{i}]")
            assert client.release_session(key) is True

        # Per-session state: interleaving two sessions must equal running each alone.
        seq = data["sequences"]["synthetic"][:60]
        a, b = f"iso-a-{uuid.uuid4().hex[:6]}", f"iso-b-{uuid.uuid4().hex[:6]}"
        solo = [client.process_snapshot(r["snapshot"], session_id=a)["ofi"] for r in seq]
        client.release_session(a)
        mixed = []
        for r in seq:
            mixed.append(client.process_snapshot(r["snapshot"], session_id=a)["ofi"])
            client.process_snapshot(seq[-1]["snapshot"], session_id=b)  # unrelated stream
        assert solo == mixed
        client.release_session(a)
        client.release_session(b)
    finally:
        client.close()


def test_hybrid_processor_matches_python_processor_live():
    """End to end: SnapshotProcessor on the real C++ engine vs on the Python engine."""
    addr = os.getenv("CPP_PARITY_ADDR")
    if not addr:
        pytest.skip("set CPP_PARITY_ADDR=host:port to run against a live C++ engine")
    from app.services.analytics.cpp_client import CppAnalyticsClient
    from app.services.analytics.processor import SnapshotProcessor

    class _Runtime:
        def __init__(self, mode, client):
            self.engine_mode, self.cpp_client = mode, client

    host, port = addr.rsplit(":", 1)
    client = CppAnalyticsClient(host=host, port=int(port), timeout_ms=2000)
    hybrid = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime("cpp", client), session_id="hy")
    try:
        python = SnapshotProcessor(AnalyticsEngine(), runtime=_Runtime("python", None))
        for rec in _load_fixture()["sequences"]["l2_orderbook"]:
            h, _, h_engine = hybrid.process(rec["snapshot"])
            p, _, _ = python.process(rec["snapshot"])
            assert h_engine == "cpp"
            assert set(h) == set(p)
            for f in ("spread", "ofi", "obi", "microprice", "divergence", "directional_prob",
                      "gap_count", "gap_severity_score", "spoofing_risk", "volume_volatility",
                      "regime_rule", "vpin", "garch_volatility"):
                if isinstance(p[f], str):
                    assert h[f] == p[f], f
                else:
                    assert h[f] == pytest.approx(p[f], rel=1e-9, abs=1e-12), f
    finally:
        hybrid.release()
        client.close()
