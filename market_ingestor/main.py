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
import re  # noqa: E402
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

    def discard(self, predicate) -> int:
        """Remove queued items for which ``predicate(item)`` is true, keeping the rest in order."""
        kept, removed = [], 0
        while True:
            try:
                item = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if predicate(item):
                removed += 1
            else:
                kept.append(item)
        for item in kept:
            self.queue.put_nowait(item)
        return removed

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


SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")
DEFAULT_SYMBOL = "BTCUSDT"


def max_symbols_from_env() -> int:
    """INGESTOR_MAX_SYMBOLS (default 10): how many Binance streams may run at once."""
    return max(1, int(os.getenv("INGESTOR_MAX_SYMBOLS", "10")))


class LiveFeedServicer(live_pb2_grpc.LiveFeedServiceServicer):
    """Streams Binance depth for a *set* of symbols (FIX_PLAN P3-7).

    One BinanceDepthClient task per symbol, all feeding the same bounded queue; each snapshot
    carries its symbol, and the backend routes it to the LIVE sessions that asked for it.
    """

    def __init__(self):
        self.queue = SmartQueue(maxsize=queue_maxsize_from_env())  # bounded, drops oldest (P4-6)
        self.max_symbols = max_symbols_from_env()
        self.streams = {}          # SYMBOL -> asyncio.Task running BinanceDepthClient.stream
        self.configured = False    # set by the first SetSymbols / ChangeSymbol
        self._lock = asyncio.Lock()  # serialises changes to self.streams

    @property
    def symbols(self):
        return sorted(self.streams)

    async def SetSymbols(self, request, context):
        """Stream exactly the requested set of symbols (empty stops everything)."""
        wanted = sorted({s.upper() for s in request.symbols})
        bad = [s for s in wanted if not SYMBOL_RE.match(s)]
        if bad:
            return live_pb2.SetSymbolsResponse(success=False, message=f"Invalid symbols: {bad}", symbols=self.symbols)
        if len(wanted) > self.max_symbols:
            return live_pb2.SetSymbolsResponse(
                success=False, message=f"At most {self.max_symbols} symbols (INGESTOR_MAX_SYMBOLS)", symbols=self.symbols)
        async with self._lock:
            await self._set_symbols(wanted)
        return live_pb2.SetSymbolsResponse(success=True, message=f"Streaming {self.symbols}", symbols=self.symbols)

    async def ChangeSymbol(self, request, context):
        """Deprecated single-symbol form of SetSymbols, kept for older backends."""
        symbol = request.symbol.upper()
        if not SYMBOL_RE.match(symbol):
            return live_pb2.ChangeSymbolResponse(success=False, message=f"Invalid symbol {symbol!r}")
        async with self._lock:
            await self._set_symbols([symbol])
        return live_pb2.ChangeSymbolResponse(success=True, message=f"Successfully switched to {symbol}")

    async def _set_symbols(self, wanted):
        """Start streams for new symbols and stop the ones no longer wanted (caller holds self._lock)."""
        self.configured = True
        removed = [s for s in self.streams if s not in wanted]
        stopping = []
        for symbol in removed:
            task = self.streams.pop(symbol)
            task.cancel()
            stopping.append(task)
            print(f"[MARKET_INGESTOR] Stopped streaming {symbol}")
        if stopping:
            # A cancelled client stops emitting at once, but its WebSocket close handshake can take up to
            # 10 s; don't hold the RPC (the backend waits 5 s) for it. The rest finishes in the background.
            await asyncio.wait(stopping, timeout=1.0)
            gone = set(removed)
            dropped = self.queue.discard(lambda snap: snap.get("symbol") in gone)
            if dropped:
                print(f"[MARKET_INGESTOR] Dropped {dropped} queued snapshots of {sorted(gone)}")
        for symbol in wanted:
            if symbol not in self.streams:
                client = BinanceDepthClient(symbol.lower())
                self.streams[symbol] = asyncio.create_task(client.stream(self.queue), name=f"binance:{symbol}")
                print(f"[MARKET_INGESTOR] Started streaming {symbol}")

    async def StreamSnapshots(self, request, context):
        # A backend that never calls SetSymbols/ChangeSymbol (older versions) still gets BTCUSDT
        async with self._lock:
            if not self.configured and not self.streams:
                await self._set_symbols([DEFAULT_SYMBOL])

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
