# API reference

All 59 HTTP and WebSocket routes the backend serves. Each row comes from the route's code and the first line of its
docstring. When you add or change a route, give it a docstring and update this table.

- **Base URL:** `http://localhost:8000`. Swagger UI is at `/docs` and the schema at `/openapi.json`.
- **Auth:** every route not marked *public* needs the `access_token` httpOnly cookie that `POST /auth/login` sets
  (an `Authorization: Bearer <jwt>` header also works). Without it the middleware in `backend/app/main.py` returns `401`.
  Browsers must send credentials (`fetch(..., {credentials: "include"})`). The WebSocket checks the same cookie on its
  handshake; see [WebSocket protocol](#websocket-protocol).
- **CORS:** only `FRONTEND_URL`, `http://localhost:5173` and `http://127.0.0.1:5173` are allowed, with credentials.
- **Rate limit:** 100 requests per minute per client IP (slowapi).
- **Errors:** many handlers return `200` with `{"status": "error", "message": ...}` rather than an HTTP error code.
  Check the `status` field.
- **Sessions and ownership:** a session is created by the first WebSocket connect to `/ws/{session_id}` and belongs to
  the user who opened it. `/replay/*`, `/sessions/{session_id}`, `/strategy/*`, `POST /mode`, `/alerts/rules*` and
  `/alerts/history/{session_id}`, and the data endpoints that take `?session_id=` (`/features`, `/snapshot/latest`,
  `/anomalies*`, `/trades/*`, `/lab/correlations`; **required**, 422 without it), answer **`404`** with `{"status": "error", "message": "Session not found"}` when the
  session doesn't exist **or belongs to another user** (the two cases look the same on purpose). `GET /sessions` lists only
  the caller's sessions. Session ids must match `[A-Za-z0-9_-]{1,128}`.
- **Per-user files:** reports and strategy profiles live in `REPORTS_DIR/users/<user_id>/`. `/reports` lists and serves only
  the caller's files. Files written before 2026-12-15 directly in `REPORTS_DIR` are not listed or served.

## Market

Source: `backend/app/api/market.py`

| Method | Path | Description |
|---|---|---|
| GET | `/features?session_id=` | Recent processed snapshots of one of the caller's sessions, oldest first |
| POST | `/mode` | Switch one of the caller's sessions between REPLAY and LIVE (body: `session_id`, `mode`, `symbol?`, `source?`) |
| GET | `/snapshot/latest?session_id=` | The session's most recent processed snapshot, or {} if none yet |

`POST /mode` body: `{"session_id": "...", "mode": "REPLAY" | "LIVE", "symbol": "ETHUSDT"?, "source": "BINANCE"?}`.
`400` without `session_id`, for another mode or for a symbol outside `[A-Z0-9]{2,20}`; `404` for a missing or foreign session.
LIVE without `symbol` keeps the symbol already streaming (else `BTCUSDT`). Response:
`{"status": "success", "session_id", "mode", "symbol", "source"}`. `SIMULATION` is no longer accepted.

## WebSocket

Source: `backend/app/api/websocket.py`

| Method | Path | Description |
|---|---|---|
| WS | `/ws/{session_id}` | Stream a session's snapshots. Needs the access_token cookie; closes with 1008 if refused |

## Replay

Source: `backend/app/api/replay.py`

| Method | Path | Description |
|---|---|---|
| POST | `/replay/{session_id}/goback/{seconds}` | Rewind a session's replay by N seconds |
| GET | `/replay/{session_id}/anomaly-markers` | Return the times of anomalies detected so far in a session's DB replay (cheap to poll: no DB query) |
| GET | `/replay/{session_id}/metadata` | Return dataset bounds (row count, min/max ts) and detected-anomaly markers for the replay scrubber |
| POST | `/replay/{session_id}/pause` | Pause DB replay for a session |
| POST | `/replay/{session_id}/resume` | Resume a paused DB replay |
| POST | `/replay/{session_id}/seek` | Jump a session's replay cursor to an ISO-8601 timestamp (body: {"timestamp": ...}) |
| POST | `/replay/{session_id}/speed/{value}` | Set the replay speed multiplier for a session |
| POST | `/replay/{session_id}/start` | Start (or restart) DB replay for a session |
| GET | `/replay/{session_id}/state` | Return a session's replay state (state, speed, cursor, counters) |
| POST | `/replay/{session_id}/stop` | Stop DB replay for a session |

## Sessions

Source: `backend/app/api/sessions.py`

| Method | Path | Description |
|---|---|---|
| GET | `/sessions` | List the caller's sessions (counts plus each session's state) |
| DELETE | `/sessions/{session_id}` | Delete one of the caller's sessions: stop its feeder and workers, free model and strategy state |

## Strategy

Source: `backend/app/api/strategy.py`

| Method | Path | Description |
|---|---|---|
| POST | `/strategy/reset` | Reset strategy for the caller's most recent session (backward compatibility) |
| POST | `/strategy/start` | Start strategy for the caller's most recent session (backward compatibility) |
| POST | `/strategy/stop` | Stop strategy for the caller's most recent session (backward compatibility) |
| GET | `/strategy/{session_id}/config` | Return every strategy's current parameters for a session |
| POST | `/strategy/{session_id}/config` | Update per-strategy parameters (body: {strategy_name: {param: value}}) |
| POST | `/strategy/{session_id}/profile` | Save or load one of the caller's strategy-parameter profiles (body: {"action": "save"\|"load", "name": [A-Za-z0-9_-]{1,64}}). Bad name → `400` |
| POST | `/strategy/{session_id}/reset` | Reset the paper trading strategy for a session |
| POST | `/strategy/{session_id}/start` | Start the paper trading strategy for a session |
| POST | `/strategy/{session_id}/stop` | Stop the paper trading strategy for a session and generate CSV report |

## Reports

Source: `backend/app/api/reports.py`

| Method | Path | Description |
|---|---|---|
| GET | `/reports` | List the caller's generated CSV reports with parsed statistics |
| GET | `/reports/download/{filename}` | Download one of the caller's CSV reports (`400` bad name, `404` absent or someone else's) |

## Anomalies

Source: `backend/app/api/anomalies.py`. Every route takes a required `?session_id=` (one of the caller's sessions) and reads
that session's recent processed snapshots.

| Method | Path | Description |
|---|---|---|
| GET | `/anomalies` | Return recent anomalies from the snapshot buffer, with per-type detail fields whitelisted |
| GET | `/anomalies/iceberg-orders` | Get recent iceberg order detections (hidden large orders) |
| GET | `/anomalies/layering` | Get recent layering/spoofing events (stacked fake orders) |
| GET | `/anomalies/liquidity-gaps` | Get recent liquidity gap events with detailed information |
| GET | `/anomalies/momentum-ignition` | Get recent momentum ignition events (aggressive orders triggering algos) |
| GET | `/anomalies/quote-stuffing` | Get recent quote stuffing events (rapid order fire/cancel) |
| GET | `/anomalies/spoofing` | Get recent spoofing-like behavior events |
| GET | `/anomalies/summary` | Get summary statistics of all advanced anomaly types |
| GET | `/anomalies/wash-trading` | Get recent wash trading events (self-trading patterns) |

## Alerts

Source: `backend/app/api/alerts.py`

| Method | Path | Description |
|---|---|---|
| GET | `/alerts/history` | Engine alerts from the caller's sessions (narrow with `?session_id=`), newest last |
| GET | `/alerts/history/{session_id}` | Return a session's triggered custom-alert history |
| POST | `/alerts/rules` | Create a custom threshold rule on one of the caller's sessions (body: session_id, metric_name, operator, threshold_value) |
| DELETE | `/alerts/rules/{session_id}` | Delete all custom alert rules for a session |
| GET | `/alerts/rules/{session_id}` | List a session's custom alert rules |
| GET | `/alerts/stats` | Alert counts over the caller's sessions |

## Trades

Source: `backend/app/api/trades.py`. Every route takes a required `?session_id=` (one of the caller's sessions).

| Method | Path | Description |
|---|---|---|
| GET | `/trades/anomalies` | Get trade-level anomalies (unusual sizes, rapid trading, etc.) |
| GET | `/trades/classification` | Get recent trade classifications (buy/sell side) |
| GET | `/trades/spreads` | Get effective and realized spreads over time |
| GET | `/trades/vpin` | Get V-PIN (Volume-Synchronized Probability of Informed Trading) history |

## Lab

Source: `backend/app/api/lab.py`

| Method | Path | Description |
|---|---|---|
| GET | `/lab/correlations?session_id=` | Correlation matrix of indicators over the session's last 100 snapshots |

## Monitoring

Source: `backend/app/api/monitoring.py`

| Method | Path | Description |
|---|---|---|
| GET | `/benchmark/latency` | Compare Python vs C++ engine performance |
| GET | `/db/health` | Check database connection pool health |
| GET | `/db/pool` | Get detailed database connection pool statistics |
| POST | `/engine/benchmark` | Run comprehensive benchmark comparing both engines (on throwaway engine state) |
| GET | `/engine/status` | Get current analytics engine status and configuration |
| POST | `/engine/switch/{target_engine}` | Manually switch between C++ and Python engines |
| GET | `/health` | Health check for load balancers and monitoring: 200 when healthy, 503 when degraded *(public)*. Body: `status`, `issues`, `mode` (summary), `sessions_by_mode`, `uptime`, `snapshots_processed`, `checks` (DBs, playing sessions, data age, `dropped_total`) |
| GET | `/metrics` | Prometheus-compatible metrics endpoint |
| GET | `/metrics/dashboard` | Return metrics plus WebSocket count, buffer size and DB-pool stats as JSON for the UI |

## Authentication

Source: `backend/app/api/auth.py`

| Method | Path | Description |
|---|---|---|
| POST | `/auth/login` | Verify credentials and set the JWT access_token httpOnly cookie *(public)* |
| POST | `/auth/logout` | Clear the access_token cookie |
| GET | `/auth/me` | Return the current user's profile |
| POST | `/auth/register` | Create a user account (name, email, password) *(public)* |

## WebSocket protocol

`ws://localhost:8000/ws/{session_id}` (source: `backend/app/api/websocket.py`, `backend/app/services/pipeline.py`)

**Handshake.** The server reads the `access_token` cookie (browsers send it on the WebSocket handshake; non-browser
clients may send `Authorization: Bearer <jwt>`). It closes the socket with code **1008** (policy violation) and a reason when:
the token is missing or invalid; the browser `Origin` is neither an allowed frontend (`FRONTEND_URL`, `localhost:5173`,
`127.0.0.1:5173`) nor the backend's own host; the session id isn't `[A-Za-z0-9_-]{1,128}`; the session belongs to another
user; or the user is at `MAX_SESSIONS_PER_USER` and every one of their sessions has an open socket (detached sessions are
ended to make room). Clients shouldn't auto-reconnect after a 1008.

On the first connection for a `session_id`, the server creates the session for the caller and starts its tasks. The
session starts in REPLAY unless the URL has `?mode=LIVE` (optionally `&symbol=ETHUSDT`); later connects ignore the query.
The mode is per session and changes only through `POST /mode`:
- **REPLAY mode:** `session_replay_loop` streams rows from `l2_orderbook` in TimescaleDB, holding a pooled connection only while it fetches each batch.
- **REPLAY mode, session id containing `model-test`:** `session_csv_replay_loop` streams `REPLAY_CSV_PATH` instead. This is what the MarketPredict page uses.
- **LIVE mode:** no feeder task; the session receives the ingestor feed through `live_data_dispatcher`. Each LIVE
  session gets only its own symbol (`symbol` in `POST /mode` or `?symbol=`, default `BTCUSDT`); other users' LIVE
  sessions keep theirs (FIX_PLAN P3-7).

Switching mode cancels the session's feeder, drops its queued snapshots and clears its buffer and DeepLOB window, so replay
and live data never mix.

The client doesn't need to send anything. Text it does send is logged and ignored.

| Server → client `type` | When | Payload |
|---|---|---|
| `history` | Once, on connect | `data`: list of the session's buffered processed snapshots; `session_id`; `mode` (`REPLAY`/`LIVE`); `symbol` (LIVE only) |
| `snapshot` | Every processed snapshot | The processed snapshot's fields at the top level (see below) |
| `trade_event` | A strategy opened or closed a position | `data`: the trade event |
| `custom_alerts` | One or more user alert rules fired | `data`: list of triggered alerts |

A processed snapshot has these fields:

| Group | Fields |
|---|---|
| Book | `timestamp`, `bids` and `asks` (`[[price, volume], ...]`, 10 levels), `best_bid`, `best_ask`, `q_bid`, `q_ask`, `mid_price`, `spread` |
| Microstructure | `ofi` (−1..1), `obi` (−1..1), `microprice`, `divergence`, `directional_prob` (percent), `vpin` and `vpin_available` (VPIN needs trade prints; on the L2 replay and the Binance depth feed it is 0 and `vpin_available` is false), `volatility_10s`, `volatility_60s`, `volatility_300s`, `garch_volatility`, `volume_volatility` |
| Trades | `trade_side`, `trade_classified`, `effective_spread`, `realized_spread` |
| Regime | `regime` (KMeans cluster rank 0–3) and `regime_label`, its name (`Calm`, `Stressed`, `Execution Hot`, `Manipulation Suspected`); they always agree. `regime_rule`: a separate rule-based label (`Manipulated` if `spoofing_risk` > 0.6, else `Stressed` if spread z > 2 or `volatility_10s` > 2.5, else `Trending` if `vpin` > 0.5 or \|`ofi`\| > 0.4, else `Calm`) |
| Detection | `spoofing_risk` (**0–1**), `anomalies` (list of `{type, severity, message, ...}`; `severity` is always lowercase `low`/`medium`/`high`/`critical`), `liquidity_gaps`, `gap_count`, `gap_severity_score` |
| Pipeline | `engine` (`cpp` or `python`), `prediction` (DeepLOB output once 100 snapshots are buffered), `strategy` (portfolio state while a strategy runs), `custom_alerts` |

Fields set in `backend/app/services/analytics/core.py` (Python engine), `backend/app/services/analytics/processor.py` and
`backend/app/services/pipeline.py`. When a snapshot fails validation, the engine returns only `timestamp`, `bids`, `asks` and `anomalies`.

The fields are the same whichever engine runs: with the C++ engine, C++ computes the core features and the backend adds the rest in
Python ([components.md](../architecture/components.md#c-analytics-engine--cpp_engine)). Analytics state is per session, so two sessions
replaying the same rows get the same values. `trade_*` fields appear only when the snapshot carries trade data.

Custom alert rules (`/alerts/rules`) compare against these values as they are, so a `spoofing_risk` threshold is on the 0–1 scale.
