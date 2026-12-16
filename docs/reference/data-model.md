# Data model

## Market dataset — `data/l2_clean.csv`

BTC/USDT level-2 order-book snapshots, 10 levels per side. 3,730,870 rows (~1.15 GB), 2023-01-09 22:17:40 → 2023-01-20 18:10:48 UTC, roughly 4 snapshots per second. Git ignores it; see
[guides/data.md](../guides/data.md) for how to get it.

**Layout** (header and rows agree): `bid_price_1, bid_volume_1, …, bid_price_10, bid_volume_10, ask_price_1, ask_volume_1, …, ask_volume_10, ts`.
`ts` is UTC ISO-8601 with millisecond precision. Read columns **by name**. Validate any copy of the file with
`python backend/scripts/data/fix_dataset.py --check data/l2_clean.csv`.

> **History (fixed 2026-12-15, FIX_PLAN P1-1/P1-3):** the file originally had a block-ordered header (`bid_price_1..10,
> bid_volume_1..10, …`) over interleaved rows, and timestamps in 1970 (epoch ms read as µs). `fix_dataset.py` repairs such a
> file; `init_database.*` and `load_l2_data.py` refuse to load it. The unrepaired original is kept locally as `data/l2_clean.legacy.csv`.

## TimescaleDB

### `l2_orderbook` (market data, hypertable on `ts`)

Created by `scripts/init_database.sh` and `.ps1`. Read by the backend through asyncpg (`app/core/db_pool.py`).

| Column | Type |
|---|---|
| `ts` | `TIMESTAMPTZ NOT NULL` (hypertable time column, index `idx_l2_orderbook_ts` on `ts DESC`) |
| `bid_price_1` … `bid_price_10` | `DOUBLE PRECISION` |
| `bid_volume_1` … `bid_volume_10` | `DOUBLE PRECISION` |
| `ask_price_1` … `ask_price_10` | `DOUBLE PRECISION` |
| `ask_volume_1` … `ask_volume_10` | `DOUBLE PRECISION` |

`backend/scripts/data/optimize_db.sql` adds the extra indexes.

### Application tables (SQLAlchemy, created at startup when `DATABASE_URL` is set)

**`users`** (`app/models/user.py`)

| Column | Type | |
|---|---|---|
| `id` | Integer | PK |
| `name` | String | not null |
| `email` | String | unique, indexed |
| `hashed_password` | String | bcrypt |
| `created_at`, `updated_at` | DateTime | UTC |

**`custom_alert_rules`** (`app/models/alert.py`): `id`, `session_id` (indexed), `metric_name`, `operator` (`>`, `<`, `==`),
`threshold_value`, `is_active`, `created_at`.

**`custom_alert_history`**: `id`, `session_id` (indexed), `rule_id`, `metric_name`, `actual_value`, `threshold_value`,
`message`, `timestamp`.

## gRPC contracts — `proto/`

These are the source of truth. The services generate code from them at build time: `cpp_engine` uses `protoc --cpp_out`, `market_ingestor`
uses `grpc_tools.protoc`, and the backend has committed copies in `backend/app/grpc_stubs/`.

**`analytics.proto`**, package `analytics`: `service AnalyticsService { rpc ProcessSnapshot(Snapshot) returns (ProcessedSnapshot); rpc ReleaseSession(SessionRef) returns (ReleaseResponse) }`
- `Snapshot`: `timestamp` (string), `repeated PriceLevel bids`, `repeated PriceLevel asks` (`PriceLevel` = `price`, `volume`), `mid_price`,
  `session_id` (which engine state to use; empty = a shared `default` state).
- `ProcessedSnapshot`: the core feature set (see [components.md](../architecture/components.md#c-analytics-engine--cpp_engine)), the
  intermediates the backend needs (`volume_volatility`, `volatility`, `spread_z`, `spread_std`, `prev_avg_spread`, `avg_l1_vol`,
  `spoofing_detected/side/volume_ratio/price_level`), the heuristic `regime`/`regime_label` and `repeated Anomaly`. `spoofing_risk` is 0–1.
- `SessionRef { session_id }` → `ReleaseResponse { released, active_sessions }`: drops the state kept for that key.

**`live.proto`**: `service LiveFeedService { rpc StreamSnapshots(SubscribeRequest) returns (stream LiveSnapshot); rpc ChangeSymbol(ChangeSymbolRequest) returns (ChangeSymbolResponse); rpc SetSymbols(SetSymbolsRequest) returns (SetSymbolsResponse) }`.
`SetSymbolsRequest { repeated string symbols }` is the full set to stream; `SetSymbolsResponse { success, message, repeated string symbols }`.
`ChangeSymbol` is the deprecated one-symbol form.

**When you change a `.proto`:** regenerate the backend stubs, then rebuild both service images:
```bash
cd backend
python -m grpc_tools.protoc -I ../proto --python_out=app/grpc_stubs --grpc_python_out=app/grpc_stubs ../proto/analytics.proto ../proto/live.proto
# then make the generated *_pb2_grpc.py imports relative:  import x_pb2  →  from . import x_pb2
```
With grpcio-tools 1.76 the generated code needs protobuf ≥ 6.31.1 at runtime (`requirements.freeze.txt` pins 6.33.2).

## Generated files

| Path | What | In git? |
|---|---|---|
| `backend/reports/` | Trade CSVs and `strategy_profile_*.json` | Ignored, but some old CSVs are still tracked (P7-4) |
| `backend/app/grpc_stubs/*_pb2*.py` | Python gRPC stubs | Tracked even though `.gitignore` lists them (P7-4) |
| `ml/checkpoints/` | Model weights and scaler | Tracked |
| `frontend/dist/` | Production build | Ignored |
