# API reference

All 59 HTTP and WebSocket routes the backend serves. Each row comes from the route's code and the first line of its
docstring. When you add or change a route, give it a docstring and update this table.

- **Base URL:** `http://localhost:8000`. Swagger UI is at `/docs` and the schema at `/openapi.json`.
- **Auth:** every route not marked *public* needs the `access_token` httpOnly cookie that `POST /auth/login` sets.
  Without it the middleware in `backend/app/main.py` returns `401`. Browsers must send credentials
  (`fetch(..., {credentials: "include"})`).
- **CORS:** only `FRONTEND_URL`, `http://localhost:5173` and `http://127.0.0.1:5173` are allowed, with credentials.
- **Rate limit:** 100 requests per minute per client IP (slowapi).
- **Errors:** many handlers return `200` with `{"status": "error", "message": ...}` rather than an HTTP error code.
  Check the `status` field.
- **Sessions:** a `session_id` is created by the first WebSocket connect to `/ws/{session_id}`. Every `/replay/*`,
  `/strategy/{session_id}/*` and `/alerts/*/{session_id}` call needs that session to exist. Sessions aren't tied to a user yet
  (FIX_PLAN P3-2).

## Market

Source: `backend/app/api/market.py`

| Method | Path | Description |
|---|---|---|
| GET | `/features` | Return the process-wide buffer of recent processed snapshots (all sessions) |
| POST | `/mode` | Switch the global data mode (REPLAY | LIVE | SIMULATION). LIVE also tells the ingestor which symbol to stream. Global for all users (see FIX_PLAN P3-3) |
| GET | `/snapshot/latest` | Return the most recent processed snapshot, or {} if none |

## WebSocket

Source: `backend/app/api/websocket.py`

| Method | Path | Description |
|---|---|---|
| WS | `/ws/{session_id}` | WebSocket endpoint with session support |

## Replay

Source: `backend/app/api/replay.py`

| Method | Path | Description |
|---|---|---|
| POST | `/replay/{session_id}/goback/{seconds}` | Rewind a session's replay by N seconds |
| GET | `/replay/{session_id}/metadata` | Return dataset bounds (row count, min/max ts) and timeline markers for the replay scrubber |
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
| GET | `/sessions` | Get all active sessions |
| DELETE | `/sessions/{session_id}` | Delete a specific session and cleanup resources |

## Strategy

Source: `backend/app/api/strategy.py`

| Method | Path | Description |
|---|---|---|
| POST | `/strategy/reset` | Reset strategy for default session (backward compatibility) |
| POST | `/strategy/start` | Start strategy for default session (backward compatibility) |
| POST | `/strategy/stop` | Stop strategy for default session (backward compatibility) |
| GET | `/strategy/{session_id}/config` | Return every strategy's current parameters for a session |
| POST | `/strategy/{session_id}/config` | Update per-strategy parameters (body: {strategy_name: {param: value}}) |
| POST | `/strategy/{session_id}/profile` | Save or load a named strategy-parameter profile (body: {"action": "save"|"load", "name": ...}). Name is not validated yet (see FIX_PLAN P3-4) |
| POST | `/strategy/{session_id}/reset` | Reset the paper trading strategy for a session |
| POST | `/strategy/{session_id}/start` | Start the paper trading strategy for a session |
| POST | `/strategy/{session_id}/stop` | Stop the paper trading strategy for a session and generate CSV report |

## Reports

Source: `backend/app/api/reports.py`

| Method | Path | Description |
|---|---|---|
| GET | `/reports` | List all generated CSV reports with parsed statistics |
| GET | `/reports/download/{filename}` | Download a specific CSV report |

## Anomalies

Source: `backend/app/api/anomalies.py`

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
| GET | `/alerts/history` | Get the process-wide engine alert audit log (all sessions; filter with ?session_id=), newest last |
| GET | `/alerts/history/{session_id}` | Return a session's triggered custom-alert history |
| POST | `/alerts/rules` | Create a custom threshold rule (body: session_id, metric_name, operator, threshold_value) |
| DELETE | `/alerts/rules/{session_id}` | Delete all custom alert rules for a session |
| GET | `/alerts/rules/{session_id}` | List a session's custom alert rules |
| GET | `/alerts/stats` | Get alert statistics and counts across all sessions |

## Trades

Source: `backend/app/api/trades.py`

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
| GET | `/lab/correlations` | Return the correlation matrix of microstructure indicators over the last 100 snapshots |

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
| GET | `/health` | Health check endpoint for load balancers and monitoring *(public)* |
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

On the first connection for a `session_id`, the server creates the session and starts its tasks:
- **REPLAY mode:** `session_replay_loop` streams rows from `l2_orderbook` in TimescaleDB.
- **REPLAY mode, session id containing `model-test`:** `session_csv_replay_loop` streams `REPLAY_CSV_PATH` instead. This is what the MarketPredict page uses.
- **LIVE mode:** the session receives the ingestor feed through `live_data_dispatcher`.

The client doesn't need to send anything. Text it does send is logged and ignored.

| Server → client `type` | When | Payload |
|---|---|---|
| `history` | Once, on connect | `data`: list of the session's buffered processed snapshots; `session_id` |
| `snapshot` | Every processed snapshot | The processed snapshot's fields at the top level (see below) |
| `trade_event` | A strategy opened or closed a position | `data`: the trade event |
| `custom_alerts` | One or more user alert rules fired | `data`: list of triggered alerts |

A processed snapshot has these fields:

| Group | Fields |
|---|---|
| Book | `timestamp`, `bids` and `asks` (`[[price, volume], ...]`, 10 levels), `best_bid`, `best_ask`, `q_bid`, `q_ask`, `mid_price`, `spread` |
| Microstructure | `ofi` (−1..1), `obi` (−1..1), `microprice`, `divergence`, `directional_prob` (percent), `vpin`, `volatility_10s`, `volatility_60s`, `volatility_300s`, `garch_volatility`, `volume_volatility` |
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
