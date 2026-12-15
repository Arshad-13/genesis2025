# Architecture overview

Genesis 2025 is a market-surveillance and paper-trading platform for crypto limit order books. It
computes market-microstructure analytics on level-2 order-book snapshots (10 levels per side), flags
manipulation patterns, predicts short-term price direction with a DeepLOB model and runs paper-trading strategies.
It streams the results to a React dashboard.

## Services

```
                         ┌──────────────────────────┐
  Binance WebSocket ───▶ │ market-ingestor  :6000   │  Python, gRPC server (proto/live.proto)
  depth20@100ms (spot)   └────────────┬─────────────┘
                                      │ StreamSnapshots (LIVE mode only)
                                      ▼
┌──────────────┐  asyncpg   ┌──────────────────────────┐  gRPC ProcessSnapshot  ┌──────────────────────┐
│ timescaledb  │ ◀────────▶ │ backend (FastAPI) :8000  │ ─────────────────────▶ │ cpp-analytics :50051 │
│ :5433→5432   │  replay    │  sessions · analytics    │ ◀───────────────────── │ C++17 (proto/        │
│ l2_orderbook │  + users   │  DeepLOB · strategies    │   (Python fallback)    │   analytics.proto)   │
└──────────────┘            └────────────┬─────────────┘                        └──────────────────────┘
                                         │ REST + WebSocket /ws/{session_id}
                                         ▼
                            ┌──────────────────────────┐
                            │ frontend (React + Vite)  │  :5173 in dev
                            └──────────────────────────┘
```

| Service | Directory | Language | Port | Role |
|---|---|---|---|---|
| `timescaledb` | (image `timescale/timescaledb:2.14.2-pg14`) | — | 5433 on the host | Historical order book (`l2_orderbook` hypertable), users and alert rules |
| `cpp-analytics` | `cpp_engine/` | C++17 + gRPC | 50051 | Fast path for per-snapshot features and basic anomalies |
| `market-ingestor` | `market_ingestor/` | Python + gRPC | 6000 | Binance depth stream → gRPC stream of snapshots |
| `backend` | `backend/` | Python 3.11, FastAPI | 8000 | Sessions, analytics orchestration, ML inference, strategies, auth, API |
| frontend | `frontend/` | React 19 + Vite 7 | 5173 (dev) | Dashboards; not in docker-compose, run with `npm run dev` |
| ML training | `ml/` | PyTorch | — | Offline DeepLOB training; checkpoints in `ml/checkpoints/` are loaded by the backend |

The two gRPC contracts live in [`proto/`](../../proto). Each service generates its own stubs from them.

## Data modes

The backend runs in one global mode, set with `POST /mode`:

| Mode | Source of snapshots | Started by |
|---|---|---|
| `REPLAY` (default) | `l2_orderbook` rows read in batches of `REPLAY_BATCH_SIZE`, paced by the session's speed | The session's first WebSocket connect |
| `REPLAY`, session id containing `model-test` | `REPLAY_CSV_PATH` (the dataset CSV) | Same; used by the MarketPredict page |
| `LIVE` | market-ingestor gRPC stream for the active symbol | `live_grpc_loop` and `live_data_dispatcher` in the app lifespan |

## Snapshot path through the backend

Every snapshot, whatever its source, follows the same path:

1. **Feeder** puts raw snapshots on the session's `raw_snapshot_queue` (`app/services/pipeline.py`).
2. **`session_analytics_worker_async`** takes each one off the queue and, in a worker thread (`ANALYTICS_WORKERS`), one snapshot at a time:
   - computes features through the session's own `SnapshotProcessor`: C++ core features plus the Python-only features, or the Python
     `AnalyticsEngine` alone (fallback after repeated C++ failures);
   - appends the snapshot to the session's DeepLOB window and predicts once it holds 100 snapshots (`app/services/inference.py`);

   then, on the event loop:
   - steps the session's `PortfolioEngine` (four strategies) with the processed snapshot (`app/services/strategy.py`);
   - evaluates the session's custom alert rules (`app/services/alerts.py`).
3. **`session_broadcast_loop`** sends `snapshot`, `trade_event` and `custom_alerts` messages to the session's WebSocket.

## Sessions and shared state

- A **session** (`app/services/sessions.py`) is created by the first WebSocket connect for a `session_id`. It has its own
  queues, replay cursor, speed, buffer, strategy portfolio, model window and **analytics engine** (Python engine plus its own state
  in the C++ engine), released when the session ends.
- **Shared by every session** (`app/state.py`): the global mode, the C++ gRPC client, the recent-snapshot buffer behind `/features`
  and `/anomalies`, the engine alert audit log behind `/alerts/history`, the analytics thread pool and the metrics.
- Sessions aren't tied to user accounts yet (FIX_PLAN P3-2).

## Authentication

JWT in an httpOnly `access_token` cookie (`app/api/auth.py`, `app/core/security.py`). One middleware in `app/main.py`
handles CORS and authentication together. Every path except `PUBLIC_PATHS` (`/auth/login`, `/auth/register`, `/health`, the docs routes)
needs the cookie. The WebSocket route isn't checked (FIX_PLAN P3-1). `SECRET_KEY` must be set; the app won't start
with a missing or placeholder value.

## Known limitations

See [FIX_PLAN.md](../FIX_PLAN.md). Read these before relying on any output:
- The training data and the replay database have scrambled price and volume columns (Phase 1).
- The C++ engine is slower than the Python engine end to end on Docker Desktop (P2-10).
