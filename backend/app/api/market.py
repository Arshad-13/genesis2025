"""Market data mode (LIVE/REPLAY) and the latest-snapshot views."""
import logging

import grpc
from fastapi import APIRouter

from app.config import MARKET_INGESTOR_HOST, MARKET_INGESTOR_PORT
from app.grpc_stubs import live_pb2, live_pb2_grpc
from app.state import data_buffer, runtime

router = APIRouter(tags=["Market"])
logger = logging.getLogger(__name__)



@router.post("/mode")
async def set_mode(payload: dict):

    """Switch the global data mode (REPLAY | LIVE | SIMULATION). LIVE also tells the ingestor which symbol to stream. Global for all users (see FIX_PLAN P3-3)."""
    mode = payload.get("mode")
    symbol = payload.get("symbol")
    source = payload.get("source", "BINANCE")

    if mode not in ["REPLAY", "LIVE", "SIMULATION"]:
        return {"status": "error", "message": "Invalid mode"}

    runtime.mode = mode

    if mode == "LIVE":
        runtime.active_symbol = symbol or "BTCUSDT"
        runtime.active_source = source
        
        # Notify market_ingestor about symbol change
        try:
            async with grpc.aio.insecure_channel(f"{MARKET_INGESTOR_HOST}:{MARKET_INGESTOR_PORT}") as channel:
                stub = live_pb2_grpc.LiveFeedServiceStub(channel)
                response = await stub.ChangeSymbol(
                    live_pb2.ChangeSymbolRequest(symbol=runtime.active_symbol)
                )
                if not response.success:
                    logger.warning(f"Failed to change symbol in market_ingestor: {response.message}")
        except Exception as e:
            logger.error(f"Error communicating with market_ingestor: {e}")
    else:
        runtime.active_symbol = None
        runtime.active_source = None

    logger.info(f"Switched MODE={runtime.mode}, SYMBOL={runtime.active_symbol}")
    return {
        "status": "success",
        "mode": runtime.mode,
        "symbol": runtime.active_symbol,
        "source": runtime.active_source
    }

@router.get("/features")
def get_features():
    """Return the process-wide buffer of recent processed snapshots (all sessions)."""
    return data_buffer.get_all()

@router.get("/snapshot/latest")
def get_latest_snapshot():
    """Return the most recent processed snapshot, or {} if none."""
    return data_buffer.get_latest() or {}
