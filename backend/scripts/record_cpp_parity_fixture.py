"""Record the C++ engine's core output for a fixed snapshot sequence (FIX_PLAN P2-5).

The result, ``backend/tests/fixtures/cpp_core_parity.json``, lets ``tests/test_engine_parity.py``
check the Python core against the C++ engine without a running C++ service. Re-record it
whenever a core formula changes in either engine:

    docker build -f cpp_engine/Dockerfile -t genesis-cpp .          # from the repo root
    docker run -d --rm --name genesis-cpp-parity -p 50151:50051 genesis-cpp
    cd backend
    python scripts/record_cpp_parity_fixture.py --port 50151 [--db-rows 200]

``--db-rows`` adds that many real rows from ``l2_orderbook`` (read-only; DB_* env vars,
defaults localhost:5433/trading_hub). Without a database only synthetic data is used.
"""
import argparse
import json
import os
import random
import sys
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.analytics.core import CORE_FIELDS, AnalyticsEngine, db_row_to_snapshot  # noqa: E402
from app.services.analytics.cpp_client import CppAnalyticsClient  # noqa: E402
from tests.synthetic_data import SyntheticDataGenerator as G  # noqa: E402

FIXTURE = BACKEND_DIR / "tests" / "fixtures" / "cpp_core_parity.json"


def synthetic_sequence(seed: int = 7):
    random.seed(seed)
    seq = []
    seq += G.generate_stress_test_sequence(150)
    for _ in range(3):
        seq += [G.generate_normal_market() for _ in range(20)]
        seq += G.generate_spoofing_scenario()
    seq.append(G.generate_liquidity_crisis())
    seq += G.generate_depth_shock_sequence()
    seq.append(G.generate_heavy_imbalance())
    seq += G.generate_flash_crash()
    seq += [G.generate_normal_market() for _ in range(30)]
    return seq


def db_sequence(n: int):
    import asyncio
    import asyncpg

    async def fetch():
        conn = await asyncpg.connect(
            host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "5433")),
            user=os.getenv("DB_USER", "postgres"), password=os.getenv("DB_PASSWORD", "postgres"),
            database=os.getenv("DB_NAME", "trading_hub"),
        )
        try:
            return await conn.fetch("SELECT * FROM l2_orderbook ORDER BY ts LIMIT $1", n)
        finally:
            await conn.close()

    rows = asyncio.run(fetch())
    out = []
    for r in rows:
        snap = db_row_to_snapshot(dict(r))
        snap["timestamp"] = snap["timestamp"].isoformat()
        out.append(snap)
    return out


def jsonable(snapshot):
    return {
        "timestamp": str(snapshot.get("timestamp")),
        "mid_price": float(snapshot["mid_price"]),
        "bids": [[float(p), float(v)] for p, v in snapshot["bids"]],
        "asks": [[float(p), float(v)] for p, v in snapshot["asks"]],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=50151)
    ap.add_argument("--db-rows", type=int, default=0)
    args = ap.parse_args()

    sequences = {"synthetic": synthetic_sequence()}
    if args.db_rows:
        sequences["l2_orderbook"] = db_sequence(args.db_rows)

    client = CppAnalyticsClient(host=args.host, port=args.port, timeout_ms=2000)
    out = {"core_fields": list(CORE_FIELDS), "sequences": {}}
    for name, seq in sequences.items():
        key = f"parity-{name}-{uuid.uuid4().hex[:8]}"
        validator = AnalyticsEngine()  # only used for prepare_snapshot (stateless)
        records = []
        for snap in seq:
            ok, prepared = validator.prepare_snapshot(snap)
            if not ok:
                continue  # the backend never sends invalid snapshots to C++
            prepared = jsonable(prepared)
            cpp = client.process_snapshot(prepared, session_id=key)
            records.append({
                "snapshot": prepared,
                "cpp": {k: cpp[k] for k in CORE_FIELDS},
                "cpp_anomalies": sorted({(a["type"], a["severity"]) for a in cpp["anomalies"]}),
            })
        client.release_session(key)
        out["sequences"][name] = records
        print(f"{name}: {len(records)} snapshots")
    client.close()

    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(out, separators=(",", ":")))
    print(f"wrote {FIXTURE}")


if __name__ == "__main__":
    main()
