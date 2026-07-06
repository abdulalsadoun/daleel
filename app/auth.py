"""Admin auth.

One admin password (hash stored in app_settings under
'admin_password_hash'). Sessions are stateless signed tokens:
"<expiry_ts>.<hmac(secret_key, expiry_ts)>" in an httponly cookie —
no session table, survives restarts, invalidated by changing the
secret key or the expiry passing.
"""

from __future__ import annotations

import hashlib
import hmac
import time

from fastapi import Cookie, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import get_session
from .models import AppSetting

COOKIE_NAME = "daleel_session"
ADMIN_HASH_KEY = "admin_password_hash"


def _sign(payload: str) -> str:
    return hmac.new(settings.secret_key.encode(), payload.encode(), hashlib.sha256).hexdigest()


def create_session_token(max_age: int | None = None) -> str:
    expiry = int(time.time()) + (max_age or settings.session_max_age)
    payload = str(expiry)
    return f"{payload}.{_sign(payload)}"


def verify_session_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload)):
        return False
    try:
        return int(payload) > time.time()
    except ValueError:
        return False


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
    if not verify_session_token(daleel_session):
        raise HTTPException(status_code=401, detail="Not authenticated")
