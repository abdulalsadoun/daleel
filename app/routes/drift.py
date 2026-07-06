from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import require_auth
from ..db import get_session
from ..services import reconcile

router = APIRouter(prefix="/api", tags=["drift"], dependencies=[Depends(require_auth)])


class AdoptIn(BaseModel):
    domain: str
    target_id: int


@router.get("/drift")
async def drift_scan(session: AsyncSession = Depends(get_session)) -> dict:
    return await reconcile.scan(session)


@router.post("/services/adopt", status_code=201)
async def adopt(body: AdoptIn, session: AsyncSession = Depends(get_session)) -> dict:
    try:
        service = await reconcile.adopt(session, domain=body.domain, target_id=body.target_id)
    except reconcile.AdoptError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "service_id": service.id}
