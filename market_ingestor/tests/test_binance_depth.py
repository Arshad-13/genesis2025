"""Unit tests for the Binance partial-depth parsing (FIX_PLAN P1-5, P1-6). No network needed.

Run from market_ingestor/:  python -m pytest tests
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from binance_depth import BinanceDepthClient, parse_depth_message  # noqa: E402


def msg(update_id, bids, asks):
    return json.dumps({"lastUpdateId": update_id, "bids": bids, "asks": asks})


def test_each_message_replaces_the_book():
    """A level that leaves the top-N must disappear (the old client merged and kept it forever)."""
    c = BinanceDepthClient("btcusdt", depth=5)
    first = c.handle_message(msg(1, [["100.0", "1"], ["99.0", "2"]], [["101.0", "1"], ["102.0", "2"]]))
    second = c.handle_message(msg(2, [["100.5", "3"]], [["101.5", "4"]]))
    assert first["bids"] == [(100.0, 1.0), (99.0, 2.0)]
    assert second["bids"] == [(100.5, 3.0)]
    assert second["asks"] == [(101.5, 4.0)]
    assert second["mid_price"] == 101.0


def test_book_is_never_crossed_after_price_moves_through_old_levels():
    c = BinanceDepthClient("btcusdt", depth=5)
    c.handle_message(msg(1, [["100", "1"]], [["101", "1"]]))
    # Price jumps up: old ask 101 would have stayed in a merged book and crossed the new bid 105.
    snap = c.handle_message(msg(2, [["105", "1"], ["104", "1"]], [["106", "1"]]))
    assert snap["bids"][0][0] < snap["asks"][0][0]
    assert all(p >= 106 for p, _ in snap["asks"])


def test_duplicate_update_id_is_skipped():
    c = BinanceDepthClient("btcusdt")
    assert c.handle_message(msg(7, [["100", "1"]], [["101", "1"]])) is not None
    assert c.handle_message(msg(7, [["100", "1"]], [["101", "1"]])) is None
    assert c.stats["duplicates"] == 1


def test_crossed_or_one_sided_messages_are_rejected():
    assert parse_depth_message({"bids": [["101", "1"]], "asks": [["100", "1"]]}, "x", 5, "t") is None
    assert parse_depth_message({"bids": [["100", "1"]], "asks": []}, "x", 5, "t") is None


def test_sorting_zero_qty_and_depth_limit():
    snap = parse_depth_message(
        {"bids": [["98", "1"], ["100", "0"], ["99", "2"], ["97", "1"]], "asks": [["103", "1"], ["101", "1"], ["102", "1"]]},
        "btcusdt", 2, "t")
    assert snap["bids"] == [(99.0, 2.0), (98.0, 1.0)]   # 100 had zero qty; limited to 2 levels
    assert snap["asks"] == [(101.0, 1.0), (102.0, 1.0)]


def test_timestamps_are_honest():
    c = BinanceDepthClient("btcusdt")
    snap = c.handle_message(msg(1, [["100", "1"]], [["101", "1"]]))
    assert snap["exchange_ts"] == ""                 # the stream has no event time
    assert snap["received_ts"].endswith("+00:00")    # receive time is explicit UTC
    assert snap["symbol"] == "BTCUSDT"
