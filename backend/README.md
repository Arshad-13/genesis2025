# backend/

FastAPI service: sessions, analytics orchestration (C++ engine with Python fallback), DeepLOB inference, paper trading,
auth and the REST/WebSocket API.

```bash
cp .env.example .env                       # set SECRET_KEY
docker compose up -d --build               # full stack (from this directory)
# or run locally against the dockerised infrastructure:
uvicorn app.main:app --reload --port 8000
python -m pytest                           # ~110 tests, no services needed
```

| Path | What |
|---|---|
| `app/` | The application (see [docs/architecture/backend.md](../docs/architecture/backend.md)) |
| `main.py` | Shim so `uvicorn main:app` keeps working |
| `tests/` | pytest suite; `tests/requires_services/` needs live infrastructure |
| `scripts/` | Dataset preparation and loading, `status.py` |
| `reports/` | Generated trade reports (git-ignored) |
| `docker-compose.yml`, `Dockerfile` | The stack; images build from the repo root |
| `requirements.txt`, `requirements-dev.txt` | Pinned runtime dependencies; dev adds the test tools (`pip install -r requirements-dev.txt`) |

API: [docs/reference/api.md](../docs/reference/api.md) · Settings: [docs/reference/configuration.md](../docs/reference/configuration.md)
