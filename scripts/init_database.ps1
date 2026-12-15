# Load data/l2_clean.csv into the TimescaleDB container (service "timescaledb" from backend/docker-compose.yml).
# Usage: powershell -ExecutionPolicy Bypass -File scripts/init_database.ps1   (override with $env:CSV_PATH)
# The COPY column list is read from the CSV's own header, so columns load by name.
# A file with the legacy mislabelled header is refused: repair it first with
#   python backend/scripts/data/fix_dataset.py data/l2_clean.csv data/l2_clean.fixed.csv
Write-Host "=== Genesis 2025 Database Initializer ==="

# 1. Copy CSV file to container
Write-Host "1. Copying l2_clean.csv to timescaledb container..."
# Resolve paths relative to this script so it works from any working directory.
$RepoRoot = Split-Path -Parent $PSScriptRoot
$CsvPath = if ($env:CSV_PATH) { $env:CSV_PATH } else { Join-Path $RepoRoot "data/l2_clean.csv" }
if (Test-Path $CsvPath) {
    $Header = (Get-Content -Path $CsvPath -TotalCount 1).Trim()
    if ($Header -like "bid_price_1,bid_price_2,*") {
        Write-Error "$CsvPath has the legacy mislabelled header. Repair it first: python backend/scripts/data/fix_dataset.py `"$CsvPath`" <fixed.csv>"
        exit 1
    } elseif ($Header -notlike "bid_price_1,bid_volume_1,*,ts") {
        Write-Error "Unrecognised CSV header in $CsvPath"
        exit 1
    }
    docker cp $CsvPath timescaledb:/l2_clean.csv
} else {
    Write-Warning "Dataset not found at $CsvPath (see data/README.md). Skipping import."
    exit 1
}

# 2. Run SQL scripts inside container
Write-Host "2. Initializing schema, hypertable, and importing data..."
$sql = @"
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

COPY l2_orderbook ($Header)
FROM '/l2_clean.csv'
WITH (FORMAT csv, HEADER true);

CREATE INDEX IF NOT EXISTS idx_l2_orderbook_ts ON l2_orderbook (ts DESC);
"@

$PgUser = if ($env:POSTGRES_USER) { $env:POSTGRES_USER } else { "postgres" }
$PgDb = if ($env:POSTGRES_DB) { $env:POSTGRES_DB } else { "trading_hub" }
$sql | docker exec -i timescaledb psql -v ON_ERROR_STOP=1 -U $PgUser -d $PgDb

Write-Host "✅ Database initialized and optimized successfully!" -ForegroundColor Green
