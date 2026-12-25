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
| `cpp-analytics` | `cpp_engine/` | C++17 + gRPC | 50051 | Optional (`--profile cpp`, `USE_CPP_ENGINE=true`): core per-snapshot features. Off by default: the gRPC round trip makes it ~2× slower end to end than Python (FIX_PLAN P2-10) |
| `market-ingestor` | `market_ingestor/` | Python + gRPC | 6000 | Binance depth stream → gRPC stream of snapshots |
| `backend` | `backend/` | Python 3.11, FastAPI | 8000 | Sessions, analytics orchestration, ML inference, strategies, auth, API |
| frontend | `frontend/` | React 19 + Vite 7 | 5173 (dev) | Dashboards; not in docker-compose, run with `npm run dev` |
| ML training | `ml/` | PyTorch | — | Offline DeepLOB training; checkpoints in `ml/checkpoints/` are loaded by the backend |

The two gRPC contracts live in [`proto/`](../../proto). Each service generates its own stubs from them.

## Data modes

Each session has its own mode (`UserSession.mode`), set with `POST /mode` (body includes `session_id`) or, for a new
session, with `/ws/{session_id}?mode=LIVE`. Switching one session doesn't affect anyone else's.

| Mode | Source of snapshots | Feeder |
|---|---|---|
| `REPLAY` (default) | `l2_orderbook` rows read in batches of `REPLAY_BATCH_SIZE`, paced by the session's speed | `session_replay_loop`, the session's `feeder_task`. It borrows a pooled DB connection only for each batch query |
| `REPLAY`, session id containing `model-test` | `REPLAY_CSV_PATH` (the dataset CSV) | `session_csv_replay_loop`; used by the MarketPredict page |
| `LIVE` | market-ingestor gRPC stream | none: `live_data_dispatcher` copies each ingestor snapshot to every session in LIVE mode. `live_grpc_loop` consumes while at least one session is LIVE |

A mode switch (`app/services/session_lifecycle.py::set_session_mode`) cancels the session's feeder task, drains its queues,
clears its buffers and DeepLOB window, then starts the feeder for the new mode, so replay and live data never mix.

Each LIVE session has **its own symbol** (FIX_PLAN P3-7). The ingestor streams the union of the LIVE sessions' symbols
(`runtime.active_symbols`, sent with `SetSymbols` whenever it changes and again on every reconnect), and
`live_data_dispatcher` gives each session only its symbol's snapshots. `/health` and `/metrics` report `mode` as a summary
(`REPLAY`, `LIVE` or `MIXED`); both have `sessions_by_mode`, and `/metrics` has `live_symbols`.

## Snapshot path through the backend

Every snapshot, whatever its source, follows the same path:

1. **Feeder** puts raw snapshots on the session's `raw_snapshot_queue` (`app/services/pipeline.py`).
2. **`session_analytics_worker_async`** takes each one off the queue and, in a worker thread (`ANALYTICS_WORKERS`), one snapshot at a time:
   - computes features through the session's own `SnapshotProcessor`: C++ core features plus the Python-only features, or the Python
     `AnalyticsEngine` alone (fallback after repeated C++ failures);
   - appends the snapshot to the session's DeepLOB window and predicts once it holds 100 snapshots (`app/services/inference.py`);

   then, on the event loop:
   - steps the session's `PortfolioEngine` (four strategies) with the processed snapshot (`app/services/strategy.py`);
   - evaluates the session's custom alert rules (`app/services/alerts.py`); each rule fires at most once per `ALERT_COOLDOWN_SECONDS`.
3. **`session_broadcast_loop`** sends `snapshot`, `trade_event` and `custom_alerts` messages to every open WebSocket of the session.

## Sessions and shared state

- A **session** (`app/services/sessions.py`) is created by the first WebSocket connect for a `session_id` and belongs to the
  user who opened it (`user_id`). It has its own mode, feeder task, queues, replay cursor, speed, buffer, strategy portfolio,
  model window and **analytics engine** (Python engine plus its own state in the C++ engine). Creation, the per-user cap, mode
  switches and teardown are in `app/services/session_lifecycle.py`. A mode switch also restarts the session's analytics from
  fresh state, and the worker drops any snapshot that was still in flight from the old mode.
- **Ownership:** HTTP routes that take a session id (`/replay/*`, `/sessions/{id}`, `/strategy/*`, `/mode`, `/alerts/rules*`,
  `/alerts/history/{id}`) look it up with `get_owned_session` and answer 404 for a missing or foreign session. Reports and
  strategy profiles are stored per user under `REPORTS_DIR/users/<user_id>/`.
- **Limits:** a user holds at most `MAX_SESSIONS_PER_USER` sessions. Opening another ends their least recently active
  sessions that have no WebSocket; if all have one, the new socket is refused. Sessions with no WebSocket for
  `SESSION_DETACHED_TTL_SECONDS` are ended by the cleanup task, which also frees their model, strategy and analytics state.
- **Shared by every session** (`app/state.py`): the live ingestor symbol, the C++ gRPC client, the engine alert audit log
  behind `/alerts/history` (each user sees only entries from their own sessions), the analytics thread pool and the metrics.
- The data endpoints (`/features`, `/snapshot/latest`, `/anomalies*`, `/trades/*`, `/lab/correlations`) take
  `?session_id=` and serve only the caller's session (FIX_PLAN P3-8).

## Authentication

JWT in an httpOnly `access_token` cookie (`app/api/auth.py`, `app/core/security.py`). One middleware in `app/main.py`
handles CORS and authentication together. Every path except `PUBLIC_PATHS` (`/auth/login`, `/auth/register`, `/health`, the docs routes)
needs the cookie (or an `Authorization: Bearer` header). The middleware stores the token's user id on
`request.state.user_id`; routes read it with `auth.get_current_user_id`. The JWT `sub` is checked against the users table
through a cache (`auth.user_exists`, `USER_CHECK_TTL_SECONDS`, 60 s), so a deleted account gets 401 within a minute
instead of keeping access until its token expires (FIX_PLAN P3-9). Without `DATABASE_URL` the check is skipped.

The WebSocket authenticates its own handshake with the same cookie (`app/api/websocket.py`) and closes with code 1008 if it's
missing or invalid, if the browser `Origin` isn't an allowed frontend or the backend's own host, or if the session belongs
to another user or the user is at the session cap. With `TEST_AUTH_BYPASS=true` (tests only), callers without a token act
as user `0`. `SECRET_KEY` must be set; the app won't start with a missing or placeholder value.

## Known limitations

See [FIX_PLAN.md](../FIX_PLAN.md). Read these before relying on any output:
- DeepLOB predictions are a weak signal: 61.3% validation accuracy vs 57.8% for always predicting "neutral"
  ([ml/README.md](../../ml/README.md)). The scrambled dataset columns were repaired and the model retrained in December 2026 (Phase 1).
- The C++ engine is slower than the Python engine end to end on Docker Desktop (P2-10).
