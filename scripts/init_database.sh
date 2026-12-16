#!/bin/bash
# Load data/l2_clean.csv into the TimescaleDB container (service "timescaledb" from backend/docker-compose.yml).
# Usage: ./scripts/init_database.sh   (override the dataset with CSV_PATH=/path/to/file.csv)
# The COPY column list is read from the CSV's own header, so columns load by name.
# A file with the legacy mislabelled header is refused: repair it first with
#   python backend/scripts/data/fix_dataset.py data/l2_clean.csv data/l2_clean.fixed.csv
set -e

echo "=== Genesis 2025 Database Initializer ==="

# 1. Copy CSV file to container
echo "1. Copying l2_clean.csv to timescaledb container..."
# Resolve paths relative to this script so it works from any working directory.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CSV_PATH="${CSV_PATH:-$REPO_ROOT/data/l2_clean.csv}"
if [ -f "$CSV_PATH" ]; then
  HEADER="$(head -n 1 "$CSV_PATH" | tr -d '\r')"
  case "$HEADER" in
    bid_price_1,bid_volume_1,*,ts) ;;
    bid_price_1,bid_price_2,*)
      echo "❌ $CSV_PATH has the legacy mislabelled header (rows are interleaved, header is not)."
      echo "   Repair it first: python backend/scripts/data/fix_dataset.py \"$CSV_PATH\" <fixed.csv>"
      exit 1 ;;
    *) echo "❌ Unrecognised CSV header in $CSV_PATH"; exit 1 ;;
  esac
  docker cp "$CSV_PATH" timescaledb:/l2_clean.csv
else
  echo "⚠️ Error: dataset not found at $CSV_PATH (see data/README.md). Skipping import."
  exit 1
fi

# 2. Run SQL scripts inside container
echo "2. Initializing schema, hypertable, and importing data..."
PGUSER="${POSTGRES_USER:-postgres}"
PGDB="${POSTGRES_DB:-trading_hub}"
docker exec -i timescaledb psql -v ON_ERROR_STOP=1 -U "$PGUSER" -d "$PGDB" <<EOF
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS l2_orderbook (
    ts TIMESTAMPTZ NOT NULL,
    bid_price_1 DOUBLE PRECISION, bid_price_2 DOUBLE PRECISION, bid_price_3 DOUBLE PRECISION, bid_price_4 DOUBLE PRECISION, bid_price_5 DOUBLE PRECISION,
    bid_price_6 DOUBLE PRECISION, bid_price_7 DOUBLE PRECISION, bid_price_8 DOUBLE PRECISION, bid_price_9 DOUBLE PRECISION, bid_price_10 DOUBLE PRECISION,
    bid_volume_1 DOUBLE PRECISION, bid_volume_2 DOUBLE PRECISION, bid_volume_3 DOUBLE PRECISION, bid_volume_4 DOUBLE PRECISION, bid_volume_5 DOUBLE PRECISION,
    bid_volume_6 DOUBLE PRECISION, bid_volume_7 DOUBLE PRECISION, bid_volume_8 DOUBLE PRECISION, bid_volume_9 DOUBLE PRECISION, bid_volume_10 DOUBLE PRECISION,
    ask_price_1 DOUBLE PRECISION, ask_price_2 DOUBLE PRECISION, ask_price_3 DOUBLE PRECISION, ask_price_4 DOUBLE PRECISION, ask_price_5 DOUBLE PRECISION,
    ask_price_6 DOUBLE PRECISION, ask_price_7 DOUBLE PRECISION, ask_price_8 DOUBLE PRECISION, ask_price_9 DOUBLE PRECISION, ask_price_10 DOUBLE PRECISION,
    ask_volume_1 DOUBLE PRECISION, ask_volume_2 DOUBLE PRECISION, ask_volume_3 DOUBLE PRECISION, ask_volume_4 DOUBLE PRECISION, ask_volume_5 DOUBLE PRECISION,
    ask_volume_6 DOUBLE PRECISION, ask_volume_7 DOUBLE PRECISION, ask_volume_8 DOUBLE PRECISION, ask_volume_9 DOUBLE PRECISION, ask_volume_10 DOUBLE PRECISION
);

SELECT create_hypertable('l2_orderbook', 'ts', if_not_exists => TRUE);

TRUNCATE TABLE l2_orderbook;

COPY l2_orderbook (${HEADER})
FROM '/l2_clean.csv'
WITH (FORMAT csv, HEADER true);

CREATE INDEX IF NOT EXISTS idx_l2_orderbook_ts ON l2_orderbook (ts DESC);
EOF

echo "✅ Database initialized and optimized successfully!"
