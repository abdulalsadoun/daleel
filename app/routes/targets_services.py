from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import require_auth
from ..db import get_session
from ..models import Instance, Record, RecordStatus, Service, Target
from ..schemas import PublishOut, RecordOut, ServiceIn, ServiceOut, TargetIn, TargetOut
from ..services import orchestrator

router = APIRouter(prefix="/api", tags=["targets", "services"], dependencies=[Depends(require_auth)])


# -- targets -----------------------------------------------------------------

def _target_out(t: Target) -> TargetOut:
    return TargetOut(
        id=t.id,
        name=t.name,
        proxy_instance_id=t.proxy_instance_id,
        dns_instance_ids=[i.id for i in t.dns_instances],
        default_cname_target=t.default_cname_target,
        default_certificate_id=t.default_certificate_id,
    )


@router.get("/targets", response_model=list[TargetOut])
async def list_targets(session: AsyncSession = Depends(get_session)) -> list[TargetOut]:
    rows = (
        await session.scalars(
            select(Target).options(selectinload(Target.dns_instances)).order_by(Target.id)
        )
    ).all()
    return [_target_out(t) for t in rows]


@router.post("/targets", response_model=TargetOut, status_code=201)
async def create_target(body: TargetIn, session: AsyncSession = Depends(get_session)) -> TargetOut:
    proxy = await session.get(Instance, body.proxy_instance_id)
    if proxy is None or proxy.role != "proxy":
        raise HTTPException(status_code=422, detail="proxy_instance_id must be a proxy instance")
    dns_instances: list[Instance] = []
    for iid in body.dns_instance_ids:
        inst = await session.get(Instance, iid)
        if inst is None or inst.role != "dns":
            raise HTTPException(status_code=422, detail=f"Instance {iid} is not a DNS instance")
        dns_instances.append(inst)
    dup = await session.scalar(select(Target).where(Target.name == body.name))
    if dup is not None:
        raise HTTPException(status_code=409, detail=f"Target name {body.name!r} is taken")
    target = Target(
        name=body.name,
        proxy_instance_id=body.proxy_instance_id,
        default_cname_target=body.default_cname_target,
        default_certificate_id=body.default_certificate_id,
        dns_instances=dns_instances,
    )
    session.add(target)
    await session.commit()
    await session.refresh(target, ["dns_instances"])
    return _target_out(target)


@router.delete("/targets/{target_id}", status_code=204)
async def delete_target(target_id: int, session: AsyncSession = Depends(get_session)) -> None:
    target = await session.get(Target, target_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Target not found")
    in_use = await session.scalar(select(Service.id).where(Service.target_id == target_id))
    if in_use is not None:
        raise HTTPException(status_code=409, detail="Target has published services")
    await session.delete(target)
    await session.commit()


# -- services ----------------------------------------------------------------

def _sync_status(records: list[Record]) -> str:
    if not records:
        return "failed"
    statuses = {r.status for r in records}
    if statuses <= {RecordStatus.ACTIVE}:
        return "synced"
    if RecordStatus.ACTIVE in statuses:
        return "degraded"
    return "failed"


def _service_out(s: Service) -> ServiceOut:
    recs = [
        RecordOut(
            id=r.id,
            instance_id=r.instance_id,
            instance_name=r.instance.name,
            kind=r.kind,
            status=r.status.value,
            detail=r.detail,
            external_ref=r.external_ref,
            updated_at=r.updated_at,
        )
        for r in s.records
    ]
    return ServiceOut(
        id=s.id,
        name=s.name,
        domain=s.domain,
        forward_ip=s.forward_ip,
        forward_port=s.forward_port,
        forward_scheme=s.forward_scheme,
        target_id=s.target_id,
        created_at=s.created_at,
        records=recs,
        sync_status=_sync_status(s.records),
    )


_service_query = select(Service).options(
    selectinload(Service.records).selectinload(Record.instance)
)


@router.get("/services", response_model=list[ServiceOut])
async def list_services(session: AsyncSession = Depends(get_session)) -> list[ServiceOut]:
    rows = (await session.scalars(_service_query.order_by(Service.id))).all()
    return [_service_out(s) for s in rows]


@router.post("/services", response_model=PublishOut, status_code=201)
async def publish(body: ServiceIn, session: AsyncSession = Depends(get_session)) -> PublishOut:
    try:
        result = await orchestrator.publish_service(
            session,
            name=body.name,
            domain=body.domain,
            forward_ip=body.forward_ip,
            forward_port=body.forward_port,
            forward_scheme=body.forward_scheme,
            target_id=body.target_id,
        )
    except orchestrator.OrchestratorError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    service = await session.scalar(_service_query.where(Service.id == result.service.id))
    return PublishOut(
        service=_service_out(service),
        fully_synced=result.fully_synced,
        dns_results=result.dns_results,
    )


@router.delete("/services/{service_id}")
async def unpublish(service_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    try:
        all_ok = await orchestrator.unpublish_service(session, service_id)
    except orchestrator.OrchestratorError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": all_ok, "detail": "" if all_ok else "Some records failed to delete; see drift view"}


@router.post("/records/{record_id}/retry")
async def retry(record_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    ok = await orchestrator.retry_record(session, record_id)
    if not ok:
        rec = await session.get(Record, record_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="Record not found")
    return {"ok": ok}
