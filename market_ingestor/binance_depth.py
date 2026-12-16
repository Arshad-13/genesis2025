"""Binance partial-book depth client (spot `<symbol>@depth<N>@100ms`).

Each message on this stream is a complete snapshot of the top N levels:
`{"lastUpdateId": int, "bids": [[price, qty], ...], "asks": [...]}`. It is NOT a diff stream,
so the book is replaced on every message. (Merging messages into a persistent book, as an
earlier version did, kept levels that had left the top N forever and produced crossed,
stale books. FIX_PLAN P1-5.)

The stream carries no exchange event time, so snapshots are stamped with the local receive
time (`received_ts`, UTC). `exchange_ts` is left empty rather than faked (FIX_PLAN P1-6).
"""
import asyncio
import json
import random
from datetime import datetime, timezone

import websockets

DEBUG_LIVE_SNAPSHOTS = False   # Set True for debugging


def parse_depth_message(data: dict, symbol: str, depth: int, received_ts: str):
    """Turn one partial-depth message into a snapshot dict, or None if it is unusable.

    Levels are sorted defensively (bids high→low, asks low→high), zero quantities dropped
    and the book truncated to `depth`. Crossed or one-sided books are rejected.
    """
    bids = sorted(((float(p), float(q)) for p, q in data.get("bids", [])), key=lambda x: -x[0])
    asks = sorted(((float(p), float(q)) for p, q in data.get("asks", [])), key=lambda x: x[0])
    bids = [lvl for lvl in bids if lvl[1] > 0][:depth]
    asks = [lvl for lvl in asks if lvl[1] > 0][:depth]
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        return None
    return {
        "symbol": symbol.upper(),
        "update_id": data.get("lastUpdateId"),
        "received_ts": received_ts,
        "exchange_ts": "",  # not provided by the partial-depth stream
        "bids": bids,
        "asks": asks,
        "mid_price": (bids[0][0] + asks[0][0]) / 2,
    }


class BinanceDepthClient:
    def __init__(self, symbol: str, depth: int = 20):
        self.symbol = symbol.lower()
        self.depth = depth
        self.ws_url = f"wss://stream.binance.com:9443/ws/{self.symbol}@depth{depth}@100ms"
        self.last_update_id = None
        self.stats = {"messages": 0, "emitted": 0, "duplicates": 0, "rejected": 0}

    def handle_message(self, msg: str | bytes):
        """Parse one raw WebSocket message; return a snapshot or None (duplicate/invalid)."""
        self.stats["messages"] += 1
        data = json.loads(msg)
        update_id = data.get("lastUpdateId")
        if update_id is not None and update_id == self.last_update_id:
            self.stats["duplicates"] += 1  # unchanged book re-sent; don't count it as an update
            return None
        snap = parse_depth_message(data, self.symbol, self.depth, datetime.now(timezone.utc).isoformat())
        if snap is None:
            self.stats["rejected"] += 1
            return None
        self.last_update_id = update_id
        self.stats["emitted"] += 1
        return snap

    async def stream(self, out_queue):
        _reconnect_attempts = 0
        while True:  # Retry loop for WebSocket reconnections
            try:
                print(f"[BINANCE_CLIENT] Connecting to: {self.ws_url}")
                async with websockets.connect(self.ws_url, ping_interval=20) as ws:
                    _reconnect_attempts = 0
                    self.last_update_id = None
                    print(f"[BINANCE_CLIENT] Connected to Binance WebSocket for {self.symbol.upper()}")
                    async for msg in ws:
                        try:
                            snap = self.handle_message(msg)
                            if snap:
                                if DEBUG_LIVE_SNAPSHOTS:
                                    print("[INGESTOR LIVE SNAP]", {
                                        "ts": snap["received_ts"], "update_id": snap["update_id"],
                                        "symbol": snap["symbol"], "mid": snap["mid_price"],
                                        "best_bid": snap["bids"][0], "best_ask": snap["asks"][0],
                                    })
                                await out_queue.put_smart(snap)
                        except json.JSONDecodeError as e:
                            print(f"[BINANCE_CLIENT] JSON decode error: {e}")
                        except Exception as e:
                            print(f"[BINANCE_CLIENT] Error processing message: {e}")
            except Exception as e:
                print(f"[BINANCE_CLIENT] WebSocket connection error: {e}")
                delay = min(30, 1 * (2 ** min(5, _reconnect_attempts)) + random.uniform(0, 1))
                _reconnect_attempts += 1
                print(f"[BINANCE_CLIENT] Reconnecting in {delay:.1f}s (attempt {_reconnect_attempts})...")
                await asyncio.sleep(delay)
