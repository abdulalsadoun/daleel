from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import security
from ..auth import require_auth
from ..config import settings
from ..db import get_session
from ..models import Instance, Target, target_dns_links
from ..providers import PROVIDERS, build_provider
from ..schemas import (
    MASK,
    HealthOut,
    InstanceIn,
    InstanceOut,
    InstanceUpdate,
    ProviderOut,
    TestConnectionIn,
)

router = APIRouter(prefix="/api", tags=["instances"], dependencies=[Depends(require_auth)])


def _provider_cls(type_id: str):
    cls = PROVIDERS.get(type_id)
    if cls is None:
        raise HTTPException(status_code=422, detail=f"Unknown provider type: {type_id}")
    return cls


def _secret_keys(type_id: str) -> set[str]:
    return {f.key for f in _provider_cls(type_id).info.config_fields if f.secret}


def _mask(instance: Instance) -> InstanceOut:
    secrets_ = _secret_keys(instance.provider_type)
    masked = {k: (MASK if k in secrets_ and v else v) for k, v in instance.config.items()}
    return InstanceOut(
        id=instance.id,
        name=instance.name,
        provider_type=instance.provider_type,
        role=instance.role,
        config=masked,
        enabled=instance.enabled,
        created_at=instance.created_at,
    )


@router.get("/providers", response_model=list[ProviderOut])
async def list_providers() -> list[ProviderOut]:
    return [
        ProviderOut(
            type_id=c.info.type_id,
            display_name=c.info.display_name,
            role=c.info.role.value,
            config_fields=[vars(f) for f in c.info.config_fields],
        )
        for c in PROVIDERS.values()
        if not c.info.type_id.startswith("fake_")
    ]


@router.get("/instances", response_model=list[InstanceOut])
async def list_instances(session: AsyncSession = Depends(get_session)) -> list[InstanceOut]:
    rows = (await session.scalars(select(Instance).order_by(Instance.id))).all()
    return [_mask(i) for i in rows]


@router.post("/instances", response_model=InstanceOut, status_code=201)
async def create_instance(
    body: InstanceIn, session: AsyncSession = Depends(get_session)
) -> InstanceOut:
    cls = _provider_cls(body.provider_type)
    dup = await session.scalar(select(Instance).where(Instance.name == body.name))
    if dup is not None:
        raise HTTPException(status_code=409, detail=f"Instance name {body.name!r} is taken")
    encrypted = security.encrypt_config(
        settings.secret_key, body.config, _secret_keys(body.provider_type)
    )
    instance = Instance(
        name=body.name,
        provider_type=body.provider_type,
        role=cls.info.role.value,
        config=encrypted,
        enabled=body.enabled,
    )
    session.add(instance)
    await session.commit()
    return _mask(instance)


@router.patch("/instances/{instance_id}", response_model=InstanceOut)
async def update_instance(
    instance_id: int, body: InstanceUpdate, session: AsyncSession = Depends(get_session)
) -> InstanceOut:
    instance = await session.get(Instance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    if body.name is not None:
        instance.name = body.name.strip()
    if body.enabled is not None:
        instance.enabled = body.enabled
    if body.config is not None:
        secrets_ = _secret_keys(instance.provider_type)
        merged: dict[str, Any] = dict(instance.config)
        for k, v in body.config.items():
            if k in secrets_ and (v == MASK or v == ""):
                continue  # masked/blank secret = keep existing value
            merged[k] = (
                security.encrypt_value(settings.secret_key, str(v)) if k in secrets_ else v
            )
        instance.config = merged
    await session.commit()
    return _mask(instance)


@router.delete("/instances/{instance_id}", status_code=204)
async def delete_instance(instance_id: int, session: AsyncSession = Depends(get_session)) -> None:
    instance = await session.get(Instance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    used_as_proxy = await session.scalar(
        select(Target.id).where(Target.proxy_instance_id == instance_id)
    )
    used_as_dns = await session.scalar(
        select(target_dns_links.c.target_id).where(target_dns_links.c.instance_id == instance_id)
    )
    if used_as_proxy is not None or used_as_dns is not None:
        raise HTTPException(
            status_code=409, detail="Instance is referenced by a target; remove it there first"
        )
    await session.delete(instance)
    await session.commit()


@router.post("/instances/test", response_model=HealthOut)
async def test_unsaved(body: TestConnectionIn) -> HealthOut:
    _provider_cls(body.provider_type)
    provider = build_provider(body.provider_type, body.config)
    try:
        status = await provider.test_connection()
    finally:
        await provider.close()
    return HealthOut(**vars(status))


@router.post("/instances/{instance_id}/test", response_model=HealthOut)
async def test_saved(instance_id: int, session: AsyncSession = Depends(get_session)) -> HealthOut:
    instance = await session.get(Instance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    config = security.decrypt_config(settings.secret_key, dict(instance.config))
    provider = build_provider(instance.provider_type, config)
    try:
        status = await provider.test_connection()
    finally:
        await provider.close()
    return HealthOut(**vars(status))
