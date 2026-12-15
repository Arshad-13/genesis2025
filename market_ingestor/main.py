"""Market ingestor: gRPC LiveFeedService that streams Binance top-20 depth snapshots to the backend."""
import sys

# Before anything prints: UTF-8 stdout/stderr, so emoji or non-ASCII symbols in messages can't
# raise UnicodeEncodeError on a cp1252 Windows console or pipe (FIX_PLAN P4-8).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # replaced stream without reconfigure(); leave it alone
        pass

import asyncio  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402

import grpc  # noqa: E402

from binance_depth import BinanceDepthClient  # noqa: E402
from rpc_stubs import live_pb2, live_pb2_grpc  # noqa: E402

# Snapshots buffered while no backend is consuming. At the 100 ms stream rate, 1000 is ~100 s.
DEFAULT_QUEUE_MAXSIZE = 1000


def queue_maxsize_from_env() -> int:
    """INGESTOR_QUEUE_MAXSIZE (default 1000). Must be a positive integer: the queue is always bounded."""
    raw = os.getenv("INGESTOR_QUEUE_MAXSIZE", "").strip()
    if not raw:
        return DEFAULT_QUEUE_MAXSIZE
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"INGESTOR_QUEUE_MAXSIZE must be an integer, got {raw!r}") from None
    if value < 1:
        raise ValueError(f"INGESTOR_QUEUE_MAXSIZE must be >= 1, got {value}")
    return value


class SmartQueue:
    """Bounded queue for LIVE snapshots that drops the OLDEST item when full (FIX_PLAN P4-6).

    The producer (the Binance client) never blocks and memory stays bounded while no backend
    is consuming; when one connects it gets the freshest data the queue still holds.
    """
    def __init__(self, maxsize=DEFAULT_QUEUE_MAXSIZE):
        if maxsize < 1:
            raise ValueError("SmartQueue must be bounded (maxsize >= 1)")
        self.queue = asyncio.Queue(maxsize=maxsize)
        self.maxsize = maxsize
        self.dropped_count = 0
        self.last_drop_time = None
        self.consecutive_drops = 0
        self._last_drop_log = 0.0

    async def put_smart(self, item):
        """Enqueue without blocking. If the queue is full, evict the oldest item first.

        Returns True if nothing was dropped, False if an old item was evicted to make room.
        """
        dropped = False
        while True:
            try:
                self.queue.put_nowait(item)
                break
            except asyncio.QueueFull:
                try:
                    self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    continue
                dropped = True
                self.dropped_count += 1
                self.consecutive_drops += 1
                self.last_drop_time = time.time()
        if not dropped:
            self.consecutive_drops = 0
        elif time.time() - self._last_drop_log >= 10:
            self._last_drop_log = time.time()
            print(f"[MARKET_INGESTOR] Queue full ({self.maxsize}); dropping oldest snapshots "
                  f"(total dropped: {self.dropped_count})")
        return not dropped

    async def get(self):
        """Get item from queue"""
        return await self.queue.get()

    def empty(self):
        """Check if queue is empty"""
        return self.queue.empty()

    def get_nowait(self):
        """Get item without waiting"""
        return self.queue.get_nowait()

    def qsize(self):
        """Get current queue size"""
        return self.queue.qsize()

    def get_stats(self):
        """Get queue statistics"""
        return {
            "queue_size": self.queue.qsize(),
            "max_size": self.maxsize,
            "utilization_percent": (self.queue.qsize() / self.maxsize) * 100,
            "total_dropped": self.dropped_count,
            "consecutive_drops": self.consecutive_drops,
            "last_drop_ago_seconds": time.time() - self.last_drop_time if self.last_drop_time else None
        }


class LiveFeedServicer(live_pb2_grpc.LiveFeedServiceServicer):
    def __init__(self):
        self.queue = SmartQueue(maxsize=queue_maxsize_from_env())  # bounded, drops oldest (P4-6)
        self.current_client = None
        self.current_symbol = None
        self.current_task = None  # Track the streaming task
        self._lock = asyncio.Lock()  # Protect concurrent _start_client / StreamSnapshots

    async def ChangeSymbol(self, request, context):
        """Change the symbol being streamed"""
        try:
            symbol = request.symbol.upper()
            print(f"[MARKET_INGESTOR] Changing symbol to {symbol}")
            async with self._lock:
                await self._start_client(symbol)
            
            return live_pb2.ChangeSymbolResponse(
                success=True,
                message=f"Successfully switched to {symbol}"
            )
        except Exception as e:
            print(f"[MARKET_INGESTOR] Error changing symbol: {e}")
            return live_pb2.ChangeSymbolResponse(
                success=False,
                message=f"Failed to change symbol: {str(e)}"
            )

    async def _start_client(self, symbol):
        """Start a new Binance client for the given symbol (caller must hold self._lock)"""
        if self.current_task and not self.current_task.done():
            # Stop existing client streaming task
            self.current_task.cancel()
            try:
                await self.current_task
            except asyncio.CancelledError:
                pass
            print("[MARKET_INGESTOR] Cancelled previous streaming task")

        self.current_symbol = symbol.lower()
        self.current_client = BinanceDepthClient(self.current_symbol)

        # Clear the queue of old data
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        # Start streaming
        self.current_task = asyncio.create_task(self.current_client.stream(self.queue))
        print(f"[MARKET_INGESTOR] Started streaming {symbol}")

    async def StreamSnapshots(self, request, context):
        # Default to BTCUSDT if no specific symbol requested
        async with self._lock:
            if not self.current_client:
                await self._start_client("BTCUSDT")
            
        while True:
            try:
                snap = await asyncio.wait_for(self.queue.get(), timeout=1.0)
                
                yield live_pb2.LiveSnapshot(
                    source="BINANCE",
                    symbol=snap["symbol"],
                    exchange_ts=snap["exchange_ts"],  # empty: not provided by the depth stream
                    ingest_ts=snap["received_ts"],     # when the message arrived from Binance (UTC)
                    bids=[
                        live_pb2.PriceLevel(price=p, volume=v)
                        for p, v in snap["bids"]
                    ],
                    asks=[
                        live_pb2.PriceLevel(price=p, volume=v)
                        for p, v in snap["asks"]
                    ],
                    mid_price=snap["mid_price"]
                )
            except asyncio.TimeoutError:
                # Send heartbeat or continue
                continue
            except Exception as e:
                print(f"[MARKET_INGESTOR] Stream error: {e}")
                break



async def serve():
    server = grpc.aio.server()
    servicer = LiveFeedServicer()

    live_pb2_grpc.add_LiveFeedServiceServicer_to_server(
        servicer, server
    )

    server.add_insecure_port("[::]:6000")
    await server.start()
    print(f"[MARKET_INGESTOR] gRPC server started on port 6000 (queue max {servicer.queue.maxsize})")

    try:
        await server.wait_for_termination()
    except asyncio.CancelledError:
        print("[MARKET_INGESTOR] Shutting down...")
        await server.stop(grace=5)
        await asyncio.sleep(0.5)
        print("[MARKET_INGESTOR] Shutdown complete")


if __name__ == "__main__":
    print("[MARKET_INGESTOR] Starting market data ingestor...")
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
