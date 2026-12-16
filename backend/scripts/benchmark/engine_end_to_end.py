"""P2-10: end-to-end per-snapshot cost through SnapshotProcessor, C++ path vs Python path, on real replay rows.
Also splits each path into its parts: Python core, Python extended, C++ gRPC core.
Run inside the backend container, with the C++ service up (USE_CPP_ENGINE=true docker compose --profile cpp up -d):
    docker cp backend/scripts/benchmark/engine_end_to_end.py genesis-backend:/tmp/
    docker exec genesis-backend python /tmp/engine_end_to_end.py /data/l2_clean.csv 3300000 3000
"""
import os
import statistics as st
import sys
import time

sys.path.insert(0, "/app")
import pandas as pd  # noqa: E402
from app.config import CPP_ENGINE_HOST, CPP_ENGINE_PORT  # noqa: E402
from app.services.analytics.core import AnalyticsEngine  # noqa: E402
from app.services.analytics.cpp_client import CppAnalyticsClient  # noqa: E402
from app.services.analytics.processor import SnapshotProcessor  # noqa: E402

csv, start, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
df = pd.read_csv(csv, skiprows=range(1, start + 1), nrows=n)
snaps = []
for d in df.to_dict("records"):
    bids = [[d[f"bid_price_{i}"], d[f"bid_volume_{i}"]] for i in range(1, 11)]
    asks = [[d[f"ask_price_{i}"], d[f"ask_volume_{i}"]] for i in range(1, 11)]
    snaps.append({"timestamp": str(d["ts"]), "bids": bids, "asks": asks, "mid_price": (bids[0][0] + asks[0][0]) / 2})

client = CppAnalyticsClient(host=CPP_ENGINE_HOST, port=CPP_ENGINE_PORT)
WARM = 300  # KMeans / GARCH / detector histories fill up first


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def summary(name, xs):
    xs = xs[WARM:]
    print(f"{name:34} mean {st.mean(xs):7.3f}  p50 {pct(xs, .5):7.3f}  p95 {pct(xs, .95):7.3f}  p99 {pct(xs, .99):7.3f} ms")
    return st.mean(xs)


# End to end, as the pipeline calls it
for label, cpp in (("python path (SnapshotProcessor)", None), ("cpp path (SnapshotProcessor)", client)):
    proc = SnapshotProcessor(AnalyticsEngine(session_id="bench"), cpp_client=cpp, session_id="bench")
    ts, used = [], set()
    for s in snaps:
        t0 = time.perf_counter()
        _, _, eng = proc.process(s)
        ts.append((time.perf_counter() - t0) * 1000)
        used.add(eng)
    proc.release()
    summary(f"{label} [{','.join(sorted(used))}]", ts)

# Parts of each path
eng = AnalyticsEngine(session_id="parts")
core_t, ext_t, grpc_t = [], [], []
key = "bench-parts"
for s in snaps:
    ok, prep = eng.prepare_snapshot(s)
    if not ok:
        continue
    snap = dict(prep)
    t0 = time.perf_counter()
    core = eng._compute_core(snap)
    t1 = time.perf_counter()
    eng._compute_extended(snap, core)
    t2 = time.perf_counter()
    client.process_snapshot(prep, session_id=key)
    t3 = time.perf_counter()
    core_t.append((t1 - t0) * 1000)
    ext_t.append((t2 - t1) * 1000)
    grpc_t.append((t3 - t2) * 1000)
client.release_session(key)
print()
c = summary("  python core (what C++ replaces)", core_t)
e = summary("  python extended (runs either way)", ext_t)
g = summary("  C++ core via gRPC round trip", grpc_t)
print(f"\nshare of the Python path that C++ can replace: {100 * c / (c + e):.0f}%")
print(f"C++ round trip vs the Python core it replaces: {g / c:.2f}x the time")
print(f"cpus: {os.cpu_count()}")
