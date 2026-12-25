# Getting started

Two ways to run Genesis 2025: the whole stack in Docker, or the backend locally for development.

## Prerequisites

- Docker Desktop (Compose v2)
- Node.js 20+ and npm, for the frontend
- Python 3.11+, for running the backend or the ML scripts outside Docker
- The dataset at `data/l2_clean.csv`, for replay mode ([data.md](data.md))

## Option A — Docker (recommended)

```bash
# 1. Configure secrets (from the repo root)
cp backend/.env.example backend/.env
#    Then edit backend/.env and set SECRET_KEY:
python -c "import secrets; print(secrets.token_hex(32))"

# 2. Build and start the four services
cd backend
docker compose up -d --build        # timescaledb, market-ingestor, backend (add --profile cpp for the optional C++ engine)

# 3. Load the market data into TimescaleDB (once; it takes a while)
cd ..
./scripts/init_database.sh          # Windows: powershell -ExecutionPolicy Bypass -File scripts/init_database.ps1

# 4. Start the frontend
cd frontend
npm install
npm run dev                         # http://localhost:5173
```

> ⚠️ The DeepLOB model was retrained on the repaired data on 2026-12-16, but treat its predictions as a weak signal, not a
> forecast: 61.3% validation accuracy vs 57.8% for always predicting "neutral" ([ml/README.md](../../ml/README.md)).

Then open http://localhost:5173, register an account and go to the Dashboard.

| Check | Command |
|---|---|
| Containers are up | `docker compose ps` (from `backend/`) |
| Backend is alive | `curl http://localhost:8000/health` (HTTP 503 with `issues` when a database is unreachable) |
| Backend logs | `docker compose logs -f backend` |
| API docs | http://localhost:8000/docs |

## Option B — backend locally, infrastructure in Docker

Use this for backend development, since you get `--reload`.

```bash
cd backend
docker compose up -d timescaledb market-ingestor
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt                 # pinned runtime deps + test tools
pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu
uvicorn app.main:app --reload --port 8000
```

`backend/.env` defaults point at `127.0.0.1:5433` (TimescaleDB), `localhost:50051` (C++) and `localhost:6000` (ingestor).
The C++ engine is off by default (`USE_CPP_ENGINE=false`); to try it, start `cpp_engine` and set `USE_CPP_ENGINE=true`. Without the database, auth and replay won't work, but the
unit tests still do.

## Live mode

LIVE mode streams real Binance spot depth through the ingestor. Switch to it from the Dashboard's mode control, or call
`POST /mode` with `{"mode": "LIVE", "symbol": "BTCUSDT"}`. This needs outbound internet access to `stream.binance.com:9443`.
LIVE has known accuracy issues (P1-5, P2-4).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Backend exits with `SECRET_KEY environment variable is not set` | Set `SECRET_KEY` in `backend/.env` |
| `UnicodeEncodeError` on Windows | Fixed (P4-8): the backend and ingestor switch stdout/stderr to UTF-8 at startup. If a script that doesn't import `app` still crashes, run it with `PYTHONIOENCODING=utf-8` |
| Every API call returns 401 | Log in first. The cookie is httpOnly, and fetches must use `credentials: "include"` |
| CORS error in the browser | The frontend origin must be `FRONTEND_URL`, `localhost:5173` or `127.0.0.1:5173` |
| Replay never starts | Database empty, or the pool is exhausted (10 sessions max, P3-1). Check `GET /db/health` |
| MarketPredict shows nothing in Docker | Compose mounts `../data` read-only at `/data`; check that `data/l2_clean.csv` exists on the host |
| `engine: python` in `/engine/status` | Expected: Python is the default. With `USE_CPP_ENGINE=true` it means the C++ engine isn't reachable; check `docker compose logs cpp-analytics` |
