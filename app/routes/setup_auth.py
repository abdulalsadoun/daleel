from __future__ import annotations

import asyncio

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from .. import auth, security
from ..config import settings
from ..db import get_session
from ..models import AppSetting
from ..schemas import LoginRequest, SetupInit
from ..services.events import emit

router = APIRouter(prefix="/api", tags=["auth"])


class ChangePassword(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8)


@router.get("/setup/status")
async def setup_status(session: AsyncSession = Depends(get_session)) -> dict:
    return {"needs_setup": await auth.needs_setup(session)}


@router.post("/setup/init", status_code=201)
async def setup_init(
    body: SetupInit,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if not await auth.needs_setup(session):
        raise HTTPException(status_code=403, detail="Setup already completed")
    session.add(
        AppSetting(key=auth.ADMIN_HASH_KEY, value=security.hash_password(body.admin_password))
    )
    await session.commit()
    await _issue_cookie(session, request, response)
    return {"ok": True}


@router.post("/auth/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    ip = auth.client_ip(request)
    wait = auth.rate_limit_check(ip)
    if wait > 0:
        await emit(session, "auth", "bad",
                   f"**Login locked out** from `{ip}` \u2014 too many failures", notify=True)
        raise HTTPException(status_code=429, detail=f"Too many attempts. Try again in {wait}s")

    stored = await auth.get_admin_hash(session)
    if stored is None:
        raise HTTPException(status_code=409, detail="Setup required")
    if not security.verify_password(body.password, stored):
        auth.rate_limit_record_failure(ip)
        await asyncio.sleep(0.3)  # slow down brute force
        await emit(session, "auth", "warn", f"**Failed login** from `{ip}`", notify=False)
        raise HTTPException(status_code=401, detail="Wrong password")

    auth.rate_limit_clear(ip)
    await _issue_cookie(session, request, response)
    return {"ok": True}


@router.post("/auth/logout")
async def logout(
    response: Response,
    session: AsyncSession = Depends(get_session),
    daleel_session: str | None = Cookie(default=None, alias=auth.COOKIE_NAME),
) -> dict:
    await auth.revoke_session(session, daleel_session)  # server-side revocation
    response.delete_cookie(auth.COOKIE_NAME)
    return {"ok": True}


@router.post("/auth/logout-all", dependencies=[Depends(auth.require_auth)])
async def logout_all(
    response: Response, session: AsyncSession = Depends(get_session)
) -> dict:
    n = await auth.revoke_all_sessions(session)
    response.delete_cookie(auth.COOKIE_NAME)
    await emit(session, "auth", "ok", f"**All sessions revoked** ({n} signed out)", notify=False)
    return {"ok": True, "revoked": n}


@router.post("/auth/change-password", dependencies=[Depends(auth.require_auth)])
async def change_password(
    body: ChangePassword,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    stored = await auth.get_admin_hash(session)
    if not security.verify_password(body.current_password, stored or ""):
        raise HTTPException(status_code=401, detail="Current password is wrong")
    row = await session.get(AppSetting, auth.ADMIN_HASH_KEY)
    row.value = security.hash_password(body.new_password)
    await session.commit()
    await auth.revoke_all_sessions(session)  # old sessions die with the old password
    await _issue_cookie(session, request, response)  # keep this one signed in
    await emit(session, "auth", "ok", "**Admin password changed** \u2014 other sessions revoked", notify=True)
    return {"ok": True}


async def _issue_cookie(session: AsyncSession, request: Request, response: Response) -> None:
    token = await auth.create_session(
        session, ip=auth.client_ip(request), user_agent=request.headers.get("user-agent", "")
    )
    response.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=settings.session_max_age,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
