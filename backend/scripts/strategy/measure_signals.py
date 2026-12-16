"""Measure the signals the paper-trading strategies read, on a slice of the replay CSV (FIX_PLAN P6-2).

Replays rows through the Python AnalyticsEngine and the served DeepLOB, writes one row per snapshot
(book top, ofi, obi, vpin, spoofing_risk, model probabilities) and prints their quantiles. Use the
output with backtest.py, and to re-derive the defaults in app/services/strategy.py.

    python scripts/strategy/measure_signals.py --start 3300000 --rows 30000 --out signals.csv

About 10 ms per row on CPU. Rows after ~3,109,000 are outside the served model's training block.
"""
import argparse
import os
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
os.environ.setdefault("DATABASE_URL", "")
sys.path.insert(0, str(BACKEND))

import pandas as pd  # noqa: E402

from app.services.analytics.core import AnalyticsEngine  # noqa: E402
from app.services.inference import ModelInference  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default=str(BACKEND.parent / "data" / "l2_clean.csv"))
    ap.add_argument("--start", type=int, default=3300000, help="first data row (0-based)")
    ap.add_argument("--rows", type=int, default=30000)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    df = pd.read_csv(args.csv, skiprows=range(1, args.start + 1), nrows=args.rows)
    engine = AnalyticsEngine(session_id="measure")
    model = ModelInference()
    model.min_inference_interval = 0.0  # predict on every snapshot, as a replay at 1x would

    out, t0 = [], time.time()
    for r in df.itertuples(index=False):
        d = r._asdict()
        bids = [[d[f"bid_price_{i}"], d[f"bid_volume_{i}"]] for i in range(1, 11)]
        asks = [[d[f"ask_price_{i}"], d[f"ask_volume_{i}"]] for i in range(1, 11)]
        snap = {"timestamp": str(d["ts"]), "symbol": "BTCUSDT", "bids": bids, "asks": asks,
                "mid_price": (bids[0][0] + asks[0][0]) / 2}
        p = engine.process_snapshot(dict(snap))
        if p is None:
            continue
        pred = model.predict("measure", snap)
        out.append({
            "ts": d["ts"], "bid": bids[0][0], "ask": asks[0][0], "bid_vol": bids[0][1], "ask_vol": asks[0][1],
            "ofi": p.get("ofi"), "obi": p.get("obi"), "vpin": p.get("vpin"), "spoofing_risk": p.get("spoofing_risk"),
            "p_up": pred["up"] if pred else None, "p_neutral": pred["neutral"] if pred else None,
            "p_down": pred["down"] if pred else None,
        })
    sig = pd.DataFrame(out)
    sig.to_csv(args.out, index=False)
    print(f"{len(sig)} snapshots ({sig.ts.iloc[0]} -> {sig.ts.iloc[-1]}) in {time.time() - t0:.0f}s -> {args.out}")
    cols = ["ofi", "obi", "vpin", "spoofing_risk", "p_up", "p_neutral", "p_down"]
    print(sig[cols].quantile([.01, .05, .5, .9, .95, .98, .99, .999]).round(4).to_string())


if __name__ == "__main__":
    main()
