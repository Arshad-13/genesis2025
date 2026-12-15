# Development guide

## Repository layout

```
genesis2025/
├── backend/          FastAPI service: app/ package, tests/, scripts/, Dockerfile, docker-compose.yml
├── cpp_engine/       C++17 gRPC analytics engine
├── market_ingestor/  Python gRPC service: Binance depth stream
├── frontend/         React + Vite dashboard
├── ml/               DeepLOB training code (src/) and trained checkpoints (checkpoints/)
├── proto/            gRPC contracts shared by all services (source of truth)
├── scripts/          Repo-level operational scripts (database initialisation)
├── data/             Local datasets (git-ignored except README)
├── docs/             This documentation
├── assets/           Images used by the README
├── AGENTS.md         Rules for AI coding agents working in this repo
└── .dockerignore     Applies to every image (all build from the repo root)
```

Backend internals: [architecture/backend.md](../architecture/backend.md).

## Tests

```bash
cd backend
python -m pytest                            # ~110 tests in ~2 min; no services needed
python -m pytest tests/test_security.py -q  # a single file
python -m pytest tests/requires_services    # needs TimescaleDB, the ingestor and/or a running backend
```

- `tests/conftest.py` sets `SECRET_KEY` and `TEST_AUTH_BYPASS=true`, so the app starts without a database or the C++ engine.
- `tests/synthetic_data.py` generates order-book scenarios for the analytics tests.
- `pytest.ini` uses `asyncio_mode = auto` and skips `requires_services` by default (`norecursedirs`).
- Importing `app` switches stdout/stderr to UTF-8, so emoji output no longer crashes on Windows (P4-8). Scripts that don't import `app` may still need `PYTHONIOENCODING=utf-8`.

Frontend: `cd frontend && npm run build` and `npm run lint` (must have 0 errors; CI fails on errors. 5 `react-hooks/exhaustive-deps` warnings remain, P7-11). There are no frontend unit tests yet.

**CI** (`.github/workflows/ci.yml`) runs the backend tests (Python 3.11), the ingestor tests, the frontend build and lint, and
`docker compose build` on every push to `main` and every pull request.

**Dependencies** are pinned in `backend/requirements.txt` (runtime), `backend/requirements-dev.txt` (adds test tools) and
`market_ingestor/requirements.txt`. torch is pinned in `backend/Dockerfile`. To upgrade, bump a pin, run the tests and the
Docker build, then commit.

## Common tasks

### Add an endpoint
1. Add a handler with a docstring to the matching `backend/app/api/<area>.py`, or create a new module with
   `router = APIRouter(tags=["<Area>"])` and add it to the `include_router` loop in `backend/app/main.py`.
2. Get shared objects from `app.state` and settings from `app.config`. Put logic in `app/services/`.
3. Auth is automatic. Add the path to `PUBLIC_PATHS` in `app/main.py` only if it really must be public.
4. Add a test under `backend/tests/` and a row in [reference/api.md](../reference/api.md).

### Add a setting
Add it to `backend/app/config.py` with a default, then to `backend/.env.example` and [reference/configuration.md](../reference/configuration.md).

### Change a gRPC contract
Edit `proto/*.proto`, regenerate `backend/app/grpc_stubs/` ([reference/data-model.md](../reference/data-model.md#grpc-contracts--proto)),
update both sides and rebuild the images: `cd backend && docker compose build`.

### Retrain the model
See [architecture/components.md](../architecture/components.md#deeplob-model--ml). Do Phase 1 of the fix plan first.

### Build the images
```bash
cd backend
docker compose build                 # all three images; the context is the repo root
docker compose build backend         # one image
```
Every Dockerfile's `COPY` paths are relative to the repo root (for example `COPY backend/ .` and `COPY proto/live.proto ...`).
The root `.dockerignore` keeps `data/`, `frontend/`, `node_modules` and `.git` out of the context.

## Conventions

- **Secrets:** never commit `.env` files, keys or credentials. `SECRET_KEY` must come from the environment.
- **Auth:** JWT stays in the httpOnly cookie. Don't return tokens in response bodies or store them in `localStorage`.
- **Shared state:** use `SafeDataBuffer` for anything that several tasks read and write concurrently.
- **Service hostnames:** inside Docker, use compose service names (`timescaledb`, `cpp-analytics`, `market-ingestor`), never `localhost`.
- **Docs:** update the relevant page in `docs/` in the same change. Record found bugs and finished fixes in [FIX_PLAN.md](../FIX_PLAN.md).
- **Commits:** work on a branch, and keep the refactors separate from behaviour changes.
