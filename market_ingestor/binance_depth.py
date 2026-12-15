import asyncio
import json
import random
import websockets
from datetime import datetime
import heapq

DEBUG_LIVE_SNAPSHOTS = False   # Set True for debugging

class BinanceDepthClient:
    def __init__(self, symbol: str, depth: int = 20):
        self.symbol = symbol.lower()
        self.depth = depth
        self.ws_url = f"wss://stream.binance.com:9443/ws/{self.symbol}@depth{depth}@100ms"

        self.bids = {}
        self.asks = {}

    def _apply_updates(self, side_dict, updates):
        for price, qty in updates:
            price = float(price)
            qty = float(qty)
            if qty == 0.0:
                side_dict.pop(price, None)
            else:
                side_dict[price] = qty

    def _snapshot(self):
        # Optimization: Use nlargest/nsmallest for O(N log K) instead of O(N log N) sorting
        if not self.bids or not self.asks:
            return None

        # Bids: Highest prices first
        bids = heapq.nlargest(self.depth, self.bids.items(), key=lambda x: x[0])
        
        # Asks: Lowest prices first
        asks = heapq.nsmallest(self.depth, self.asks.items(), key=lambda x: x[0])

        if not bids or not asks:
            return None

        mid = (bids[0][0] + asks[0][0]) / 2

        return {
            "symbol": self.symbol.upper(),
            "exchange_ts": datetime.utcnow().isoformat(),
            "bids": bids,
            "asks": asks,
            "mid_price": mid
        }

    async def stream(self, out_queue: asyncio.Queue):
        _reconnect_attempts = 0
        while True:  # Retry loop for WebSocket reconnections
            try:
                print(f"[BINANCE_CLIENT] Connecting to: {self.ws_url}")
                async with websockets.connect(self.ws_url, ping_interval=20) as ws:
                    _reconnect_attempts = 0
                    print(f"[BINANCE_CLIENT] Connected to Binance WebSocket for {self.symbol.upper()}")
                    async for msg in ws:
                        try:
                            data = json.loads(msg)

                            self._apply_updates(self.bids, data.get("bids", []))
                            self._apply_updates(self.asks, data.get("asks", []))

                            snap = self._snapshot()
                            if snap:
                                if DEBUG_LIVE_SNAPSHOTS:
                                    print(
                                        "[INGESTOR LIVE SNAP]",
                                        {
                                            "ts": snap["exchange_ts"],
                                            "symbol": snap["symbol"],
                                            "mid": snap["mid_price"],
                                            "best_bid": snap["bids"][0] if snap["bids"] else None,
                                            "best_ask": snap["asks"][0] if snap["asks"] else None,
                                        }
                                    )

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

