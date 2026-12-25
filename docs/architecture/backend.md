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
│   │   ├── replay.py          /replay/{session_id}/*: start/pause/resume/stop/speed/goback/seek/state/metadata/anomaly-markers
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
│   ├── models/              SQLAlchemy models: User, CustomAlertRule, CustomAlertHistory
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
│       └── buffers.py         SafeDataBuffer (thread-safe deque; each session's recent snapshots)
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
   (`initialize_cpp_engine`; uses the Python engine unless `USE_CPP_ENGINE=true` and the connection succeeds. Python is the
   default since FIX_PLAN P2-10).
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

**Per-session views (FIX_PLAN P3-8):** `/features`, `/snapshot/latest`, `/anomalies*`, `/trades/*` and `/lab/correlations`
take `?session_id=` and read that session's `data_buffer`, its last `MAX_BUFFER_SIZE` processed snapshots, through
`app/api/deps.py::owned_snapshots`. A missing or foreign session gets 404; a missing parameter gets 422. `/alerts/history` and
`/alerts/stats` read `state.alert_audit_log`, which every session's `AlertManager` appends to, filtered to the caller's
current sessions. There's no process-wide snapshot buffer any more: the LIVE dispatcher only feeds the LIVE sessions' queues (P4-10).

**Metrics:** `metrics.record_error` counts processing failures, which feed `/health`'s error rate. Deliberate drops (replay
backpressure, full queues, sends to closed sockets) go to `metrics.record_drop` and show as `total_drops` / `drop_breakdown`
in `/metrics` (P4-21).
`/benchmark/latency` reads the latency metrics. `/engine/benchmark` runs on a throwaway engine and C++ key, so it never touches a
session's state. Dedup and severity escalation are per session.

**Off the event loop** (FIX_PLAN P4-2): the worker runs the processor and the DeepLOB prediction in `state.analytics_executor`
(`ANALYTICS_WORKERS` threads) and awaits each snapshot before taking the next, so a session's snapshots stay in order while other
sessions and the API keep running. `state.inference_lock` serialises DeepLOB calls (one shared model). Strategies and custom alerts
run on the event loop, as before, because the API mutates them there. Each engine also trains its KMeans regime model in a background
thread every 10 s once it has 50 snapshots.

## Paper trading

`PortfolioEngine` (`app/services/strategy.py`) runs four strategies on every snapshot that has a model prediction:
momentum (OFI), mean reversion, spoofing counter-trade and market making. Each has its own config (`/strategy/{id}/config`;
saved profiles override the defaults). Starting the portfolio starts only strategies whose `enabled` is true; mean reversion
is off by default (FIX_PLAN P6-4). The Strategy Arena's per-strategy ACTIVATE button sends `{"is_active": bool}`, which sets
`enabled` and starts or stops that strategy (it used to be stored in the config and change nothing). Stopping a strategy writes a CSV trade report to `REPORTS_DIR`.
PnL is net of fees: `taker_fee_pct` (0.05%) on orders that cross the spread and on risk exits, `maker_fee_pct` (0.02%) on
passive market-making fills (FIX_PLAN P6-3). These are assumed base-tier perpetual-futures rates, not checked against an
exchange; set both to 0 for gross PnL. `/strategy` updates carry `realized` (net), `gross_realized` and `fees`, and trade
reports have `pnl`, `gross_pnl`, `fee` and `liquidity` columns. There's no slippage model. A portfolio circuit breaker stops
everything at −$50 realized, which fees alone reach after a few round trips at the default 0.5 BTC size.

| Strategy | Enters | Exits |
|---|---|---|
| Momentum | `ofi` beyond ±`ofi_threshold` **and** model P(up)/P(down) > `confidence_threshold`; takes the ask/bid | OFI flips past the threshold or the opposite probability > `exit_confidence` |
| Mean reversion (off by default) | mid-price z-score over the last `mr_window` snapshots beyond ±`z_score_threshold` with `vpin` < `vpin_max`; takes the ask/bid | z-score back to 0 |
| Spoofing counter | `spoofing_risk` (0–1) > `spoof_threshold`: always sells (fades the bid) | risk < 0.4 × threshold |
| Market making | one passive quote at the touch, on the side the model leans to | passive exit quote one spread away |

All four also exit on `stop_loss_pct`, `take_profit_pct` or `max_duration_seconds`, at the mid price.

**Market-making fills (FIX_PLAN P6-1).** L2 snapshots have no trades or queue positions, so a quote at price P is
filled only when the market trades through it: a bid fills once the best bid drops below P, an ask once the best ask
rises above P. Unfilled entry quotes are cancelled after `quote_timeout_seconds` (5 s) and re-posted; an unfilled exit
quote is closed by crossing the spread. This is conservative (no credit for queue priority) and includes adverse
selection, so expect the strategy to lose money. The old version, which filled at the bid and at the ask on consecutive
snapshots, made a paper profit on 99% of round trips.

**Default thresholds (FIX_PLAN P6-2)** come from measuring the signals on 30,000 replay snapshots (2023-01-19 12:09–14:15
UTC, Python engine and the served DeepLOB). Entry thresholds sit near the 98th–99th percentile of each signal:

| Key | Value | Measured | Old value |
|---|---|---|---|
| `ofi_threshold` | 0.13 | \|OFI\| 98th pct 0.13, max 0.17 | 0.3 (never reached) |
| `confidence_threshold` | 0.42 | P(up) 90th pct 0.42, median 0.26 | 0.15 (passed 75% of the time) |
| `exit_confidence` | 0.45 | P(down) 95th pct 0.46 | 0.3, hard-coded |
| `spoof_threshold` | 0.3 | 99th pct 0.30, 99.9th 0.45 | 0.6 (never reached) |
| `mr_window` / `z_score_threshold` | 1200 / 3.0 | least-bad of windows 100–2400 and z 2.0–3.0 on both slices (P6-4); none profitable after fees | 100 / 2.0 |
| `stop_loss_pct` / `take_profit_pct` | 0.10% / 0.15% | 3-minute \|return\| 90th pct 0.14%, 99th 0.21% | 1.5% / 3% (never reached) |
| `vpin_max` | 0.7 | VPIN is 0 (`vpin_available` false) on the replay and the live depth feed: it needs trade prints, which neither has | unchanged |

Re-measure if the model, the analytics formulas or the market change:

```bash
cd backend
python scripts/strategy/measure_signals.py --start 3300000 --rows 30000 --out signals.csv   # ~5 min, prints quantiles
python scripts/strategy/backtest.py signals.csv                                            # per-strategy trades and PnL
```

On two 2-hour slices (tuning: 2023-01-19 12:09 UTC; holdout: 2023-01-20 05:34 UTC), gross PnL per strategy was
momentum +$329 / +$131, mean reversion −$175 / −$196, spoofing counter +$35 / −$10 and market making −$488 / −$302.
After the default fees (≈ $10 per taker round trip at 0.5 BTC, ≈ $4 maker) every strategy loses on the holdout slice:
momentum −$708, mean reversion −$1,863, spoofing counter −$1,226, market making −$1,950. Momentum's gross edge
(≈ $1.60 per trade) is far below its costs. `backtest.py --no-fees` prints the gross figures.

**Mean reversion (FIX_PLAN P6-4).** A sweep of `mr_window` 100/400/1200/2400 snapshots and `z_score_threshold` 2.0/2.5/3.0
lost after fees in all 24 combinations on both slices. A longer window cut the losses: 1200/3.0 lost $166 and $126 net
on 18 and 13 round trips, against −$1,384 / −$1,494 at 100/3.0. Without fees no setting was positive on both slices.
It stays available, with those defaults, for anyone who enables it.

## Tests

```bash
cd backend
python -m pytest                           # unit + API tests (~250), no services needed
python -m pytest tests/requires_services   # needs TimescaleDB / ingestor / running backend
```

`tests/conftest.py` sets a test `SECRET_KEY` and `TEST_AUTH_BYPASS=true`. See [guides/development.md](../guides/development.md).
