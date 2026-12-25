You are working on **Genesis 2025**, a market-surveillance and paper-trading platform for crypto limit order books.
It replays historical L2 data from TimescaleDB, or streams it live from Binance, computes microstructure features
in a C++ engine with a Python fallback, runs a DeepLOB model for 3-class price-direction prediction, runs four paper-trading
strategies, detects manipulation patterns and streams everything to a React dashboard over WebSocket.

**Before you trust any number the system produces, read `docs/FIX_PLAN.md`.** The dataset and DB were repaired on
2026-12-15, and DeepLOB was retrained on the repaired data on 2026-12-16 (P1-4, P5-2). Treat its predictions as a weak
signal, not a forecast: served fold 5 has 61.3% validation accuracy vs 57.8% for always "neutral", macro-F1 0.481 (`ml/README.md`).

## Architecture
```
Binance WS → market_ingestor (gRPC :6000) ─┐
TimescaleDB (:5433) ←→ backend (FastAPI :8000) ←→ cpp_engine (gRPC :50051, optional; off by default, Python engine used)
                         └─ REST + WS /ws/{session_id} → frontend (React + Vite :5173)
```
Per-session pipeline in `backend/app/services/pipeline.py`: feeder → `raw_snapshot_queue` → analytics worker
(engine → DeepLOB → strategies → custom alerts) → `processed_snapshot_queue` → broadcaster → WebSocket.

Full docs: `docs/README.md` (architecture, guides, API, configuration, data model).

## Key files (read in priority order)
| # | File | Lines | Contains |
|---|---|---|---|
| 1 | `backend/app/state.py` | 58 | Every shared singleton + `RuntimeState` (live symbol, engine mode, C++ client; `mode` is a summary of per-session modes), alert audit log, analytics thread pool |
| 2 | `backend/app/services/pipeline.py` | 445 | Replay/CSV/live feeders, analytics worker, broadcaster, live gRPC loop |
| 3 | `backend/app/services/analytics/core.py` | 1368 | Python `AnalyticsEngine` (central node), `AlertManager`, `TradeClassifier`, `DataValidator`, anomaly detectors |
| 4 | `backend/app/main.py` | 205 | App, lifespan, unified CORS+auth middleware, router registration |
| 5 | `backend/app/config.py` | 47 | All env settings and paths |
| 6 | `backend/app/services/inference.py` | 311 | DeepLOB loading (`ML_DIR_CANDIDATES`), per-session 100-snapshot windows, saliency |
| 7 | `backend/app/services/strategy.py` | 392 | 4 strategies + `PortfolioEngine` |
| 8 | `backend/app/services/sessions.py` | 169 | `UserSession` state machine, `SessionManager` |
| 9 | `backend/app/services/analytics/processor.py` | 103 | C++ → Python failover |
| 10 | `backend/app/api/*.py` | — | One router per area (auth, websocket, replay, sessions, market, strategy, reports, anomalies, alerts, trades, lab, monitoring) |
| 11 | `backend/app/core/{security,db_pool,database}.py` | — | JWT/bcrypt, asyncpg pool (market data), SQLAlchemy (users and alerts) |
| 12 | `market_ingestor/{main,binance_depth}.py` | 165/92 | gRPC server, Binance depth client |
| 13 | `cpp_engine/src/analytics_engine.cpp` | 305 | C++ features and anomaly rules |
| 14 | `ml/src/model.py` | 106 | DeepLOB: (N,1,100,40) → 3 classes (0 down, 1 neutral, 2 up) |
| 15 | `proto/*.proto` | — | gRPC contracts (source of truth) |
| 16 | `backend/docker-compose.yml` | — | 4 services, all built from the repo root |

## Critical rules (MUST FOLLOW)
1. **Never commit `.env`** or any secret. `SECRET_KEY` comes from the environment and is validated at startup.
2. **No tokens in localStorage.** Auth uses the httpOnly `access_token` cookie, so every `fetch()` needs `credentials: 'include'`.
3. **Shared state lives in `app/state.py`.** Import singletons from there and read `runtime.mode` etc. at call time. Never copy them into module globals.
4. **Settings and paths live in `app/config.py`.** No hard-coded relative paths: the cwd differs between local runs, tests and Docker.
5. **Endpoints go in `app/api/<area>.py`** as `@router.*` with a docstring. Put logic in `app/services/`, and update `docs/reference/api.md`.
6. **Auth on all HTTP endpoints** except `PUBLIC_PATHS` (`/auth/login`, `/auth/register`, `/health`, `/docs`, `/openapi.json`, `/redoc`). The WebSocket authenticates its own handshake (cookie or Bearer token) and closes with 1008 on refusal. Routes that take a session id must look it up with `get_owned_session` (404 for missing *or* foreign sessions).
7. **CORS is unified.** A single `cors_auth_middleware` handles CORS and auth. Don't add Starlette `CORSMiddleware`.
8. **`SafeDataBuffer`** (`app/services/buffers.py`) for any buffer shared between tasks or threads (e.g. `session.data_buffer`, read by API threads). Never use a raw list.
9. **Docker service names** (`timescaledb`, `cpp-analytics`, `market-ingestor`) inside containers, never `localhost`.
10. **Docker builds use the repo root as context.** `COPY` paths are root-relative, and the root `.dockerignore` is the only one.
11. **Run tests after changes:** `cd backend && python -m pytest` (≈249 pass, 5 skip; `tests/requires_services` and the live C++ parity tests (`CPP_PARITY_ADDR=host:port`) are skipped by default). Frontend: `npm run lint` must pass (0 errors, 0 warnings).
12. **Keep the docs true.** Update the matching `docs/` page in the same change. Add new bugs to `docs/FIX_PLAN.md`, and cross items out (`- [x] ~~…~~ — done <date>`) when fixed.

## Domain gotchas
- **CSV layout:** interleaved per level (`bid_price_1, bid_volume_1, bid_price_2, …, ts`), header and rows agree. Always read columns by name; validate with `backend/scripts/data/fix_dataset.py --check`. Binance depth streams have no exchange time: `exchange_ts` is empty.
- **`spoofing_risk` is 0–1** in both engines (fixed in P2-1). `severity` is always lowercase.
- **Analytics state is per session:** each session has its own `AnalyticsEngine`/`SnapshotProcessor` (and its own C++ state, keyed by
  `Snapshot.session_id`). Never share an engine between sessions.
- **Both engines compute the same core features** (OFI, OBI, microprice, gaps, spoofing risk); the backend adds the Python-only
  features after a C++ result, so the snapshot schema is the same either way. A core formula change must be made in
  `core.py` *and* `analytics_engine.cpp`, and the parity fixture re-recorded (`backend/scripts/record_cpp_parity_fixture.py`).
- Core definitions: OFI = Cont-style L1 order-flow imbalance, `clip(ofi/500, −1, 1)`; OBI = level-weighted (bid − ask)/total over the top 5 levels;
  microprice = (bid_q·ask_px + ask_q·bid_px)/(bid_q + ask_q).
  Regimes (`regime`/`regime_label`, KMeans): 0 Calm, 1 Stressed, 2 Execution Hot, 3 Manipulation Suspected; `regime_rule` is a separate rule-based label.

## Docker
```bash
cd backend
docker compose up -d --build   # timescaledb :5433, market-ingestor :6000, backend :8000 (--profile cpp adds cpp-analytics :50051)
docker compose ps
docker compose logs -f backend
```
Load data: `./scripts/init_database.sh` (or `.ps1`) from the repo root. Frontend: `cd frontend && npm run dev`.

## Navigation
- `docs/README.md`: documentation index. `docs/FIX_PLAN.md`: phased defect list.
- `graphify query "question"`: knowledge graph. Code graph regenerated 2026-12-16 for the `backend/app/` layout; refresh with `graphify update . --force` after big refactors.
- `.opencode/skills/`: domain skill files.
- `docs/archive/`: historical write-ups and the 2026-07 audit. Useful context, but not current.
