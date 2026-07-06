"""Admin auth — hardened.

Sessions are server-side rows (AuthSession): the cookie carries a random
token, the DB stores only its SHA-256, and logout/`sign out everywhere`
delete rows, which genuinely revokes them. Login is rate-limited per
source IP with a lockout window, and auth failures are recorded to the
activity log.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone

from fastapi import Cookie, Depends, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_session
from .models import AppSetting, AuthSession

COOKIE_NAME = "daleel_session"
ADMIN_HASH_KEY = "admin_password_hash"

# -- login rate limiting (in-memory; resets on restart, which is fine) -------
MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
_ATTEMPTS: dict[str, list[float]] = {}


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit_check(ip: str) -> int:
    """Return seconds until allowed, or 0 if allowed."""
    now = time.time()
    attempts = [t for t in _ATTEMPTS.get(ip, []) if now - t < WINDOW_SECONDS]
    _ATTEMPTS[ip] = attempts
    if len(attempts) >= MAX_FAILURES:
        return int(WINDOW_SECONDS - (now - attempts[0])) + 1
    return 0


def rate_limit_record_failure(ip: str) -> None:
    _ATTEMPTS.setdefault(ip, []).append(time.time())


def rate_limit_clear(ip: str) -> None:
    _ATTEMPTS.pop(ip, None)


# -- sessions -----------------------------------------------------------------

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(db: AsyncSession, ip: str = "", user_agent: str = "") -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.add(
        AuthSession(
            token_hash=_hash_token(token),
            expires_at=now + timedelta(seconds=settings.session_max_age),
            ip=ip[:64],
            user_agent=user_agent[:160],
        )
    )
    # opportunistic cleanup of expired rows
    await db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
    await db.commit()
    return token


async def session_valid(db: AsyncSession, token: str | None) -> bool:
    if not token:
        return False
    row = await db.scalar(
        select(AuthSession).where(AuthSession.token_hash == _hash_token(token))
    )
    if row is None:
        return False
    expires = row.expires_at
    if expires.tzinfo is None:  # SQLite may return naive datetimes
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > datetime.now(timezone.utc)


async def revoke_session(db: AsyncSession, token: str | None) -> None:
    if token:
        await db.execute(
            delete(AuthSession).where(AuthSession.token_hash == _hash_token(token))
        )
        await db.commit()


async def revoke_all_sessions(db: AsyncSession) -> int:
    result = await db.execute(delete(AuthSession))
    await db.commit()
    return result.rowcount or 0


# -- setup state / dependency --------------------------------------------------

async def get_admin_hash(session: AsyncSession) -> str | None:
    row = await session.scalar(select(AppSetting).where(AppSetting.key == ADMIN_HASH_KEY))
    return row.value if row else None


async def needs_setup(session: AsyncSession) -> bool:
    return await get_admin_hash(session) is None


async def require_auth(
    daleel_session: str | None = Cookie(default=None, alias=COOKIE_NAME),
    session: AsyncSession = Depends(get_session),
) -> None:
    if await needs_setup(session):
        raise HTTPException(status_code=409, detail="Setup required")
    if not await session_valid(session, daleel_session):
        raise HTTPException(status_code=401, detail="Not authenticated")
