"""Run the paper-trading PortfolioEngine over signals from measure_signals.py (FIX_PLAN P6-1/P6-2).

    python scripts/strategy/backtest.py signals.csv
    python scripts/strategy/backtest.py signals.csv --module old_strategy.py   # compare another version

Prints entries, round trips, realized PnL and win rate per strategy. The circuit breaker is disabled
so each strategy runs the whole slice. PnL is net of the strategies' maker/taker fees (FIX_PLAN P6-3);
pass --no-fees for gross. No slippage.
"""
import argparse
import importlib.util
import logging
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
os.environ.setdefault("DATABASE_URL", "")
sys.path.insert(0, str(BACKEND))

import pandas as pd  # noqa: E402


def load_module(path):
    if path is None:
        from app.services import strategy
        return strategy
    spec = importlib.util.spec_from_file_location("strategy_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("signals")
    ap.add_argument("--module", help="path to a strategy.py to test instead of app.services.strategy")
    ap.add_argument("--no-fees", action="store_true", help="set maker and taker fees to 0")
    args = ap.parse_args()

    mod = load_module(args.module)
    logging.disable(logging.CRITICAL)
    d = pd.read_csv(args.signals)
    engine = mod.PortfolioEngine()
    engine.max_drawdown = float("-inf")
    if args.no_fees:
        for s in engine.strategies.values():
            s.config.update(maker_fee_pct=0.0, taker_fee_pct=0.0)
    engine.start()
    for r in d.itertuples(index=False):
        if pd.isna(r.p_up):
            continue  # the pipeline runs strategies only when the model returned a prediction
        pred = {"up": r.p_up, "neutral": r.p_neutral, "down": r.p_down}
        snap = {"timestamp": str(r.ts).replace(" ", "T"), "bids": [[r.bid, r.bid_vol]], "asks": [[r.ask, r.ask_vol]],
                "mid_price": (r.bid + r.ask) / 2, "ofi": r.ofi, "obi": r.obi, "vpin": r.vpin,
                "spoofing_risk": r.spoofing_risk}
        engine.process_signal(pred, snap)

    print(f"{d.ts.iloc[0]} -> {d.ts.iloc[-1]}  ({args.module or 'app.services.strategy'})")
    print(f"{'strategy':18} {'entries':>7} {'exits':>6} {'gross':>10} {'fees':>9} {'net':>10} {'win%':>6} {'net/trade':>10}")
    for name, s in engine.strategies.items():
        exits = [t for t in s.trades if t["type"] == "EXIT"]
        entries = sum(t["type"] == "ENTRY" for t in s.trades)
        win = f"{100 * sum(t['pnl'] > 0 for t in exits) / len(exits):.0f}" if exits else "-"
        avg = f"{s.pnl / len(exits):.3f}" if exits else "-"
        gross, fees = getattr(s, "gross_pnl", s.pnl), getattr(s, "fees", 0.0)
        print(f"{name:18} {entries:7d} {len(exits):6d} {gross:10.2f} {fees:9.2f} {s.pnl:10.2f} {win:>6} {avg:>10}")


if __name__ == "__main__":
    main()
