# Backend (FastAPI)

`backend/` is a FastAPI service. Endpoints are thin; the work happens in background tasks and service objects.

## Layout

```
backend/
├── main.py                  Compatibility shim: `uvicorn main:app` → app.main:app
├── app/
│   ├── main.py              FastAPI app, lifespan, CORS+auth middleware, router registration
│   ├── config.py            Env settings and filesystem paths (REPORTS_DIR, REPLAY_CSV_PATH, ML_DIR_CANDIDATES, …)
│   ├── state.py             Process-wide singletons + RuntimeState (live symbol, engine mode, C++ client; mode summary), alert audit log, analytics executor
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
│       │   ├── core.py          Python AnalyticsEngine (one per session): core + Python-only features, regimes, detectors, AlertManager, AlertAuditLog
│       │   ├── processor.py     SnapshotProcessor (one per session): C++ core + Python enrich, or Python only; fallback after max_failures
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

**Analytics state is per session** (FIX_PLAN P2-3). The session's analytics worker creates its own `AnalyticsEngine` and
`SnapshotProcessor` on the first snapshot (`get_session_processor` in `app/services/pipeline.py`, stored on `UserSession.analytics`)
and releases them, including the session's C++ state (`ReleaseSession`), when the worker exits, i.e. when the session is deleted
or goes inactive. Nothing analytics-related is shared between sessions except the C++ gRPC channel (`runtime.cpp_client`) and the
alert audit log. In LIVE mode the dispatcher puts the same snapshot on every session's queue; each session's engine processes it
once, with its own state, so OFI and update rates are per session (P2-4). This costs one engine run per session per live snapshot;
computing once and fanning out would be cheaper, but per-session state keeps one code path for REPLAY and LIVE and keeps a session
that joined late consistent with its own stream.

To restart a session's analytics from fresh state (e.g. on a mode switch), call `pipeline.reset_session_analytics(session)`: it
detaches the processor (`UserSession.detach_analytics()`), releases it in the background and bumps `session.analytics_generation`.
The worker drops any result that was in flight across the bump, so nothing computed on the old state is published.

`SnapshotProcessor.process()` reads `runtime.engine_mode` and `runtime.cpp_client` at call time:
- **C++:** validate in Python → C++ core features with the session's C++ state → `AnalyticsEngine.enrich()` adds the Python-only
  features and every anomaly. The output schema is identical to the Python path (see
  [components.md](components.md#c-analytics-engine--cpp_engine) for which engine computes what).
- **Python:** the session's `AnalyticsEngine` computes everything.

After `max_failures` (5) consecutive C++ errors in a session, the processor sets `runtime.engine_mode = "python"` for the whole
process; until then each failed snapshot falls back to Python (`engine: python_fallback`). `POST /engine/switch/{cpp|python}` switches
explicitly.

**Process-wide views** (read from shared state, not from an engine): `/alerts/history` and `/alerts/stats` read `state.alert_audit_log`,
which every session's `AlertManager` appends to (entries carry `session_id`; `?session_id=` filters). `/anomalies/*`, `/trades/*`,
`/features` and `/lab/correlations` read `state.data_buffer`, the last `MAX_BUFFER_SIZE` processed snapshots of all sessions.
`/benchmark/latency` reads the latency metrics. `/engine/benchmark` runs on a throwaway engine and C++ key, so it never touches a
session's state. Dedup and severity escalation are per session.

**Off the event loop** (FIX_PLAN P4-2): the worker runs the processor and the DeepLOB prediction in `state.analytics_executor`
(`ANALYTICS_WORKERS` threads) and awaits each snapshot before taking the next, so a session's snapshots stay in order while other
sessions and the API keep running. `state.inference_lock` serialises DeepLOB calls (one shared model). Strategies and custom alerts
run on the event loop, as before, because the API mutates them there. Each engine also trains its KMeans regime model in a background
thread every 10 s once it has 50 snapshots.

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
