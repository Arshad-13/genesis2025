# Configuration

All configuration comes from environment variables. The backend loads `backend/.env` at startup (template:
`backend/.env.example`; never commit `.env`). Inside Docker, `backend/docker-compose.yml` sets the service hostnames.

## Backend — required

| Variable | Read in | Notes |
|---|---|---|
| `SECRET_KEY` | `app/core/security.py` | JWT signing key. **The app refuses to start** if it's missing, empty or the placeholder. Generate one: `python -c "import secrets; print(secrets.token_hex(32))"` |

## Backend — databases

| Variable | Default | Read in | Notes |
|---|---|---|---|
| `DATABASE_URL` | unset | `app/core/database.py` | SQLAlchemy URL for users and alert rules. If unset, auth endpoints don't work. Docker uses `postgresql+psycopg://…@timescaledb:5432/…` |
| `DB_HOST` | `127.0.0.1` | `app/core/db_pool.py` | asyncpg pool for `l2_orderbook` (`timescaledb` in Docker) |
| `DB_PORT` | `5433` | 〃 | Host port; `5432` inside the compose network |
| `DB_NAME` | `trading_hub` | 〃 | |
| `DB_USER` / `DB_PASSWORD` | `postgres` / `postgres` | 〃 | Change them outside local dev |
| `DB_POOL_MIN_SIZE` / `DB_POOL_MAX_SIZE` | `2` / `10` | 〃 | DB replay borrows a connection only for each batch query |
| `DB_POOL_TIMEOUT` / `DB_COMMAND_TIMEOUT` | `30` / `60` | 〃 | Seconds |
| `DB_MAX_RETRIES` / `DB_RETRY_DELAY` | `3` / `1.0` | 〃 | Connection retry policy |

## Backend — services

| Variable | Default | Notes |
|---|---|---|
| `USE_CPP_ENGINE` | `false` | `true` sends the core analytics to the C++ service (`docker compose --profile cpp`). Measured ~2× slower end to end (FIX_PLAN P2-10) |
| `CPP_ENGINE_HOST` / `CPP_ENGINE_PORT` | `localhost` / `50051` | `cpp-analytics` in Docker |
| `MARKET_INGESTOR_HOST` / `MARKET_INGESTOR_PORT` | `localhost` / `6000` | `market-ingestor` in Docker |
| `FRONTEND_URL` | `http://localhost:5173` | Added to the CORS and WebSocket-Origin allow-list (with `localhost:5173` and `127.0.0.1:5173`) |

All in `app/config.py`.

## Backend — sessions

| Variable | Default | Notes |
|---|---|---|
| `MAX_SESSIONS_PER_USER` | `5` | Sessions one user may hold. At the cap, the user's least recently active sessions without a WebSocket are ended; if every session has one, the new WebSocket is closed with 1008 |
| `USER_CHECK_TTL_SECONDS` | `60` | How long "this user still exists" is cached; a deleted account loses access within this time |
| `SESSION_DETACHED_TTL_SECONDS` | `1800` | A session with no open WebSocket for this long is ended by the 5-minute cleanup task (its strategy and model state go with it) |

## Backend — paths

| Variable | Default | Notes |
|---|---|---|
| `REPORTS_DIR` | `backend/reports` | Per-user trade CSV reports (`users/<id>/`) and strategy profiles (`users/<id>/profiles/`). Files directly in this folder (written before 2026-12-15) are no longer served |
| `DATA_DIR` | `<repo>/data` | |
| `REPLAY_CSV_PATH` | `$DATA_DIR/l2_clean.csv` | CSV replay for `model-test` sessions. Compose sets `/data/l2_clean.csv` and mounts the repo's `data/` there read-only |

The model checkpoints are found automatically in `<repo>/ml/checkpoints` (local) or `/app/ml/checkpoints` (Docker).

## Backend — buffers and queues

| Variable | Default | Notes |
|---|---|---|
| `MAX_BUFFER_SIZE` | `100` | Recent processed snapshots kept per session (WebSocket history, `/features`, `/anomalies`, `/lab`) |
| `RAW_QUEUE_SIZE` | `2000` | LIVE ingest queue |
| `REPLAY_BATCH_SIZE` | `500` | Rows per DB replay fetch |
| `BACKPRESSURE_THRESHOLD` | `1500` | Above this queue depth, DB replay **drops** the snapshot and pauses 0.5 s |
| `ANALYTICS_WORKERS` | `4` | Threads that run the blocking per-snapshot work (C++ call, Python analytics, DeepLOB) off the event loop. Each session still processes its snapshots one at a time, in order |
| `INFERENCE_THREADS` | `2` | torch intra-op threads for DeepLOB inference (`0` = torch's default, one per core it sees). torch ignores Docker CPU limits, so its default oversubscribed the 2-CPU backend container (FIX_PLAN P7-13) |
| `SALIENCY_INTERVAL_SECONDS` | `1.0` | Compute the saliency "top features" (a backward pass, ~2× the forward cost) at most this often per session; predictions in between reuse the last ones. `0` = every prediction |

## Backend — custom alerts

| Variable | Default | Notes |
|---|---|---|
| `ALERT_COOLDOWN_SECONDS` | `30` | A matching custom rule fires, and is written to `custom_alert_history`, at most once per this many seconds per session. `0` disables the cooldown |

## Backend — optional integrations

| Variable | Notes |
|---|---|
| `S3_BUCKET_NAME`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` (`us-east-1`) | Upload trade reports to S3 (`app/services/reports.py`). Without them, reports are only stored locally |
| `ALGORITHM` (`HS256`), `ACCESS_TOKEN_EXPIRE_MINUTES` (`1440`) | JWT settings |
| `TEST_AUTH_BYPASS` | **Tests only.** `true` skips auth (HTTP and WebSocket; callers without a token act as user `0`) and the DB and C++ connections at startup. Never set it in a deployment |

## Market ingestor

| Variable | Default | Notes |
|---|---|---|
| `INGESTOR_MAX_SYMBOLS` | `10` | Most symbols the ingestor streams at once (one Binance connection each); `SetSymbols` with more is refused |
| `INGESTOR_QUEUE_MAXSIZE` | `1000` | Snapshots buffered while the backend isn't consuming (about 100 s at 100 ms). When full, the oldest is dropped. Must be ≥ 1 |

## docker-compose

`backend/docker-compose.yml` reads `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` (defaults `postgres` / `postgres` /
`trading_hub`) and `SECRET_KEY` from the shell or `backend/.env`, and passes them to the containers.

## Frontend (Vite, build time)

| Variable | Default | Notes |
|---|---|---|
| `VITE_BACKEND_HTTP` | `http://localhost:8000` | REST base URL |
| `VITE_BACKEND_WS` | `VITE_BACKEND_HTTP` with `http`→`ws`, plus `/ws` | WebSocket base URL; pages append `/<session_id>` |

Put them in `frontend/.env.local`. They're baked into the bundle when `npm run build` runs. Code reads them only through
`frontend/src/config/environment.js` (`import { BACKEND_HTTP, BACKEND_WS } from '../config/environment'`), never `import.meta.env` directly.

## ML scripts

| Variable | Default | Notes |
|---|---|---|
| `GENESIS_DATASET` | `<repo>/data/l2_clean.csv` | Training CSV (`ml/src/paths.py`) |
| `GENESIS_CKPT_DIR` | `<repo>/ml/checkpoints` | Where checkpoints and the scaler are written |

## Database init scripts

`scripts/init_database.{sh,ps1}` read `CSV_PATH` (default `<repo>/data/l2_clean.csv`).
