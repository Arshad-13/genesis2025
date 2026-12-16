"""Record or compare the Python analytics engine's outputs on replay rows (FIX_PLAN P2-12).

Optimisations must not change what the engine computes. This runs AnalyticsEngine.process_snapshot over
real rows with a deterministic clock: every datetime.now()/time.time() inside the engine reads a fake clock
that advances 0.25 s per snapshot (about the dataset's rate), and the background KMeans retrain runs
synchronously. Wall-clock speed then can't change the output (rate-based detectors read the clock).

    python scripts/benchmark/engine_golden.py record  ref.pkl  [--start 3300000 --rows 6000]
    python scripts/benchmark/engine_golden.py compare ref.pkl  [--start 3300000 --rows 6000]
    python scripts/benchmark/engine_golden.py time             [--start 3300000 --rows 6000]   # real clock, ms/snapshot

compare exits 1 on any difference: numbers must match to rel 1e-9 (abs 1e-12), everything else exactly.
"""
import argparse
import math
import os
import pickle
import sys
import time as _real_time
from datetime import datetime as _real_datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DATABASE_URL", "")

import pandas as pd  # noqa: E402

from app.services.analytics import core  # noqa: E402

DATASET = os.getenv("GENESIS_DATASET", str(BACKEND.parent / "data" / "l2_clean.csv"))
SKIP_KEYS = {"processing_time_ms"}


class _Clock:
    t = _real_datetime(2023, 1, 19, 12, 0, 0)


class _FakeDatetime(_real_datetime):
    @classmethod
    def now(cls, tz=None):
        return _Clock.t

    @classmethod
    def utcnow(cls):
        return _Clock.t


class _FakeTime:
    @staticmethod
    def time():
        return _Clock.t.timestamp()

    perf_counter = staticmethod(_real_time.perf_counter)
    sleep = staticmethod(_real_time.sleep)


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


def load(start, rows):
    df = pd.read_csv(DATASET, skiprows=range(1, start + 1), nrows=rows)
    out = []
    for d in df.to_dict("records"):
        bids = [[d[f"bid_price_{i}"], d[f"bid_volume_{i}"]] for i in range(1, 11)]
        asks = [[d[f"ask_price_{i}"], d[f"ask_volume_{i}"]] for i in range(1, 11)]
        out.append({"timestamp": str(d["ts"]), "bids": bids, "asks": asks, "mid_price": (bids[0][0] + asks[0][0]) / 2})
    return out


def run_deterministic(snaps):
    core.datetime, core.time = _FakeDatetime, _FakeTime
    core.threading.Thread = _SyncThread
    _Clock.t = _real_datetime(2023, 1, 19, 12, 0, 0)
    eng = core.AnalyticsEngine(session_id="golden")
    outs = []
    for s in snaps:
        _Clock.t += timedelta(milliseconds=250)
        r = eng.process_snapshot({k: (list(map(list, v)) if k in ("bids", "asks") else v) for k, v in s.items()})
        outs.append({k: v for k, v in (r or {}).items() if k not in SKIP_KEYS})
    return outs


def diff(a, b, path, problems):
    if len(problems) > 20:
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b), key=str):
            if k in SKIP_KEYS:
                continue
            if k not in a or k not in b:
                problems.append(f"{path}.{k}: missing on one side")
            else:
                diff(a[k], b[k], f"{path}.{k}", problems)
    elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            problems.append(f"{path}: length {len(a)} vs {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", problems)
    elif isinstance(a, bool) or isinstance(b, bool) or not all(isinstance(v, (int, float)) for v in (a, b)):
        if a != b:
            problems.append(f"{path}: {a!r} vs {b!r}")
    else:
        fa, fb = float(a), float(b)
        if math.isnan(fa) and math.isnan(fb):
            return
        if not math.isclose(fa, fb, rel_tol=1e-9, abs_tol=1e-12):
            problems.append(f"{path}: {a!r} vs {b!r}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["record", "compare", "time"])
    ap.add_argument("ref", nargs="?")
    ap.add_argument("--start", type=int, default=3_300_000)
    ap.add_argument("--rows", type=int, default=6000)
    args = ap.parse_args()
    snaps = load(args.start, args.rows)

    if args.mode == "time":
        eng = core.AnalyticsEngine(session_id="timing")
        warm = 3300  # fill the 3,000-return history and fit KMeans first
        ts = []
        for i, s in enumerate(snaps):
            t0 = _real_time.perf_counter()
            eng.process_snapshot(dict(s))
            if i >= warm:
                ts.append((_real_time.perf_counter() - t0) * 1000)
        ts.sort()
        print(f"process_snapshot: n={len(ts)} mean {sum(ts) / len(ts):.4f} ms  p50 {ts[len(ts) // 2]:.4f}  "
              f"p95 {ts[int(.95 * len(ts))]:.4f}  p99 {ts[int(.99 * len(ts))]:.4f}")
        return

    outs = run_deterministic(snaps)
    if args.mode == "record":
        with open(args.ref, "wb") as f:
            pickle.dump(outs, f)
        print(f"recorded {len(outs)} outputs -> {args.ref}")
        return
    with open(args.ref, "rb") as f:
        ref = pickle.load(f)
    problems = []
    diff(ref, outs, "out", problems)
    if problems:
        print(f"DIFFERENT ({len(problems)}+ differences):")
        for p in problems[:20]:
            print("  " + p)
        sys.exit(1)
    print(f"IDENTICAL: {len(outs)} snapshots match the reference")


if __name__ == "__main__":
    main()
