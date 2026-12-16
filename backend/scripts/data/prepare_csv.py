"""Convert the raw L2 export into the canonical dataset CSV (data/l2_clean.csv).

Raw export layout: index, timestamp (epoch **milliseconds**), datetime, then 40 values
interleaved per level: bid_price_1, bid_volume_1, ..., bid_price_10, bid_volume_10,
ask_price_1, ask_volume_1, ..., ask_volume_10.

Output layout (canonical, see docs/reference/data-model.md): the same 40 interleaved columns
with matching names, then ts (UTC, ISO-8601).

The previous version of this script labelled the values block-wise and parsed the timestamp
as microseconds (FIX_PLAN P1-1, P1-3). Files it produced can be repaired with fix_dataset.py.

Usage:
    python backend/scripts/data/prepare_csv.py RAW.csv data/l2_clean.csv
"""
import argparse
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fix_dataset import CORRECT_HEADER, run as validate  # noqa: E402

VALUE_COLUMNS = CORRECT_HEADER[:-1]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("raw", help="raw export CSV (index, timestamp, datetime, 40 values)")
    ap.add_argument("out", help="output CSV, e.g. data/l2_clean.csv")
    args = ap.parse_args()

    print("Reading raw CSV...")
    df = pd.read_csv(args.raw)
    if len(df.columns) != 3 + len(VALUE_COLUMNS):
        sys.exit(f"Expected {3 + len(VALUE_COLUMNS)} columns, found {len(df.columns)}")
    df.columns = ["index", "timestamp", "datetime"] + VALUE_COLUMNS

    print("Converting timestamp (epoch ms -> UTC)...")
    df["ts"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop(columns=["index", "timestamp", "datetime"])

    print(f"Writing {args.out}...")
    df.to_csv(args.out, index=False, date_format="%Y-%m-%d %H:%M:%S.%f%z")

    print("Validating output...")
    sys.exit(0 if validate(args.out, None, check_only=True) else 1)


if __name__ == "__main__":
    main()
