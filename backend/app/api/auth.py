"""Authentication routes (/auth/*): register, login, logout, me. JWT is stored in an httpOnly cookie.

Also the identity helpers other routes use: ``get_current_user_id`` (dependency) and
``resolve_user_id`` (shared by the HTTP middleware and the WebSocket handshake).
"""
import logging
import os
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from app.config import USER_CHECK_TTL_SECONDS
from app.core import database
from app.core.database import get_db
from app.core.security import verify_password, get_password_hash, create_access_token, decode_access_token, ACCESS_TOKEN_EXPIRE_MINUTES
from app.models.user import User
from app.schemas.auth import UserRegister, UserLogin, UserResponse
from fastapi.security import OAuth2PasswordBearer

logger = logging.getLogger(__name__)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login", auto_error=False)
router = APIRouter(prefix="/auth", tags=["Authentication"])

TOKEN_COOKIE_KEY = "access_token"


def _auth_response(user: User, access_token: str) -> JSONResponse:
    response = JSONResponse(content={
        "token_type": "bearer",
        "user": UserResponse(
            id=user.id,
            name=user.name,
            email=user.email,
            created_at=user.created_at.isoformat()
        ).model_dump()
    })
    response.set_cookie(
        key=TOKEN_COOKIE_KEY,
        value=access_token,
        httponly=True,
        secure=False,
        samesite="lax",
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path="/"
    )
    return response


def _verify_token(token: str) -> dict | None:
    payload = decode_access_token(token)
    if payload is None or payload.get("sub") is None:
        return None
    return payload


# User id used for requests and WebSockets without a token while TEST_AUTH_BYPASS=true.
# Real user ids start at 1, so 0 never collides with an account.
BYPASS_USER_ID = 0


def auth_bypass_enabled() -> bool:
    """True only in the test suite (TEST_AUTH_BYPASS=true). Read at call time so tests can toggle it."""
    return os.getenv("TEST_AUTH_BYPASS", "").lower() == "true"


def token_from(cookies, headers) -> str | None:
    """The JWT from the access_token cookie, or from an `Authorization: Bearer` header."""
    token = cookies.get(TOKEN_COOKIE_KEY)
    if not token:
        auth_header = headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
    return token or None


_user_cache: dict[int, tuple[bool, float]] = {}  # user id -> (exists, monotonic time checked)
_user_cache_lock = threading.Lock()


def user_exists(user_id: int) -> bool:
    """Whether the users table still has this id, cached for USER_CHECK_TTL_SECONDS (FIX_PLAN P3-9).

    A signed token alone used to be enough, so a deleted account kept access until its token
    expired (24 h by default). Without DATABASE_URL (tests, DB-less dev) there is no users table
    to ask and every id is accepted. If the lookup fails, the last known answer stands (or the id
    is accepted): an outage of the users DB shouldn't log everyone out.
    """
    if database.SessionLocal is None:
        return True
    now = time.monotonic()
    with _user_cache_lock:
        cached = _user_cache.get(user_id)
    if cached is not None and now - cached[1] < USER_CHECK_TTL_SECONDS:
        return cached[0]
    try:
        db = database.SessionLocal()
        try:
            exists = db.query(User.id).filter(User.id == user_id).first() is not None
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"User lookup for id {user_id} failed, keeping last known state: {e}")
        return cached[0] if cached is not None else True
    with _user_cache_lock:
        _user_cache[user_id] = (exists, now)
    return exists


def forget_user(user_id: int) -> None:
    """Drop the cached answer for a user (call after deleting the account)."""
    with _user_cache_lock:
        _user_cache.pop(user_id, None)


def _sub_as_int(payload: dict) -> int | None:
    try:
        return int(payload["sub"])
    except (ValueError, TypeError, KeyError):
        return None


def user_id_from_token(token: str | None) -> int | None:
    """The integer user id (`sub` claim) of a valid token whose user still exists, else None."""
    if not token:
        return None
    payload = _verify_token(token)
    if payload is None:
        return None
    user_id = _sub_as_int(payload)
    if user_id is None or not user_exists(user_id):
        return None
    return user_id


def resolve_user_id(cookies, headers) -> int | None:
    """User id for a request or WebSocket handshake.

    A valid token always wins. Without one, the test bypass maps to BYPASS_USER_ID; otherwise None.
    """
    user_id = user_id_from_token(token_from(cookies, headers))
    if user_id is None and auth_bypass_enabled():
        return BYPASS_USER_ID
    return user_id


def get_current_user_id(request: Request) -> int:
    """Dependency: the caller's user id, taken from the JWT the middleware already verified.

    Uses the token's `sub` claim, checked against the users table through a short cache
    (``user_exists``; skipped without DATABASE_URL). Raises 401 when the token has no integer
    `sub` or its user was deleted.
    """
    user_id = getattr(request.state, "user_id", None)
    if user_id is None:
        user_id = resolve_user_id(request.cookies, request.headers)
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials"
        )
    return user_id


async def get_current_user(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
):
    if token is None:
        token = request.cookies.get(TOKEN_COOKIE_KEY)

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated"
        )

    payload = _verify_token(token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials"
        )

    try:
        user_id_int = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials"
        )

    user = db.query(User).filter(User.id == user_id_int).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    return user

@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(user_data: UserRegister, db: Session = Depends(get_db)):
    """Create a user account (name, email, password)."""
    existing_user = db.query(User).filter(User.email == user_data.email).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )

    hashed_password = get_password_hash(user_data.password)
    new_user = User(
        name=user_data.name,
        email=user_data.email,
        hashed_password=hashed_password
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    access_token = create_access_token(data={"sub": str(new_user.id), "email": new_user.email})
    return _auth_response(new_user, access_token)


@router.post("/login")
async def login(user_data: UserLogin, db: Session = Depends(get_db)):
    """Verify credentials and set the JWT access_token httpOnly cookie."""
    user = db.query(User).filter(User.email == user_data.email).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    if not verify_password(user_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )

    access_token = create_access_token(data={"sub": str(user.id), "email": user.email})
    return _auth_response(user, access_token)


@router.post("/logout")
async def logout():
    """Clear the access_token cookie."""
    response = JSONResponse(content={"status": "logged_out"})
    response.delete_cookie(key=TOKEN_COOKIE_KEY, path="/")
    return response


@router.get("/me", response_model=UserResponse)
async def me(current_user: User = Depends(get_current_user)):
    """Return the current user's profile."""
    return UserResponse(
        id=current_user.id,
        name=current_user.name,
        email=current_user.email,
        created_at=current_user.created_at.isoformat()
    )
