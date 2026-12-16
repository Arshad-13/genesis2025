"""Paper-trading strategies (momentum, mean reversion, spoofing counter, market making) and the PortfolioEngine that runs them together."""
import logging
from datetime import datetime, timezone
from collections import deque
import numpy as np

logger = logging.getLogger(__name__)


def _parse_ts(timestamp) -> datetime:
    """Snapshot timestamp -> timezone-aware UTC datetime (naive values are taken as UTC).

    Replay snapshots carry ISO strings with or without an offset; mixing naive and aware datetimes
    made the duration checks raise TypeError. Unparseable values fall back to the wall clock.
    """
    if isinstance(timestamp, datetime):
        dt = timestamp
    else:
        try:
            dt = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            dt = datetime.now(timezone.utc)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

class BaseStrategy:
    def __init__(self, name: str):
        self.name = name
        self.pnl = 0.0          # realized, net of fees
        self.gross_pnl = 0.0    # realized, before fees
        self.fees = 0.0         # fees paid on closed and open positions
        self.entry_fee = 0.0    # fee paid on the open position's entry
        self.position = 0.0  # Contracts/Coins
        self.entry_price = 0.0
        self.trades = []
        self.is_active = False
        self.entry_time = None
        
        # Strategy parameters, adjustable per session via PortfolioEngine.set_config.
        # Re-tuned in FIX_PLAN P6-2 from the signals measured on 30k replay snapshots
        # (2023-01-19 12:09-14:15 UTC, Python engine + served DeepLOB); see docs/architecture/backend.md#paper-trading.
        # Entry thresholds sit near the 98th-99th percentile of each signal, so entries are rare events.
        self.config = {
            "stop_loss_pct": 0.001,       # 0.10%: ~90th pct of 3-minute |return| (old 1.5% was never reached)
            "take_profit_pct": 0.0015,    # 0.15%: between the 90th and 99th pct (old 3% was never reached)
            "position_size": 0.5,         # units (BTC)
            "max_duration_seconds": 180,  # 3 minutes
            "confidence_threshold": 0.42, # model P(up)/P(down) ~90th pct; old 0.15 passed 75% of the time
            "exit_confidence": 0.45,      # opposite-direction probability that closes a momentum trade (~95th pct)

            # Specific parameters
            "ofi_threshold": 0.13,        # |OFI| 98th pct; the old 0.3 was never reached (max seen 0.17)
            "enabled": True,              # PortfolioEngine.start() starts only enabled strategies
            "mr_window": 1200,            # mean reversion: snapshots in the rolling mean/std (~5 min at ~4/s; P6-4)
            "z_score_threshold": 3.0,     # mean reversion entry |z| (P6-4 sweep: least-bad of 2.0/2.5/3.0)
            "vpin_max": 0.7,              # VPIN needs trade prints; the L2 replay has none, so it reads 0
            "spoof_threshold": 0.3,       # spoofing_risk (0-1, FIX_PLAN P2-1) 99th pct; old 0.6 never reached
            "quote_timeout_seconds": 5.0, # market making: cancel or give up on a passive quote after this

            # Trading costs per side, as a fraction of notional (FIX_PLAN P6-3). Assumed rates, typical of a
            # base-tier crypto perpetual-futures account; set both to 0 for gross PnL.
            "maker_fee_pct": 0.0002,      # passive fills (market-making quotes)
            "taker_fee_pct": 0.0005,      # orders that cross the spread, and risk exits
        }

    def start(self):
        self.is_active = True
        logger.info(f"Strategy {self.name} STARTED")

    def stop(self):
        self.is_active = False

    def reset(self):
        self.position = 0.0
        self.entry_price = 0.0
        self.pnl = 0.0
        self.gross_pnl = 0.0
        self.fees = 0.0
        self.entry_fee = 0.0
        self.trades = []
        self.is_active = False
        self.entry_time = None
        self.cancel_orders()

    def cancel_orders(self):
        """Drop any simulated resting orders. Only MarketMakingStrategy keeps them."""

    def _fee(self, price, size, liquidity):
        rate = self.config["maker_fee_pct"] if liquidity == "maker" else self.config["taker_fee_pct"]
        return abs(price * size) * rate

    def _open_position(self, side_multiplier, price, side_str, timestamp, confidence=1.0, liquidity="taker"):
        self.position = side_multiplier * self.config["position_size"]
        self.entry_price = price
        self.entry_time = _parse_ts(timestamp)
        self.entry_fee = self._fee(price, self.position, liquidity)
        self.fees += self.entry_fee
            
        trade = {
            "id": len(self.trades) + 1,
            "timestamp": timestamp if isinstance(timestamp, str) else str(timestamp),
            "side": side_str,
            "price": price,
            "size": abs(self.position),
            "type": "ENTRY",
            "confidence": confidence,
            "pnl": 0.0,
            "fee": self.entry_fee,
            "liquidity": liquidity,
            "strategy": self.name
        }
        self.trades.append(trade)
        logger.info(f"[{self.name}] ENTRY: {side_str} @ {price:.2f}")
        return trade

    def _close_position(self, price, side_str, timestamp, liquidity="taker"):
        if self.position > 0:
            gross = (price - self.entry_price) * self.position
        else:
            gross = (self.entry_price - price) * abs(self.position)
        exit_fee = self._fee(price, self.position, liquidity)
        trade_pnl = gross - self.entry_fee - exit_fee  # net of both sides' fees

        self.gross_pnl += gross
        self.fees += exit_fee
        self.pnl += trade_pnl
        
        trade = {
            "id": len(self.trades) + 1,
            "timestamp": timestamp if isinstance(timestamp, str) else str(timestamp),
            "side": side_str,
            "price": price,
            "size": abs(self.position),
            "type": "EXIT",
            "pnl": trade_pnl,
            "gross_pnl": gross,
            "fee": exit_fee,
            "liquidity": liquidity,
            "strategy": self.name
        }
        self.trades.append(trade)
        logger.info(f"[{self.name}] EXIT: {side_str} @ {price:.2f} (PnL: {trade_pnl:.2f} net, fees {self.entry_fee + exit_fee:.2f})")

        self.position = 0.0
        self.entry_price = 0.0
        self.entry_fee = 0.0
        self.entry_time = None
        return trade

    def check_risk(self, current_price, timestamp):
        if self.position == 0:
            return None
            
        # 1. Stop Loss & Take Profit
        pnl_pct = 0.0
        if self.position > 0:
            pnl_pct = (current_price - self.entry_price) / self.entry_price
        else:
            pnl_pct = (self.entry_price - current_price) / self.entry_price
            
        if pnl_pct <= -self.config["stop_loss_pct"]:
            side = "SELL" if self.position > 0 else "BUY"
            logger.info(f"[{self.name}] Stop-Loss triggered at {current_price:.2f}")
            return self._close_position(current_price, side, timestamp)
            
        if pnl_pct >= self.config["take_profit_pct"]:
            side = "SELL" if self.position > 0 else "BUY"
            logger.info(f"[{self.name}] Take-Profit triggered at {current_price:.2f}")
            return self._close_position(current_price, side, timestamp)
            
        # 2. Position Timeout
        if self.entry_time:
            now = _parse_ts(timestamp)
            if (now - self.entry_time).total_seconds() > self.config["max_duration_seconds"]:
                side = "SELL" if self.position > 0 else "BUY"
                logger.info(f"[{self.name}] Position duration timeout triggered")
                return self._close_position(current_price, side, timestamp)
                
        return None


class MomentumBreakoutStrategy(BaseStrategy):
    def __init__(self):
        super().__init__("Momentum Breakout")

    def process_signal(self, prediction, snapshot):
        best_bid = snapshot['bids'][0][0] if snapshot['bids'] else 0.0
        best_ask = snapshot['asks'][0][0] if snapshot['asks'] else 0.0
        mid_price = snapshot.get('mid_price', (best_bid + best_ask) / 2)
        timestamp = snapshot.get('timestamp')
        
        # Check risk first
        risk_trade = self.check_risk(mid_price, timestamp)
        if risk_trade:
            return risk_trade

        if not self.is_active:
            return None

        # Logic: OFI and Prediction alignment
        ofi = snapshot.get('ofi', 0.0)
        prob_up = prediction.get('up', 0.0)
        prob_down = prediction.get('down', 0.0)

        if self.position == 0:
            if ofi > self.config["ofi_threshold"] and prob_up > self.config["confidence_threshold"]:
                return self._open_position(1.0, best_ask, "BUY", timestamp, prob_up)
            elif ofi < -self.config["ofi_threshold"] and prob_down > self.config["confidence_threshold"]:
                return self._open_position(-1.0, best_bid, "SELL", timestamp, prob_down)
        else:
            if self.position > 0 and (ofi < -self.config["ofi_threshold"] or prob_down > self.config["exit_confidence"]):
                return self._close_position(best_bid, "SELL", timestamp)
            elif self.position < 0 and (ofi > self.config["ofi_threshold"] or prob_up > self.config["exit_confidence"]):
                return self._close_position(best_ask, "BUY", timestamp)
        return None


class MeanReversionStrategy(BaseStrategy):
    def __init__(self):
        super().__init__("Mean Reversion")
        # Off by default (FIX_PLAN P6-4): no window (100-2400 snapshots) or z threshold (2-3) was
        # profitable after taker fees on either measured 2-hour slice. Enable it from the Strategy Arena.
        self.config["enabled"] = False
        self.prices = deque(maxlen=int(self.config["mr_window"]))

    def process_signal(self, prediction, snapshot):
        best_bid = snapshot['bids'][0][0] if snapshot['bids'] else 0.0
        best_ask = snapshot['asks'][0][0] if snapshot['asks'] else 0.0
        mid_price = snapshot.get('mid_price', (best_bid + best_ask) / 2)
        timestamp = snapshot.get('timestamp')
        
        window = int(self.config["mr_window"])
        if self.prices.maxlen != window:  # changed via set_config
            self.prices = deque(self.prices, maxlen=window)
        self.prices.append(mid_price)

        risk_trade = self.check_risk(mid_price, timestamp)
        if risk_trade:
            return risk_trade

        if not self.is_active:
            return None

        if len(self.prices) < 20:
            return None

        mean_val = np.mean(self.prices)
        std_val = np.std(self.prices)
        std_safe = std_val if std_val > 1e-5 else 1.0
        z_score = (mid_price - mean_val) / std_safe
        vpin = snapshot.get('vpin', 0.0)

        # Revert on extreme z-score with low toxicity
        if self.position == 0:
            if z_score < -self.config["z_score_threshold"] and vpin < self.config["vpin_max"]:
                return self._open_position(1.0, best_ask, "BUY", timestamp)
            elif z_score > self.config["z_score_threshold"] and vpin < self.config["vpin_max"]:
                return self._open_position(-1.0, best_bid, "SELL", timestamp)
        else:
            if self.position > 0 and z_score >= 0.0:
                return self._close_position(best_bid, "SELL", timestamp)
            elif self.position < 0 and z_score <= 0.0:
                return self._close_position(best_ask, "BUY", timestamp)
        return None


class SpoofingCounterStrategy(BaseStrategy):
    def __init__(self):
        super().__init__("Spoofing Counter")

    def process_signal(self, prediction, snapshot):
        best_bid = snapshot['bids'][0][0] if snapshot['bids'] else 0.0
        best_ask = snapshot['asks'][0][0] if snapshot['asks'] else 0.0
        mid_price = snapshot.get('mid_price', (best_bid + best_ask) / 2)
        timestamp = snapshot.get('timestamp')
        
        risk_trade = self.check_risk(mid_price, timestamp)
        if risk_trade:
            return risk_trade

        if not self.is_active:
            return None

        # spoofing_risk is on a 0-1 scale in both engines (FIX_PLAN P2-1)
        spoofing_risk = snapshot.get('spoofing_risk', 0.0)

        if self.position == 0:
            # High spoofing risk indicates artificial bid pressure. Fade it (Go Short).
            if spoofing_risk > self.config["spoof_threshold"]:
                return self._open_position(-1.0, best_bid, "SELL", timestamp)
        else:
            if spoofing_risk < self.config["spoof_threshold"] * 0.4:
                return self._close_position(best_ask, "BUY", timestamp)
        return None


class MarketMakingStrategy(BaseStrategy):
    """Quotes one passive order at the touch and simulates its fill from the book (FIX_PLAN P6-1).

    The old version bought at the bid and sold at the ask on the next snapshot, so every round
    trip earned the full spread: an upper bound that no real market maker gets.

    L2 snapshots carry no trades and no queue positions, so a quote at price P counts as filled
    only once the market trades through P: a resting bid fills when the best bid drops below P,
    a resting ask when the best ask rises above P. That is conservative (an order near the front
    of the queue can fill without the level clearing), and it builds in adverse selection: the
    quote fills when the price moves against it.

    - Entry: when flat, quote the bid if the model leans up (P(up) >= P(down)), else the ask.
      Cancelled if unfilled after ``quote_timeout_seconds``; a new quote follows.
    - Exit: after a fill, quote the other side at entry price +/- the spread seen when quoting.
      If that doesn't fill within ``quote_timeout_seconds``, close by crossing the spread.
    - Stop loss, take profit and max duration still apply (``check_risk``).
    """

    def __init__(self):
        super().__init__("Market Making")
        self.order = None  # resting quote: {"side", "price", "spread", "placed", "purpose", "confidence"}

    def cancel_orders(self):
        self.order = None

    def stop(self):
        super().stop()
        if self.order is not None and self.order["purpose"] == "entry":
            self.order = None  # an exit quote stays, so an open position can still close

    def _quote(self, side, price, spread, timestamp, purpose, confidence=1.0):
        self.order = {"side": side, "price": price, "spread": spread, "placed": _parse_ts(timestamp),
                      "purpose": purpose, "confidence": confidence}

    def process_signal(self, prediction, snapshot):
        best_bid = snapshot['bids'][0][0] if snapshot['bids'] else 0.0
        best_ask = snapshot['asks'][0][0] if snapshot['asks'] else 0.0
        mid_price = snapshot.get('mid_price', (best_bid + best_ask) / 2)
        timestamp = snapshot.get('timestamp')

        risk_trade = self.check_risk(mid_price, timestamp)
        if risk_trade:
            self.order = None
            return risk_trade

        if self.order is not None:
            order = self.order
            filled = (best_bid < order["price"]) if order["side"] == "BUY" else (best_ask > order["price"])
            if filled:
                self.order = None
                if order["purpose"] == "entry":
                    direction = 1.0 if order["side"] == "BUY" else -1.0
                    trade = self._open_position(direction, order["price"], order["side"], timestamp, order["confidence"],
                                                liquidity="maker")
                    exit_side = "SELL" if direction > 0 else "BUY"
                    exit_price = order["price"] + direction * order["spread"]
                    self._quote(exit_side, exit_price, order["spread"], timestamp, "exit")
                    return trade
                return self._close_position(order["price"], order["side"], timestamp, liquidity="maker")

            age = (_parse_ts(timestamp) - order["placed"]).total_seconds()
            if order["purpose"] == "entry" and not self.is_active:
                self.order = None  # stopped: pull the entry quote
            elif age > self.config["quote_timeout_seconds"]:
                self.order = None
                if order["purpose"] == "exit" and self.position != 0:
                    # Passive exit didn't fill: cross the spread
                    if self.position > 0:
                        return self._close_position(best_bid, "SELL", timestamp)
                    return self._close_position(best_ask, "BUY", timestamp)
            else:
                return None

        if self.position != 0 and self.order is None:
            # Holding without an exit quote (e.g. config changed mid-trade): quote the touch
            side = "SELL" if self.position > 0 else "BUY"
            price = best_ask if self.position > 0 else best_bid
            self._quote(side, price, best_ask - best_bid, timestamp, "exit")
            return None

        if not self.is_active or self.position != 0 or best_bid <= 0 or best_ask <= best_bid:
            return None

        prob_up = prediction.get('up', 0.5)
        prob_down = prediction.get('down', 0.5)
        if prob_up >= prob_down:
            self._quote("BUY", best_bid, best_ask - best_bid, timestamp, "entry", prob_up)
        else:
            self._quote("SELL", best_ask, best_ask - best_bid, timestamp, "entry", prob_down)
        return None


class PortfolioEngine:
    def __init__(self):
        self.strategies = {
            "momentum": MomentumBreakoutStrategy(),
            "mean_reversion": MeanReversionStrategy(),
            "spoofing_counter": SpoofingCounterStrategy(),
            "market_making": MarketMakingStrategy()
        }
        self.pnl = 0.0
        self.position = 0.0
        self.is_active = False
        self.trades = []
        
        # Portfolio level risk parameters
        self.max_drawdown = -50.0  # Stop trading if cumulative loss exceeds $50
        self.circuit_breaker_tripped = False

    def start(self):
        self.is_active = True
        for s in self.strategies.values():
            if s.config.get("enabled", True):
                s.start()
        logger.info("Portfolio Engine STARTED")

    def stop(self):
        self.is_active = False
        for s in self.strategies.values():
            s.stop()
        logger.info("Portfolio Engine STOPPED")

    def reset(self):
        self.pnl = 0.0
        self.position = 0.0
        self.is_active = False
        self.trades = []
        self.circuit_breaker_tripped = False
        for s in self.strategies.values():
            s.reset()
        logger.info("Portfolio Engine RESET")

    def set_config(self, strategy_key: str, params: dict):
        if strategy_key not in self.strategies:
            return
        strat = self.strategies[strategy_key]
        params = dict(params)
        # The Strategy Arena's per-strategy toggle sends {"is_active": bool}. It used to land in the
        # config dict and change nothing; it now enables and starts (or disables and stops) the strategy.
        if "is_active" in params:
            params["enabled"] = bool(params.pop("is_active"))
        strat.config.update(params)
        if "enabled" in params:
            if strat.config["enabled"] and not self.circuit_breaker_tripped:
                strat.start()
            elif not strat.config["enabled"]:
                strat.stop()
                strat.cancel_orders()
        logger.info(f"Updated config for {strategy_key}: {params}")

    def process_signal(self, prediction, snapshot):
        if self.circuit_breaker_tripped:
            return None

        # Check circuit breaker
        if self.pnl <= self.max_drawdown:
            self.circuit_breaker_tripped = True
            self.stop()
            logger.warning(f"CIRCUIT BREAKER TRIPPED! P&L ({self.pnl:.2f}) breached Max Drawdown ({self.max_drawdown:.2f})")
            # Force close all open positions
            timestamp = snapshot.get('timestamp')
            best_bid = snapshot['bids'][0][0] if snapshot['bids'] else 0.0
            best_ask = snapshot['asks'][0][0] if snapshot['asks'] else 0.0
            for name, strat in self.strategies.items():
                strat.cancel_orders()
                if strat.position != 0:
                    strat._close_position(best_bid if strat.position > 0 else best_ask, 
                                          "SELL" if strat.position > 0 else "BUY", 
                                          timestamp)
            return None

        trade_event = None
        
        # Process signal on each strategy
        for name, strat in self.strategies.items():
            res = strat.process_signal(prediction, snapshot)
            if res:
                trade_event = res
                self.trades.append(res)

        # Aggregate PnL and Position
        realized_pnl = sum(s.pnl for s in self.strategies.values())
        self.pnl = realized_pnl
        self.position = sum(s.position for s in self.strategies.values())

        # Aggregate unrealized PnL
        best_bid = snapshot['bids'][0][0] if snapshot['bids'] else 0.0
        best_ask = snapshot['asks'][0][0] if snapshot['asks'] else 0.0
        
        unrealized_pnl = 0.0
        strategy_stats = {}
        for name, s in self.strategies.items():
            strat_unrealized = 0.0
            if s.position > 0:
                strat_unrealized = (best_bid - s.entry_price) * s.position
            elif s.position < 0:
                strat_unrealized = (s.entry_price - best_ask) * abs(s.position)
            
            unrealized_pnl += strat_unrealized
            strategy_stats[name] = {
                "realized": float(s.pnl),
                "gross_realized": float(s.gross_pnl),
                "fees": float(s.fees),
                "unrealized": float(strat_unrealized),
                "total": float(s.pnl + strat_unrealized),
                "position": float(s.position),
                "is_active": bool(s.is_active)
            }

        return {
            "trade_event": trade_event,
            "pnl": {
                "realized": float(self.pnl),  # net of fees
                "gross_realized": float(sum(s.gross_pnl for s in self.strategies.values())),
                "fees": float(sum(s.fees for s in self.strategies.values())),
                "unrealized": float(unrealized_pnl),
                "total": float(self.pnl + unrealized_pnl),
                "position": float(self.position),
                "is_active": bool(self.is_active),
                "circuit_tripped": bool(self.circuit_breaker_tripped),
                "strategies": strategy_stats
            }
        }

# Alias for backwards compatibility
StrategyEngine = PortfolioEngine
