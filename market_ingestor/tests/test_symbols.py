"""LiveFeedServicer streams a set of symbols (FIX_PLAN P3-7). Binance is replaced by a fake client.

Run from market_ingestor/:  python -m pytest tests
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main  # noqa: E402
from rpc_stubs import live_pb2  # noqa: E402


class FakeClient:
    """Puts one tagged snapshot on the queue, then idles until cancelled."""

    def __init__(self, symbol, depth=20):
        self.symbol = symbol

    async def stream(self, out_queue):
        await out_queue.put_smart({
            "symbol": self.symbol.upper(), "exchange_ts": "", "received_ts": "2026-12-16T00:00:00+00:00",
            "bids": [[1.0, 2.0]], "asks": [[1.1, 2.0]], "mid_price": 1.05,
        })
        await asyncio.Event().wait()


def make_servicer(monkeypatch):
    monkeypatch.setattr(main, "BinanceDepthClient", FakeClient)
    return main.LiveFeedServicer()


def test_set_symbols_adds_and_removes_streams(monkeypatch):
    async def scenario():
        s = make_servicer(monkeypatch)
        r = await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["btcusdt", "ETHUSDT"]), None)
        assert r.success and list(r.symbols) == ["BTCUSDT", "ETHUSDT"]
        await asyncio.sleep(0)
        seen = {s.queue.get_nowait()["symbol"] for _ in range(2)}
        assert seen == {"BTCUSDT", "ETHUSDT"}

        eth_task = s.streams["ETHUSDT"]
        r = await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["ETHUSDT", "SOLUSDT"]), None)
        assert list(r.symbols) == ["ETHUSDT", "SOLUSDT"]
        assert s.streams["ETHUSDT"] is eth_task  # unchanged symbols keep their stream

        r = await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=[]), None)
        assert r.success and list(r.symbols) == [] and s.streams == {}
    asyncio.run(scenario())


def test_set_symbols_rejects_bad_input(monkeypatch):
    async def scenario():
        s = make_servicer(monkeypatch)
        r = await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["BTC/USDT"]), None)
        assert not r.success and s.streams == {}
        s.max_symbols = 2
        r = await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["A1", "B1", "C1"]), None)
        assert not r.success and "At most 2" in r.message
    asyncio.run(scenario())


def test_change_symbol_still_works(monkeypatch):
    async def scenario():
        s = make_servicer(monkeypatch)
        await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["BTCUSDT", "ETHUSDT"]), None)
        r = await s.ChangeSymbol(live_pb2.ChangeSymbolRequest(symbol="solusdt"), None)
        assert r.success and s.symbols == ["SOLUSDT"]
        await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=[]), None)
    asyncio.run(scenario())


def test_stream_defaults_to_btc_only_when_never_configured(monkeypatch):
    async def first_message(s):
        gen = s.StreamSnapshots(live_pb2.SubscribeRequest(source="BINANCE"), None)
        msg = await asyncio.wait_for(gen.__anext__(), timeout=2)
        await gen.aclose()
        return msg

    async def scenario():
        s = make_servicer(monkeypatch)
        msg = await first_message(s)
        assert msg.symbol == "BTCUSDT" and s.symbols == ["BTCUSDT"]
        await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=[]), None)

        # Configured to stream nothing: a new subscriber doesn't restart BTCUSDT
        gen = s.StreamSnapshots(live_pb2.SubscribeRequest(source="BINANCE"), None)
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0.05)
        assert s.streams == {}
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, StopAsyncIteration):
            pass
    asyncio.run(scenario())


class SlowCloseClient(FakeClient):
    """Like a real WebSocket client: after cancellation, closing takes a while."""

    async def stream(self, out_queue):
        try:
            await super().stream(out_queue)
        except asyncio.CancelledError:
            await asyncio.sleep(5)  # close handshake
            raise


def test_switch_does_not_wait_for_slow_close_and_purges_queue(monkeypatch):
    async def scenario():
        monkeypatch.setattr(main, "BinanceDepthClient", SlowCloseClient)
        s = main.LiveFeedServicer()
        await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["BTCUSDT", "ETHUSDT"]), None)
        await asyncio.sleep(0)
        assert s.queue.qsize() == 2
        loop = asyncio.get_running_loop()
        start = loop.time()
        r = await s.SetSymbols(live_pb2.SetSymbolsRequest(symbols=["ETHUSDT"]), None)
        assert r.success and loop.time() - start < 2
        assert [s.queue.get_nowait()["symbol"] for _ in range(s.queue.qsize())] == ["ETHUSDT"]
        for task in s.streams.values():
            task.cancel()
    asyncio.run(scenario())
