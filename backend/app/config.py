"""Backend configuration: environment variables and filesystem paths.

Every tunable that used to sit at the top of the old monolithic main.py lives here.
Values are read once, at import time, after loading ``backend/.env``.
See docs/reference/configuration.md for the full list (including the variables read
directly by app.core.security, app.core.database and app.core.db_pool).
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# --------------------------------------------------
# Paths
# --------------------------------------------------
BACKEND_DIR = Path(__file__).resolve().parent.parent   # backend/
REPO_ROOT = BACKEND_DIR.parent                          # repository root (local dev); "/" inside Docker

load_dotenv(BACKEND_DIR / ".env")

# Generated trade reports and saved strategy profiles.
REPORTS_DIR = Path(os.getenv("REPORTS_DIR", BACKEND_DIR / "reports"))

# Market data. The dataset is large and git-ignored; see data/README.md.
DATA_DIR = Path(os.getenv("DATA_DIR", REPO_ROOT / "data"))
REPLAY_CSV_PATH = Path(os.getenv("REPLAY_CSV_PATH", DATA_DIR / "l2_clean.csv"))

# ML artefacts (DeepLOB model source + checkpoints). A local checkout keeps them in <repo>/ml;
# the Docker image copies them to /app/ml (= BACKEND_DIR/ml). The first existing one wins.
ML_DIR_CANDIDATES = [REPO_ROOT / "ml", BACKEND_DIR / "ml"]

# --------------------------------------------------
# Services
# --------------------------------------------------
# Off by default (FIX_PLAN P2-10): end to end the C++ path is ~2x slower than pure Python, because the gRPC
# round trip costs more than the core it replaces. See backend/scripts/benchmark/engine_end_to_end.py.
USE_CPP_ENGINE = os.getenv("USE_CPP_ENGINE", "false").lower() == "true"
CPP_ENGINE_HOST = os.getenv("CPP_ENGINE_HOST", "localhost")
CPP_ENGINE_PORT = int(os.getenv("CPP_ENGINE_PORT", "50051"))
MARKET_INGESTOR_HOST = os.getenv("MARKET_INGESTOR_HOST", "localhost")
MARKET_INGESTOR_PORT = os.getenv("MARKET_INGESTOR_PORT", "6000")

# --------------------------------------------------
# Buffers and queues
# --------------------------------------------------
MAX_BUFFER_SIZE = int(os.getenv("MAX_BUFFER_SIZE", "100"))
RAW_QUEUE_SIZE = int(os.getenv("RAW_QUEUE_SIZE", "2000"))
REPLAY_BATCH_SIZE = int(os.getenv("REPLAY_BATCH_SIZE", "500"))
BACKPRESSURE_THRESHOLD = int(os.getenv("BACKPRESSURE_THRESHOLD", "1500"))  # 75% of queue size

# --------------------------------------------------
# Sessions and access control (FIX_PLAN P3-1 / P3-2)
# --------------------------------------------------
# Most sessions one user may hold at once. When a user opens a new session at the cap, their
# least recently active sessions that have no open WebSocket are ended to make room; if every
# session still has a socket, the new WebSocket is closed with code 1008.
MAX_SESSIONS_PER_USER = int(os.getenv("MAX_SESSIONS_PER_USER", "5"))
# A session with no open WebSocket for this long is ended by the periodic cleanup task.
SESSION_DETACHED_TTL_SECONDS = int(os.getenv("SESSION_DETACHED_TTL_SECONDS", "1800"))
# How long a "this user still exists" answer is cached; a deleted account loses access within this time (FIX_PLAN P3-9)
USER_CHECK_TTL_SECONDS = float(os.getenv("USER_CHECK_TTL_SECONDS", "60"))
# Browser origins allowed to call the API (CORS) and to open the WebSocket.
ALLOWED_ORIGINS = {
    os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/"),
    "http://localhost:5173",
    "http://127.0.0.1:5173",
}

# --------------------------------------------------
# Custom alert rules
# --------------------------------------------------
# A rule that keeps matching fires (and is written to custom_alert_history) at most once per
# this many seconds per session. 0 disables the cooldown.
ALERT_COOLDOWN_SECONDS = float(os.getenv("ALERT_COOLDOWN_SECONDS", "30"))

# --------------------------------------------------
# Analytics worker pool
# --------------------------------------------------
# Threads that run the blocking per-snapshot work (C++ gRPC call, Python analytics,
# DeepLOB forward/backward) off the event loop. Each session still processes its
# snapshots one at a time, in order (FIX_PLAN P4-2).
ANALYTICS_WORKERS = max(1, int(os.getenv("ANALYTICS_WORKERS", "4")))

# --------------------------------------------------
# DeepLOB inference
# --------------------------------------------------
# torch intra-op threads for inference (0 = torch's default, one per core it can see). DeepLOB is small:
# 2 threads is ~as fast as any count, and torch's default ignores Docker CPU limits, so in the 2-CPU
# backend container it oversubscribed and averaged ~49 ms per prediction instead of ~1 ms (FIX_PLAN P7-13).
INFERENCE_THREADS = max(0, int(os.getenv("INFERENCE_THREADS", "2")))
# Saliency (the Microstructure Lab's "top features") needs a backward pass that costs ~2x the forward pass.
# Compute it at most this often per session; predictions in between reuse the last top features.
SALIENCY_INTERVAL_SECONDS = max(0.0, float(os.getenv("SALIENCY_INTERVAL_SECONDS", "1.0")))
