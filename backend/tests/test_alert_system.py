"""AlertSystem: lazy rule reload after restart (P4-4), per-rule cooldown and one writer thread (P4-5).

Uses an in-memory SQLite database in place of PostgreSQL.
"""
import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.services.alerts as alerts_mod
from app.models.alert import CustomAlertHistory, CustomAlertRule
from app.services.alerts import AlertSystem


@pytest.fixture
def db(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    CustomAlertRule.__table__.create(engine)
    CustomAlertHistory.__table__.create(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(alerts_mod, "SessionLocal", Session)
    yield Session
    engine.dispose()


@pytest.fixture
def systems():
    created = []

    def make(**kwargs):
        system = AlertSystem(**kwargs)
        created.append(system)
        return system

    yield make
    for system in created:
        system.stop()


def writer_threads():
    return [t for t in threading.enumerate() if t.name == "alert-writer"]


def history_count(Session, session_id="s1"):
    db = Session()
    try:
        return db.query(CustomAlertHistory).filter(CustomAlertHistory.session_id == session_id).count()
    finally:
        db.close()


def test_saved_rules_are_loaded_after_restart_on_lookup(db, systems):
    before = systems()
    rule = before.add_rule("s1", "spread", ">", 1.0)
    assert rule["id"] != 999

    after_restart = systems()           # fresh process: empty cache
    rules = after_restart.get_rules("s1")
    assert [(r["metric_name"], r["operator"], r["threshold_value"]) for r in rules] == [("spread", ">", 1.0)]
    assert after_restart.get_rules("other") == []


def test_evaluate_loads_rules_in_background_without_blocking(db, systems):
    systems().add_rule("s1", "spread", ">", 1.0)

    restarted = systems()
    # First evaluation only schedules the load: it never queries the DB on the caller's thread.
    first = restarted.evaluate("s1", {"spread": 5.0})
    assert restarted.flush()
    second = restarted.evaluate("s1", {"spread": 5.0})
    assert first == []          # rules not in the cache yet
    assert len(second) == 1     # loaded by the background writer, now evaluated


def test_add_rule_after_restart_keeps_saved_rules(db, systems):
    systems().add_rule("s1", "spread", ">", 1.0)
    restarted = systems()
    restarted.add_rule("s1", "ofi", "<", -0.5)
    assert sorted(r["metric_name"] for r in restarted.get_rules("s1")) == ["ofi", "spread"]


def test_clear_rules_is_not_undone_by_a_late_load(db, systems):
    systems().add_rule("s1", "spread", ">", 1.0)
    restarted = systems()
    restarted.clear_rules("s1")
    restarted.load_rules_for_session("s1")   # e.g. a background load that finishes late
    assert restarted.get_rules("s1") == []


def test_no_database_still_works(monkeypatch, systems):
    monkeypatch.setattr(alerts_mod, "SessionLocal", None)
    system = systems(cooldown_seconds=0)
    system.add_rule("s1", "spread", ">", 1.0)
    assert len(system.evaluate("s1", {"spread": 2.0})) == 1
    assert writer_threads() == []            # nothing to persist, no thread started


def test_cooldown_suppresses_repeats_per_rule(db, systems):
    system = systems(cooldown_seconds=30)
    system.add_rule("s1", "spread", ">", 1.0)
    system.add_rule("s1", "ofi", ">", 0.1)
    snap = {"spread": 2.0, "ofi": 0.5}

    first = system.evaluate("s1", snap)
    assert sorted(a["metric_name"] for a in first) == ["ofi", "spread"]
    for _ in range(50):
        assert system.evaluate("s1", snap) == []
    assert system.stats["suppressed_by_cooldown"] == 100
    assert system.flush()
    assert history_count(db) == 2

    # Another session's identical rule has its own cooldown
    system.add_rule("s2", "spread", ">", 1.0)
    assert len(system.evaluate("s2", {"spread": 2.0})) == 1


def test_rule_fires_again_after_cooldown(db, systems):
    system = systems(cooldown_seconds=0.05)
    system.add_rule("s1", "spread", ">", 1.0)
    assert len(system.evaluate("s1", {"spread": 2.0})) == 1
    assert system.evaluate("s1", {"spread": 2.0}) == []
    time.sleep(0.06)
    assert len(system.evaluate("s1", {"spread": 2.0})) == 1


def test_cooldown_default_comes_from_config():
    from app.config import ALERT_COOLDOWN_SECONDS
    assert AlertSystem().cooldown_seconds == ALERT_COOLDOWN_SECONDS


def test_one_writer_thread_for_many_alerts(db, systems):
    system = systems(cooldown_seconds=0)
    system.add_rule("s1", "spread", ">", 1.0)
    threads_before = threading.active_count()
    for _ in range(200):
        assert len(system.evaluate("s1", {"spread": 2.0})) == 1
    assert len(writer_threads()) == 1
    assert threading.active_count() <= threads_before + 1
    assert system.flush()
    assert history_count(db) == 200


def test_stop_drains_queue_and_writer_restarts(db, systems):
    system = systems(cooldown_seconds=0)
    system.add_rule("s1", "spread", ">", 1.0)
    for _ in range(20):
        system.evaluate("s1", {"spread": 2.0})
    system.stop()
    assert writer_threads() == []
    assert history_count(db) == 20           # everything queued before stop() was written

    system.evaluate("s1", {"spread": 2.0})    # next job restarts the writer
    assert system.flush()
    assert history_count(db) == 21


def test_non_numeric_metric_is_ignored(db, systems):
    system = systems(cooldown_seconds=0)
    system.add_rule("s1", "spread", ">", 1.0)
    assert system.evaluate("s1", {"spread": None}) == []


def test_app_lifespan_stops_the_shared_writer():
    """app.main's shutdown drains and stops app.state.alert_system's writer thread."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.state import alert_system

    with TestClient(app):
        alert_system.start()                  # as if an alert had been persisted
        assert len(writer_threads()) == 1
    assert writer_threads() == []
