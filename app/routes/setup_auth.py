from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from .. import auth, security
from ..config import settings
from ..db import get_session
from ..models import AppSetting
from ..schemas import LoginRequest, SetupInit

router = APIRouter(prefix="/api", tags=["auth"])


@router.get("/setup/status")
async def setup_status(session: AsyncSession = Depends(get_session)) -> dict:
    return {"needs_setup": await auth.needs_setup(session)}


@router.post("/setup/init", status_code=201)
async def setup_init(
    body: SetupInit,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if not await auth.needs_setup(session):
        raise HTTPException(status_code=403, detail="Setup already completed")
    session.add(
        AppSetting(key=auth.ADMIN_HASH_KEY, value=security.hash_password(body.admin_password))
    )
    await session.commit()
    _set_cookie(response)  # log the founder in immediately
    return {"ok": True}


@router.post("/auth/login")
async def login(
    body: LoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    stored = await auth.get_admin_hash(session)
    if stored is None:
        raise HTTPException(status_code=409, detail="Setup required")
    if not security.verify_password(body.password, stored):
        raise HTTPException(status_code=401, detail="Wrong password")
    _set_cookie(response)
    return {"ok": True}


@router.post("/auth/logout")
async def logout(response: Response) -> dict:
    response.delete_cookie(auth.COOKIE_NAME)
    return {"ok": True}


def _set_cookie(response: Response) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.create_session_token(),
        max_age=settings.session_max_age,
        httponly=True,
        samesite="lax",
    )
