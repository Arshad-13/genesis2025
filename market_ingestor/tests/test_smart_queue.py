"""Tests for the bounded, drop-oldest SmartQueue (FIX_PLAN P4-6). No network needed.

Run from market_ingestor/:  python -m pytest tests
"""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main  # noqa: E402
from main import DEFAULT_QUEUE_MAXSIZE, SmartQueue, queue_maxsize_from_env  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def test_queue_is_bounded_and_drops_oldest():
    async def scenario():
        q = SmartQueue(maxsize=3)
        results = [await q.put_smart(i) for i in range(5)]
        items = [q.get_nowait() for _ in range(q.qsize())]
        return q, results, items

    q, results, items = run(scenario())
    assert results == [True, True, True, False, False]   # the last two puts evicted something
    assert items == [2, 3, 4]                             # oldest (0, 1) dropped, freshest kept
    assert q.dropped_count == 2


def test_put_never_blocks_when_full():
    async def scenario():
        q = SmartQueue(maxsize=1)
        for i in range(100):
            await asyncio.wait_for(q.put_smart(i), timeout=0.5)
        return q

    q = run(scenario())
    assert q.qsize() == 1
    assert q.get_nowait() == 99
    assert q.dropped_count == 99


def test_drop_stats():
    async def scenario():
        q = SmartQueue(maxsize=2)
        for i in range(4):
            await q.put_smart(i)
        stats_full = q.get_stats()
        q.get_nowait()
        await q.put_smart(4)  # room available: no drop, consecutive counter resets
        return stats_full, q.get_stats()

    full, after = run(scenario())
    assert full["max_size"] == 2
    assert full["queue_size"] == 2
    assert full["utilization_percent"] == 100
    assert full["total_dropped"] == 2
    assert full["consecutive_drops"] == 2
    assert full["last_drop_ago_seconds"] is not None
    assert after["total_dropped"] == 2
    assert after["consecutive_drops"] == 0


def test_unbounded_queue_is_rejected():
    with pytest.raises(ValueError):
        SmartQueue(maxsize=0)


def test_maxsize_from_env(monkeypatch):
    monkeypatch.delenv("INGESTOR_QUEUE_MAXSIZE", raising=False)
    assert queue_maxsize_from_env() == DEFAULT_QUEUE_MAXSIZE
    monkeypatch.setenv("INGESTOR_QUEUE_MAXSIZE", "250")
    assert queue_maxsize_from_env() == 250
    for bad in ("0", "-5", "lots"):
        monkeypatch.setenv("INGESTOR_QUEUE_MAXSIZE", bad)
        with pytest.raises(ValueError):
            queue_maxsize_from_env()


def test_servicer_uses_bounded_queue(monkeypatch):
    monkeypatch.setenv("INGESTOR_QUEUE_MAXSIZE", "42")

    async def scenario():
        return main.LiveFeedServicer()

    servicer = run(scenario())
    assert servicer.queue.maxsize == 42
