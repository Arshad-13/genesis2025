"""Repair and/or validate the L2 dataset CSV (FIX_PLAN P1-1, P1-3).

The original data/l2_clean.csv was produced by an old prepare_csv.py with two bugs:

* Header: it named the 40 value columns block-wise (bid_price_1..10, bid_volume_1..10, ...),
  but every row is interleaved per level: bid_price_1, bid_volume_1, bid_price_2, ...,
  ask_price_1, ask_volume_1, ... . Anything that selected columns by name read prices as
  volumes and vice versa.
* Timestamps: millisecond epoch values were parsed as microseconds, so 2023-01-09 22:17:40.926
  became 1970-01-20 08:48:22.660926. The original value is recovered exactly:
  real = epoch + (bad - epoch) * 1000.

Repair writes a new file with the correct header and timestamps; the 40 values are copied
byte-for-byte. Validation checks every row (book sanity, timestamps) on any file.

Usage (from the repo root):
    python backend/scripts/data/fix_dataset.py --check data/l2_clean.csv
    python backend/scripts/data/fix_dataset.py data/l2_clean.csv data/l2_clean.fixed.csv
"""
import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

LEVELS = 10
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# Canonical layout: interleaved per level, bids then asks, then ts.
CORRECT_HEADER = (
    [c for i in range(1, LEVELS + 1) for c in (f"bid_price_{i}", f"bid_volume_{i}")]
    + [c for i in range(1, LEVELS + 1) for c in (f"ask_price_{i}", f"ask_volume_{i}")]
    + ["ts"]
)
LEGACY_HEADER = (
    [f"bid_price_{i}" for i in range(1, LEVELS + 1)]
    + [f"bid_volume_{i}" for i in range(1, LEVELS + 1)]
    + [f"ask_price_{i}" for i in range(1, LEVELS + 1)]
    + [f"ask_volume_{i}" for i in range(1, LEVELS + 1)]
    + ["ts"]
)


def repair_ts(raw: str) -> str:
    """Return the ISO timestamp with the ms-read-as-us bug undone (no-op if already correct)."""
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if dt.year == 1970:
        offset_us = (dt - EPOCH) // timedelta(microseconds=1)
        dt = EPOCH + timedelta(milliseconds=offset_us)
    return dt.isoformat(sep=" ", timespec="milliseconds")


class Validator:
    """Row-level sanity checks for the canonical (interleaved) layout."""

    def __init__(self):
        self.rows = 0
        self.issues = {}
        self.examples = {}
        self.first_ts = None
        self.last_ts = None
        self.prev_ts = None
        self.min_mid = float("inf")
        self.max_mid = 0.0

    def _flag(self, kind, line_no):
        self.issues[kind] = self.issues.get(kind, 0) + 1
        self.examples.setdefault(kind, line_no)

    def check(self, values, ts_str, line_no):
        self.rows += 1
        try:
            v = [float(x) for x in values]
        except ValueError:
            self._flag("non_numeric_value", line_no)
            return
        bp, bv = v[0:20:2], v[1:20:2]
        ap, av = v[20:40:2], v[21:40:2]
        if not bp[0] < ap[0]:
            self._flag("crossed_or_locked_book", line_no)
        if any(b2 >= b1 for b1, b2 in zip(bp, bp[1:])):
            self._flag("bid_prices_not_descending", line_no)
        if any(a2 <= a1 for a1, a2 in zip(ap, ap[1:])):
            self._flag("ask_prices_not_ascending", line_no)
        if any(x < 0 for x in bv + av):
            self._flag("negative_volume", line_no)
        # A price column holding a volume shows up as a huge relative jump between levels.
        if bp[-1] < 0.5 * bp[0] or ap[-1] > 2 * ap[0]:
            self._flag("price_column_out_of_range", line_no)
        mid = (bp[0] + ap[0]) / 2
        self.min_mid, self.max_mid = min(self.min_mid, mid), max(self.max_mid, mid)

        ts = datetime.fromisoformat(ts_str)
        if ts.year < 2000:
            self._flag("timestamp_before_2000", line_no)
        if self.prev_ts is not None and ts < self.prev_ts:
            self._flag("timestamp_not_monotonic", line_no)
        self.first_ts = self.first_ts or ts
        self.last_ts = self.prev_ts = ts

    def report(self):
        print(f"rows checked:   {self.rows:,}")
        print(f"time span:      {self.first_ts} -> {self.last_ts}")
        print(f"mid price:      {self.min_mid:,.2f} .. {self.max_mid:,.2f}")
        if not self.issues:
            print("issues:         none")
            return True
        print("issues:")
        for kind, n in sorted(self.issues.items(), key=lambda kv: -kv[1]):
            print(f"  {kind:28s} {n:>10,}  ({n / self.rows:.4%})  first at line {self.examples[kind]}")
        # Ordering/crossing problems in a small fraction of rows are data-quality notes;
        # anything that suggests a column mix-up or bad timestamps is fatal.
        fatal = {"non_numeric_value", "price_column_out_of_range", "timestamp_before_2000", "negative_volume"}
        bad = fatal & set(self.issues)
        crossed = self.issues.get("crossed_or_locked_book", 0) / max(self.rows, 1)
        return not bad and crossed < 0.01


def run(src, dst, check_only):
    started = time.time()
    validator = Validator()
    with open(src, "r", encoding="utf-8", newline="") as fin:
        header = fin.readline().rstrip("\r\n").split(",")
        if header == CORRECT_HEADER:
            layout = "correct"
        elif header == LEGACY_HEADER:
            layout = "legacy (mislabelled)"
        else:
            sys.exit(f"Unrecognised header in {src}: {header[:4]}...")
        print(f"header layout:  {layout}")

        if check_only and layout != "correct":
            print("FAIL: header does not describe the row layout. Run without --check to repair.")
            return False

        fout = None
        if not check_only:
            fout = open(dst, "w", encoding="utf-8", newline="\n")
            fout.write(",".join(CORRECT_HEADER) + "\n")
        try:
            for line_no, line in enumerate(fin, start=2):
                values_part, ts_raw = line.rstrip("\r\n").rsplit(",", 1)
                ts = repair_ts(ts_raw)
                validator.check(values_part.split(","), ts, line_no)
                if fout:
                    fout.write(f"{values_part},{ts}\n")
                if line_no % 500_000 == 0:
                    print(f"  ... {line_no:,} rows ({time.time() - started:.0f}s)", flush=True)
        finally:
            if fout:
                fout.close()

    ok = validator.report()
    print(f"elapsed:        {time.time() - started:.0f}s")
    if not check_only:
        print(f"wrote:          {dst}")
    print("RESULT:", "OK" if ok else "FAIL")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", help="input CSV")
    ap.add_argument("dst", nargs="?", help="output CSV (omit with --check)")
    ap.add_argument("--check", action="store_true", help="validate only, write nothing")
    args = ap.parse_args()
    if not args.check and not args.dst:
        ap.error("dst is required unless --check is given")
    if args.dst and args.dst == args.src:
        ap.error("dst must differ from src")
    sys.exit(0 if run(args.src, args.dst, args.check) else 1)


if __name__ == "__main__":
    main()
