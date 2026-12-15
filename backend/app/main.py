"""FastAPI application: app object, middleware, router registration and lifecycle.

Run with ``uvicorn app.main:app`` (``uvicorn main:app`` still works through backend/main.py).
Endpoints live in app/api/*, background tasks in app/services/pipeline.py and shared
singletons in app/state.py.
"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from slowapi import Limiter
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address

# Configure logging before importing app modules: some of them log while they initialise
# (e.g. the model loader in app.state).
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

from app import config  # noqa: E402,F401  (loads backend/.env first)
from app.api import (  # noqa: E402
    alerts,
    anomalies,
    auth,
    lab,
    market,
    monitoring,
    replay,
    reports,
    sessions,
    strategy,
    trades,
    websocket,
)
from app.core.database import Base, engine as db_engine  # noqa: E402
from app.core.db_pool import close_all_connections, get_connection_pool  # noqa: E402
from app.services.engine_control import initialize_cpp_engine  # noqa: E402
from app.services.pipeline import live_data_dispatcher, live_grpc_loop  # noqa: E402
from app.state import alert_system, inference_engine, session_manager, strategy_manager  # noqa: E402

logger = logging.getLogger(__name__)

# --------------------------------------------------
# Rate Limiting
# --------------------------------------------------
limiter = Limiter(key_func=get_remote_address, default_limits=["100/minute"])

# --------------------------------------------------
# Application Lifespan
# --------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application startup and shutdown"""
    # Startup
    logger.info("Starting application...")

    if db_engine:
        try:
            Base.metadata.create_all(bind=db_engine)
            logger.info("✅ Database tables verified")
        except Exception as e:
            logger.warning(f"Could not verify/create tables (may already exist): {e}")

    if os.getenv("TEST_AUTH_BYPASS", "").lower() != "true":
        try:
            await get_connection_pool()
            logger.info("✅ Async database pool initialized")
        except Exception as e:
            logger.error(f"Failed to initialize async database pool: {e}")

        initialize_cpp_engine()

    # Start Live Data Dispatcher
    asyncio.create_task(live_data_dispatcher())
    asyncio.create_task(live_grpc_loop())
    
    # Session cleanup task
    async def cleanup_sessions_periodically():
        while True:
            await asyncio.sleep(300)  # Every 5 minutes
            inactive_sids = []
            async with session_manager._lock:
                for sid, session in session_manager.sessions.items():
                    if not session.is_active():
                        inactive_sids.append(sid)
            for sid in inactive_sids:
                logger.info(f"Cleaning up inactive session {sid}")
                await session_manager.delete_session(sid)
                inference_engine.cleanup_session(sid)
                strategy_manager.cleanup_session(sid)
    
    cleanup_task = asyncio.create_task(cleanup_sessions_periodically())
    
    logger.info("Backend started with session management")
    
    yield  # Application runs here
    
    # Shutdown
    logger.info("Shutting down...")
    
    # Cancel cleanup task
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    
    try:
        # Write queued custom-alert history, then stop the writer thread
        await asyncio.to_thread(alert_system.stop)

        # Close database connections
        await asyncio.wait_for(close_all_connections(), timeout=3.0)
        logger.info("Database connections closed")
        
        # Cleanup model resources
        logger.info("Cleaning up model resources...")
        if hasattr(inference_engine, 'model') and inference_engine.model is not None:
            inference_engine.session_buffers.clear()
            if inference_engine.model is not None and hasattr(inference_engine.model, 'cpu'):
                inference_engine.model.cpu()  # Move model off GPU
            
            inference_engine.model = None # Set to None instead of del to avoid AttributeError
        
        import gc
        gc.collect()
        logger.info("Resources cleaned up successfully")
        
    except Exception as e:
        logger.error(f"Error during shutdown: {e}")

# --------------------------------------------------
# FastAPI App
# --------------------------------------------------
app = FastAPI(lifespan=lifespan)
app.state.limiter = limiter

PUBLIC_PATHS = {
    "/auth/login", "/auth/register", "/health", "/docs", "/openapi.json", "/redoc"
}

ALLOWED_ORIGINS = {
    os.getenv("FRONTEND_URL", "http://localhost:5173").rstrip("/"),
    "http://localhost:5173",
    "http://127.0.0.1:5173",
}

@app.middleware("http")
async def cors_auth_middleware(request: Request, call_next):
    origin = request.headers.get("origin", "")

    if request.method == "OPTIONS":
        headers = {
            "Access-Control-Allow-Origin": origin if origin in ALLOWED_ORIGINS else "http://localhost:5173",
            "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Max-Age": "600",
            "X-Debug-Cors": "custom-middleware-active",
        }
        return Response(status_code=200, headers=headers)

    if request.url.path in PUBLIC_PATHS or request.url.path.startswith("/ws/"):
        response = await call_next(request)
    elif os.getenv("TEST_AUTH_BYPASS", "").lower() == "true":
        response = await call_next(request)
    else:
        token = request.cookies.get("access_token")
        if not token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:]

        if not token:
            response = JSONResponse(
                status_code=401,
                content={"detail": "Not authenticated"}
            )
        else:
            from app.api.auth import _verify_token
            payload = _verify_token(token)
            if payload is None:
                response = JSONResponse(
                    status_code=401,
                    content={"detail": "Invalid authentication credentials"}
                )
            else:
                response = await call_next(request)

    response.headers["Access-Control-Allow-Origin"] = origin if origin in ALLOWED_ORIGINS else "http://localhost:5173"
    response.headers["Access-Control-Allow-Credentials"] = "true"
    return response

app.add_middleware(SlowAPIMiddleware)

for _module in (auth, strategy, reports, websocket, replay, sessions, market,
                anomalies, alerts, monitoring, trades, lab):
    app.include_router(_module.router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)
