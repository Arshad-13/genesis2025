"""Deleted users lose access within USER_CHECK_TTL_SECONDS, not when their token expires (FIX_PLAN P3-9)."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

import app.api.auth as auth
from app.core import database
from app.core.security import create_access_token
from app.main import app
from app.models.user import User


@pytest.fixture
def users_db(monkeypatch):
    """An in-memory users table standing in for DATABASE_URL, with user 1 in it."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    User.metadata.create_all(engine, tables=[User.__table__])
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(User(id=1, name="a", email="a@example.com", hashed_password="x"))
        db.commit()
    monkeypatch.setattr(database, "SessionLocal", Session)
    monkeypatch.setattr(auth, "_user_cache", {})
    monkeypatch.delenv("TEST_AUTH_BYPASS", raising=False)
    yield Session


def _delete_user(Session, user_id):
    with Session() as db:
        db.query(User).filter(User.id == user_id).delete()
        db.commit()


def _bearer(user_id):
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user_id)})}"}


def test_deleted_user_gets_401(users_db):
    client = TestClient(app)
    assert client.get("/alerts/stats", headers=_bearer(1)).status_code == 200
    _delete_user(users_db, 1)
    auth.forget_user(1)
    r = client.get("/alerts/stats", headers=_bearer(1))
    assert r.status_code == 401
    assert r.json()["detail"] == "User no longer exists"
    # Also on routes that don't read the user id
    assert client.get("/engine/status", headers=_bearer(1)).status_code == 401


def test_unknown_user_id_gets_401(users_db):
    assert TestClient(app).get("/alerts/stats", headers=_bearer(999)).status_code == 401


def test_answer_is_cached_for_the_ttl(users_db, monkeypatch):
    monkeypatch.setattr(auth, "USER_CHECK_TTL_SECONDS", 3600)
    assert auth.user_exists(1) is True
    _delete_user(users_db, 1)
    assert auth.user_exists(1) is True  # still cached
    monkeypatch.setattr(auth, "USER_CHECK_TTL_SECONDS", 0)
    assert auth.user_exists(1) is False  # re-checked once the TTL has passed


def test_lookup_failure_keeps_last_known_state(users_db, monkeypatch):
    assert auth.user_exists(1) is True
    monkeypatch.setattr(auth, "USER_CHECK_TTL_SECONDS", 0)

    def broken():
        raise RuntimeError("users DB down")

    monkeypatch.setattr(database, "SessionLocal", broken)
    assert auth.user_exists(1) is True       # last known answer
    assert auth.user_exists(42) is True      # no answer yet: accepted rather than locking everyone out


def test_no_database_url_accepts_any_id(monkeypatch):
    monkeypatch.setattr(database, "SessionLocal", None)
    assert auth.user_exists(12345) is True


def test_deleted_user_websocket_is_refused(users_db):
    _delete_user(users_db, 1)
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/deleted-user-session", headers=_bearer(1)) as ws:
            ws.receive_json()
    assert exc.value.code == 1008
