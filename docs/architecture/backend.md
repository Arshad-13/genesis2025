# Backend (FastAPI)

`backend/` is a FastAPI service. Endpoints are thin; the work happens in background tasks and service objects.

## Layout

```
backend/
├── main.py                  Compatibility shim: `uvicorn main:app` → app.main:app
├── app/
│   ├── main.py              FastAPI app, lifespan, CORS+auth middleware, router registration
│   ├── config.py            Env settings and filesystem paths (REPORTS_DIR, REPLAY_CSV_PATH, ML_DIR_CANDIDATES, …)
│   ├── state.py             Process-wide singletons + RuntimeState (live symbol, engine, C++ client; mode summary)
│   ├── api/                 One APIRouter per area; see docs/reference/api.md
│   │   ├── auth.py            /auth/*: register, login (sets cookie), logout, me
│   │   ├── websocket.py       /ws/{session_id}: authenticates the handshake, creates/attaches the caller's session
│   │   ├── replay.py          /replay/{session_id}/*: start/pause/resume/stop/speed/goback/seek/state/metadata
│   │   ├── sessions.py        /sessions
│   │   ├── market.py          /mode (per session), /features, /snapshot/latest
│   │   ├── strategy.py        /strategy/*: start/stop/reset, config, profiles
│   │   ├── reports.py         /reports, /reports/download/{filename}
│   │   ├── anomalies.py       /anomalies, /anomalies/<type>, /anomalies/summary
│   │   ├── alerts.py          /alerts/history, /alerts/stats (engine log); /alerts/rules* (custom rules)
│   │   ├── trades.py          /trades/*: classification, spreads, VPIN, trade anomalies
│   │   ├── lab.py             /lab/correlations
│   │   └── monitoring.py      /health, /metrics*, /db/*, /engine/*, /benchmark/latency
│   ├── core/
│   │   ├── security.py        JWT + bcrypt; refuses to start without a real SECRET_KEY
│   │   ├── database.py        SQLAlchemy engine/session (users, alert rules) from DATABASE_URL
│   │   ├── db_pool.py         asyncpg pool for the l2_orderbook market data (DB_* vars)
│   │   └── serialization.py   sanitize(): numpy/NaN/datetime → JSON-safe values
│   ├── models/              SQLAlchemy models: User, CustomAlertRule, CustomAlertHistory (report.py is unused)
│   ├── schemas/             Pydantic request/response models (auth)
│   ├── grpc_stubs/          Generated from /proto; imported as app.grpc_stubs.*
│   └── services/
│       ├── pipeline.py        Background tasks: replay feeders, analytics worker, broadcaster, live gRPC loop
│       ├── sessions.py        UserSession (state machine, queues, cursor) and SessionManager
│       ├── connections.py     ConnectionManager: session_id → set of WebSockets
│       ├── analytics/
│       │   ├── core.py          Python AnalyticsEngine: features, regimes, anomaly detectors, AlertManager
│       │   ├── processor.py     SnapshotProcessor: C++ first, Python fallback after max_failures
│       │   └── cpp_client.py    gRPC client for cpp-analytics
│       ├── engine_control.py  Connect, smoke-test and install the C++ client
│       ├── inference.py       DeepLOB per-session windows, prediction, saliency
│       ├── strategy.py        Strategies + PortfolioEngine
│       ├── strategy_manager.py  One PortfolioEngine per session
│       ├── alerts.py          Custom threshold rules (lazy DB load, cooldown, one writer thread)
│       ├── reports.py         Writes trade CSVs to REPORTS_DIR, optional S3 upload
│       ├── metrics.py         MetricsCollector, AdaptiveProcessor
│       └── buffers.py         SafeDataBuffer (thread-safe deque)
├── scripts/                 Not part of the app: dataset prep/loading, status checks
├── tests/                   pytest; tests/requires_services/ needs live infrastructure
├── Dockerfile               Built from the repo root (see docker-compose.yml)
└── docker-compose.yml       The full stack
```

## Rules for where code goes

- **Endpoints** go in `app/api/<area>.py` as `@router.<method>` with a docstring. A new module also needs adding to the
  `include_router` loop in `app/main.py`.
- **Shared objects** (anything more than one module uses at runtime) are created once in `app/state.py` and imported
  from there. Don't create service singletons elsewhere.
- **Mutable flags** (mode, active symbol, engine) live on `state.runtime`. Read `runtime.mode` at call time. Never
  `from app.state import runtime.mode`, and don't copy the value into a module global.
- **Settings and paths** go in `app/config.py`. Don't hard-code relative paths: the working directory differs between
  local runs, tests and Docker.
- **Business logic** belongs in `app/services/`, not in route handlers.

## Startup (lifespan in `app/main.py`)

1. Create the SQLAlchemy tables if `DATABASE_URL` is set.
2. Unless `TEST_AUTH_BYPASS=true` (the test suite), initialise the asyncpg pool and connect to the C++ engine
   (`initialize_cpp_engine`; uses the Python engine if `USE_CPP_ENGINE=false` or the connection fails).
3. Start `live_data_dispatcher` and `live_grpc_loop` (consumes the ingestor while any session is LIVE).
4. Start a cleanup task that, every 5 minutes, ends inactive sessions and sessions with no WebSocket for
   `SESSION_DETACHED_TTL_SECONDS`, with their feeder, model and strategy state (`session_lifecycle.cleanup_stale_sessions`).
5. On shutdown: cancel the cleanup task, end every session, close the DB pool and release the model.

Import order matters: `app.main` configures logging before importing `app.state`, because the model loader logs while it initialises.

## Analytics engines

`SnapshotProcessor.process()` calls the C++ engine over gRPC. After `max_failures` (5) consecutive errors it switches to
the Python `AnalyticsEngine` (`app/services/analytics/core.py`). You can also switch with `POST /engine/switch/{cpp|python}`.
The Python engine is complete. The C++ engine computes a subset of fields, and some of them with different formulas (FIX_PLAN P2-5).

## Paper trading

`PortfolioEngine` (`app/services/strategy.py`) runs four strategies on every snapshot: momentum (OFI), mean
reversion, spoofing counter-trade and market making. Each has its own config (`/strategy/{id}/config`). Stopping a strategy
writes a CSV trade report to `REPORTS_DIR`.

## Tests

```bash
cd backend
python -m pytest                           # unit + API tests (~110), no services needed
python -m pytest tests/requires_services   # needs TimescaleDB / ingestor / running backend
```

`tests/conftest.py` sets a test `SECRET_KEY` and `TEST_AUTH_BYPASS=true`. See [guides/development.md](../guides/development.md).
