"""Paper-trading strategies: passive-fill market making (FIX_PLAN P6-1), re-tuned thresholds (P6-2), enable/disable (P6-4)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services.strategy import (
    MarketMakingStrategy,
    MeanReversionStrategy,
    MomentumBreakoutStrategy,
    PortfolioEngine,
    SpoofingCounterStrategy,
    _parse_ts,
)

T0 = datetime(2023, 1, 19, 12, 0, 0, tzinfo=timezone.utc)
NEUTRAL = {"up": 0.25, "neutral": 0.5, "down": 0.25}
LEAN_UP = {"up": 0.4, "neutral": 0.4, "down": 0.2}


def snap(bid, ask, seconds=0.0, **features):
    return {
        "timestamp": (T0 + timedelta(seconds=seconds)).isoformat(),
        "bids": [[bid, 1.0]],
        "asks": [[ask, 1.0]],
        "mid_price": (bid + ask) / 2,
        **features,
    }


def active(strategy):
    strategy.start()
    return strategy


class TestParseTs:
    def test_naive_and_aware_strings_compare(self):
        naive = _parse_ts("2023-01-19T12:00:00")
        aware = _parse_ts("2023-01-19T12:00:05+00:00")
        assert (aware - naive).total_seconds() == 5

    def test_z_suffix_and_datetime(self):
        assert _parse_ts("2023-01-19T12:00:00Z") == T0
        assert _parse_ts(T0.replace(tzinfo=None)) == T0

    def test_garbage_falls_back_to_now(self):
        assert abs((_parse_ts("not a time") - datetime.now(timezone.utc)).total_seconds()) < 5

    def test_risk_check_mixes_naive_and_aware_timestamps(self):
        s = active(MomentumBreakoutStrategy())
        s._open_position(1.0, 20000.0, "BUY", "2023-01-19T12:00:00")
        trade = s.check_risk(20000.0, "2023-01-19T12:10:00+00:00")  # past max_duration_seconds
        assert trade is not None and trade["type"] == "EXIT"


class TestMarketMakingFills:
    def test_quote_does_not_fill_while_level_holds(self):
        mm = active(MarketMakingStrategy())
        assert mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0)) is None
        assert mm.order["side"] == "BUY" and mm.order["price"] == 20000.0
        # Same book a second later: no trade-through, no fill
        assert mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 1)) is None
        assert mm.position == 0 and mm.trades == []

    def test_bid_fills_on_trade_through_and_quotes_exit_one_spread_up(self):
        mm = active(MarketMakingStrategy())
        mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        trade = mm.process_signal(LEAN_UP, snap(19999.9, 20000.0, 1))
        assert trade["type"] == "ENTRY" and trade["side"] == "BUY" and trade["price"] == 20000.0
        assert mm.position > 0
        assert mm.order["purpose"] == "exit" and mm.order["side"] == "SELL"
        assert mm.order["price"] == pytest.approx(20000.1)

    def test_exit_fills_when_ask_trades_through(self):
        mm = active(MarketMakingStrategy())
        mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        mm.process_signal(LEAN_UP, snap(19999.9, 20000.0, 1))
        assert mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 2)) is None  # ask at 20000.1, not through
        trade = mm.process_signal(LEAN_UP, snap(20000.1, 20000.2, 3))
        assert trade["type"] == "EXIT" and trade["price"] == pytest.approx(20000.1)
        size = mm.config["position_size"]
        assert trade["gross_pnl"] == pytest.approx(0.1 * size)
        # Both legs filled passively: maker fee on each side
        maker = mm.config["maker_fee_pct"]
        assert trade["liquidity"] == "maker" and mm.trades[0]["liquidity"] == "maker"
        assert trade["pnl"] == pytest.approx(0.1 * size - (20000.0 + 20000.1) * size * maker)
        assert mm.position == 0

    def test_unfilled_exit_crosses_the_spread_after_timeout(self):
        mm = active(MarketMakingStrategy())
        mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        mm.process_signal(LEAN_UP, snap(19999.9, 20000.0, 1))
        timeout = mm.config["quote_timeout_seconds"]
        trade = mm.process_signal(LEAN_UP, snap(19999.9, 20000.0, 1 + timeout + 0.5))
        assert trade["type"] == "EXIT" and trade["side"] == "SELL" and trade["price"] == 19999.9
        assert trade["pnl"] < 0  # adverse selection: filled on the way down, sold at the lower bid

    def test_unfilled_entry_is_cancelled_and_requoted(self):
        mm = active(MarketMakingStrategy())
        mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        timeout = mm.config["quote_timeout_seconds"]
        assert mm.process_signal(LEAN_UP, snap(20000.2, 20000.3, timeout + 1)) is None
        assert mm.order["price"] == 20000.2 and mm.trades == []

    def test_leans_to_the_ask_when_model_leans_down(self):
        mm = active(MarketMakingStrategy())
        mm.process_signal({"up": 0.2, "neutral": 0.4, "down": 0.4}, snap(20000.0, 20000.1, 0))
        assert mm.order["side"] == "SELL" and mm.order["price"] == 20000.1
        trade = mm.process_signal(NEUTRAL, snap(20000.1, 20000.2, 1))
        assert trade["side"] == "SELL" and mm.position < 0

    def test_stop_pulls_entry_quote(self):
        mm = active(MarketMakingStrategy())
        mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        mm.stop()
        mm.process_signal(LEAN_UP, snap(19999.9, 20000.0, 1))
        assert mm.order is None and mm.position == 0

    def test_no_round_trip_on_a_static_book(self):
        """The old strategy earned the spread every two snapshots on an unchanged book."""
        mm = active(MarketMakingStrategy())
        for i in range(50):
            mm.process_signal(LEAN_UP, snap(20000.0, 20000.1, i * 0.25))
        assert mm.trades == [] and mm.pnl == 0

    def test_reset_and_circuit_breaker_clear_quotes(self):
        engine = PortfolioEngine()
        engine.start()
        mm = engine.strategies["market_making"]
        engine.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        assert mm.order is not None
        engine.reset()
        assert mm.order is None
        engine.start()
        engine.process_signal(LEAN_UP, snap(20000.0, 20000.1, 0))
        engine.pnl = engine.max_drawdown - 1
        engine.process_signal(LEAN_UP, snap(20000.0, 20000.1, 1))
        assert engine.circuit_breaker_tripped and mm.order is None


class TestRetunedThresholds:
    def test_momentum_ignores_typical_values(self):
        s = active(MomentumBreakoutStrategy())
        # ~median-to-95th-percentile values: the old 0.15 confidence threshold traded on these
        assert s.process_signal({"up": 0.3, "neutral": 0.5, "down": 0.2}, snap(20000.0, 20000.1, 0, ofi=0.14)) is None

    def test_momentum_enters_on_strong_aligned_signal(self):
        s = active(MomentumBreakoutStrategy())
        trade = s.process_signal({"up": 0.45, "neutral": 0.4, "down": 0.15}, snap(20000.0, 20000.1, 0, ofi=0.15))
        assert trade["side"] == "BUY" and trade["price"] == 20000.1

    def test_momentum_exit_uses_exit_confidence(self):
        s = active(MomentumBreakoutStrategy())
        s.process_signal({"up": 0.45, "neutral": 0.4, "down": 0.15}, snap(20000.0, 20000.1, 0, ofi=0.15))
        # P(down) 0.35 closed the trade under the old hard-coded 0.3
        assert s.process_signal({"up": 0.2, "neutral": 0.45, "down": 0.35}, snap(20000.0, 20000.1, 1, ofi=0.0)) is None
        trade = s.process_signal({"up": 0.1, "neutral": 0.4, "down": 0.5}, snap(20000.0, 20000.1, 2, ofi=0.0))
        assert trade["type"] == "EXIT"

    def test_spoofing_counter_reachable_on_0_1_scale(self):
        s = active(SpoofingCounterStrategy())
        assert s.process_signal(NEUTRAL, snap(20000.0, 20000.1, 0, spoofing_risk=0.2)) is None
        trade = s.process_signal(NEUTRAL, snap(20000.0, 20000.1, 1, spoofing_risk=0.4))
        assert trade["side"] == "SELL"

    def test_stop_and_target_are_reachable_within_three_minutes(self):
        s = MomentumBreakoutStrategy()
        # 99th percentile 3-minute move measured on the replay data was ~0.21%
        assert s.config["stop_loss_pct"] < 0.0021 and s.config["take_profit_pct"] < 0.0021


class TestFees:
    """Paper PnL is net of maker/taker fees (FIX_PLAN P6-3)."""

    def test_taker_round_trip_pays_taker_fee_on_both_sides(self):
        s = active(MomentumBreakoutStrategy())
        size, taker = s.config["position_size"], s.config["taker_fee_pct"]
        s.process_signal({"up": 0.45, "neutral": 0.4, "down": 0.15}, snap(20000.0, 20000.1, 0, ofi=0.15))
        trade = s.process_signal({"up": 0.1, "neutral": 0.4, "down": 0.5}, snap(20010.0, 20010.1, 1, ofi=0.0))
        gross = (20010.0 - 20000.1) * size
        fees = (20000.1 + 20010.0) * size * taker
        assert trade["gross_pnl"] == pytest.approx(gross)
        assert trade["pnl"] == pytest.approx(gross - fees)
        assert s.pnl == pytest.approx(gross - fees) and s.gross_pnl == pytest.approx(gross)
        assert s.fees == pytest.approx(fees)

    def test_zero_fees_give_gross_pnl(self):
        s = active(MomentumBreakoutStrategy())
        s.config.update(maker_fee_pct=0.0, taker_fee_pct=0.0)
        s.process_signal({"up": 0.45, "neutral": 0.4, "down": 0.15}, snap(20000.0, 20000.1, 0, ofi=0.15))
        trade = s.process_signal({"up": 0.1, "neutral": 0.4, "down": 0.5}, snap(20010.0, 20010.1, 1, ofi=0.0))
        assert trade["pnl"] == pytest.approx(trade["gross_pnl"]) and s.fees == 0

    def test_portfolio_reports_gross_net_and_fees(self):
        engine = PortfolioEngine()
        engine.start()
        engine.process_signal({"up": 0.45, "neutral": 0.4, "down": 0.15}, snap(20000.0, 20000.1, 0, ofi=0.15))
        out = engine.process_signal({"up": 0.1, "neutral": 0.4, "down": 0.5}, snap(20010.0, 20010.1, 1, ofi=0.0))
        pnl = out["pnl"]
        assert all(s.position == 0 for s in engine.strategies.values())
        assert pnl["fees"] > 0
        assert pnl["realized"] == pytest.approx(pnl["gross_realized"] - pnl["fees"])
        assert pnl["strategies"]["momentum"]["fees"] == pytest.approx(pnl["fees"])

    def test_reset_clears_fee_totals(self):
        s = active(MomentumBreakoutStrategy())
        s.process_signal({"up": 0.45, "neutral": 0.4, "down": 0.15}, snap(20000.0, 20000.1, 0, ofi=0.15))
        s.reset()
        assert s.fees == 0 and s.gross_pnl == 0 and s.entry_fee == 0


class TestEnableDisable:
    """FIX_PLAN P6-4: mean reversion is off by default; the per-strategy toggle really starts/stops."""

    def test_portfolio_start_skips_mean_reversion(self):
        engine = PortfolioEngine()
        engine.start()
        assert not engine.strategies["mean_reversion"].is_active
        assert all(s.is_active for k, s in engine.strategies.items() if k != "mean_reversion")

    def test_arena_toggle_starts_and_stops_a_strategy(self):
        engine = PortfolioEngine()
        engine.set_config("mean_reversion", {"is_active": True})
        mr = engine.strategies["mean_reversion"]
        assert mr.is_active and mr.config["enabled"] is True and "is_active" not in mr.config
        engine.set_config("momentum", {"is_active": False})
        engine.start()
        assert mr.is_active and not engine.strategies["momentum"].is_active

    def test_disabling_market_making_pulls_its_quote(self):
        engine = PortfolioEngine()
        engine.start()
        mm = engine.strategies["market_making"]
        mm.process_signal(LEAN_UP, snap(20000.0, 20000.1))
        assert mm.order is not None
        engine.set_config("market_making", {"enabled": False})
        assert mm.order is None and not mm.is_active

    def test_window_change_keeps_recent_prices(self):
        mr = active(MeanReversionStrategy())
        for i in range(30):
            mr.process_signal(NEUTRAL, snap(20000.0, 20000.1, i))
        mr.config["mr_window"] = 10
        mr.process_signal(NEUTRAL, snap(20000.0, 20000.1, 31))
        assert mr.prices.maxlen == 10 and len(mr.prices) == 10
