"""Load the L2 dataset CSV into the TimescaleDB `l2_orderbook` hypertable.

Columns are matched **by name** from the CSV header, so the file must have the canonical
header (validated first; repair a legacy file with fix_dataset.py). Creates the table and
hypertable if needed and streams the file in chunks with COPY, so memory use stays flat.

Connection settings come from the same variables as the backend (DB_HOST, DB_PORT, DB_NAME,
DB_USER, DB_PASSWORD; backend/.env is loaded if present).

Usage (from the repo root):
    python backend/scripts/data/load_l2_data.py                       # whole data/l2_clean.csv
    python backend/scripts/data/load_l2_data.py --limit 10000         # quick sample
    python backend/scripts/data/load_l2_data.py --truncate path/to.csv

For the Docker stack, scripts/init_database.sh does the same with a server-side COPY (faster).
"""
import argparse
import asyncio
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import asyncpg
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fix_dataset import CORRECT_HEADER, LEGACY_HEADER  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(REPO_ROOT / "backend" / ".env")

VALUE_COLUMNS = CORRECT_HEADER[:-1]
SCHEMA_SQL = (
    "CREATE EXTENSION IF NOT EXISTS timescaledb;\n"
    "CREATE TABLE IF NOT EXISTS l2_orderbook (\n    ts TIMESTAMPTZ NOT NULL,\n"
    + ",\n".join(f"    {c} DOUBLE PRECISION" for c in sorted(VALUE_COLUMNS, key=lambda c: (c.split("_")[0], c.split("_")[1], int(c.split("_")[2]))))
    + "\n);\n"
    "SELECT create_hypertable('l2_orderbook', 'ts', if_not_exists => TRUE);\n"
    "CREATE INDEX IF NOT EXISTS idx_l2_orderbook_ts ON l2_orderbook (ts DESC);\n"
)


def read_rows(path, limit):
    """Yield (ts, *values) tuples in CORRECT_HEADER order, using the file's header names."""
    with open(path, "r", encoding="utf-8") as f:
        header = f.readline().rstrip("\r\n").split(",")
        if header == LEGACY_HEADER:
            sys.exit(f"{path} has the legacy mislabelled header. Repair it first:\n"
                     f"  python backend/scripts/data/fix_dataset.py {path} <fixed.csv>")
        missing = set(CORRECT_HEADER) - set(header)
        if missing:
            sys.exit(f"{path} is missing columns: {sorted(missing)[:5]}")
        idx = [header.index(c) for c in VALUE_COLUMNS]
        ts_idx = header.index("ts")
        for n, line in enumerate(f):
            if limit is not None and n >= limit:
                break
            parts = line.rstrip("\r\n").split(",")
            yield (datetime.fromisoformat(parts[ts_idx]), *(float(parts[i]) for i in idx))


async def load(path, limit, truncate, chunk):
    conn = await asyncpg.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"), port=int(os.getenv("DB_PORT", "5433")),
        database=os.getenv("DB_NAME", "trading_hub"), user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", "postgres"),
    )
    try:
        await conn.execute(SCHEMA_SQL)
        if truncate:
            await conn.execute("TRUNCATE TABLE l2_orderbook")
        columns = ["ts"] + VALUE_COLUMNS
        started, total, batch = time.time(), 0, []
        for row in read_rows(path, limit):
            batch.append(row)
            if len(batch) >= chunk:
                await conn.copy_records_to_table("l2_orderbook", records=batch, columns=columns)
                total += len(batch); batch.clear()
                print(f"  {total:,} rows ({time.time() - started:.0f}s)", flush=True)
        if batch:
            await conn.copy_records_to_table("l2_orderbook", records=batch, columns=columns)
            total += len(batch)
        count, lo, hi = await conn.fetchrow("SELECT COUNT(*), MIN(ts), MAX(ts) FROM l2_orderbook")
        print(f"Loaded {total:,} rows in {time.time() - started:.0f}s. Table now: {count:,} rows, {lo} -> {hi}")
    finally:
        await conn.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?", default=str(REPO_ROOT / "data" / "l2_clean.csv"))
    ap.add_argument("--limit", type=int, help="load only the first N rows")
    ap.add_argument("--truncate", action="store_true", help="empty l2_orderbook first")
    ap.add_argument("--chunk", type=int, default=20_000, help="rows per COPY batch")
    args = ap.parse_args()
    asyncio.run(load(args.csv, args.limit, args.truncate, args.chunk))


if __name__ == "__main__":
    main()
