"""Publish/unpublish orchestration.

Semantics (decided up front, documented here so they never surprise us):

publish:
  1. Proxy host creation is the anchor. If it fails, the whole publish
     fails and nothing is left behind.
  2. DNS records are then created best-effort per instance. Each attempt
     writes a ledger Record row: ACTIVE on success, FAILED with detail on
     error. Partial failure is a *visible state*, not an exception — the
     drift view surfaces FAILED rows with a retry action.

unpublish:
  Best-effort teardown of every ledger row; remote 404s count as success
  (the thing is gone, which is what we wanted). Rows that fail to delete
  stay in DELETING state with detail, again surfaced for retry.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Instance, Record, RecordStatus, Service, Target
from ..providers import build_provider
from ..providers.base import DnsProvider, HostRef, ProxyProvider, RecordRef, SslConfig
from ..security import decrypt_config
from .events import emit


@dataclass
class PublishResult:
    service: Service
    proxy_ok: bool
    dns_results: dict[str, bool] = field(default_factory=dict)  # instance name -> ok

    @property
    def fully_synced(self) -> bool:
        return self.proxy_ok and all(self.dns_results.values())


class OrchestratorError(RuntimeError):
    pass


def _provider_for(instance: Instance):
    config = decrypt_config(settings.secret_key, dict(instance.config))
    return build_provider(instance.provider_type, config)


async def publish_service(
    session: AsyncSession,
    *,
    name: str,
    domain: str,
    forward_ip: str,
    forward_port: int,
    target_id: int,
    forward_scheme: str = "http",
    on_step=None,
) -> PublishResult:
    async def step(**ev):
        if on_step:
            await on_step(ev)
    target = await session.scalar(
        select(Target)
        .options(selectinload(Target.dns_instances))
        .where(Target.id == target_id)
    )
    if target is None:
        raise OrchestratorError(f"Target {target_id} not found")

    existing = await session.scalar(select(Service).where(Service.domain == domain))
    if existing is not None:
        raise OrchestratorError(f"A service for {domain} already exists")

    proxy_instance = await session.get(Instance, target.proxy_instance_id)
    if proxy_instance is None or not proxy_instance.enabled:
        raise OrchestratorError("Target's proxy instance is missing or disabled")

    service = Service(
        name=name,
        domain=domain,
        forward_ip=forward_ip,
        forward_port=forward_port,
        forward_scheme=forward_scheme,
        target_id=target.id,
    )
    session.add(service)
    await session.flush()

    # -- 1. anchor: proxy host ------------------------------------------
    proxy = _provider_for(proxy_instance)
    assert isinstance(proxy, ProxyProvider)
    proxy_record = Record(
        service_id=service.id, instance_id=proxy_instance.id, kind="proxy_host"
    )
    session.add(proxy_record)
    await step(instance=proxy_instance.name, kind="proxy_host", status="running")
    try:
        ssl = SslConfig(certificate_id=target.default_certificate_id)
        host_ref = await proxy.create_host(
            domain, forward_ip, forward_port, ssl=ssl, forward_scheme=forward_scheme
        )
        proxy_record.external_ref = host_ref.external_id
        proxy_record.status = RecordStatus.ACTIVE
        await step(instance=proxy_instance.name, kind="proxy_host", status="ok")
    except Exception as exc:
        await step(instance=proxy_instance.name, kind="proxy_host", status="fail", detail=str(exc)[:200])
        # Anchor failed: abort the publish entirely, leave nothing behind.
        await session.rollback()
        raise OrchestratorError(f"Proxy host creation failed: {exc}") from exc
    finally:
        await proxy.close()

    # -- 2. fan-out: DNS records, best effort ---------------------------
    result = PublishResult(service=service, proxy_ok=True)
    dns_instances = list(target.dns_instances)
    for inst in dns_instances:
        rec = Record(service_id=service.id, instance_id=inst.id, kind="cname")
        session.add(rec)
        if not inst.enabled:
            rec.status = RecordStatus.FAILED
            rec.detail = "Instance disabled"
            result.dns_results[inst.name] = False
            await step(instance=inst.name, kind="cname", status="fail", detail="disabled")
            continue
        await step(instance=inst.name, kind="cname", status="running")
        dns = _provider_for(inst)
        assert isinstance(dns, DnsProvider)
        try:
            ref = await dns.create_record(domain, target.default_cname_target)
            rec.external_ref = ref.external_id
            rec.status = RecordStatus.ACTIVE
            result.dns_results[inst.name] = True
            await step(instance=inst.name, kind="cname", status="ok")
        except Exception as exc:
            rec.status = RecordStatus.FAILED
            rec.detail = str(exc)[:500]
            result.dns_results[inst.name] = False
            await step(instance=inst.name, kind="cname", status="fail", detail=str(exc)[:200])
        finally:
            await dns.close()

    await session.commit()
    details = [{"instance": proxy_instance.name, "kind": "proxy_host", "status": "ok"}] + [
        {"instance": n, "kind": "cname", "status": "ok" if ok else "fail"}
        for n, ok in result.dns_results.items()
    ]
    if result.fully_synced:
        await emit(session, "publish", "ok",
                   f"**Published** `{domain}` \u2192 `{forward_ip}:{forward_port}` \u2014 fully in sync", details)
    else:
        failed = ", ".join(n for n, ok in result.dns_results.items() if not ok)
        await emit(session, "publish", "warn",
                   f"**Published** `{domain}` \u2192 `{forward_ip}:{forward_port}` \u2014 DNS failed on: {failed}", details)
    return result


async def retry_record(session: AsyncSession, record_id: int) -> bool:
    """Retry a FAILED dns record from the drift view."""
    rec = await session.get(Record, record_id)
    if rec is None or rec.kind != "cname" or rec.status != RecordStatus.FAILED:
        return False
    service = await session.get(Service, rec.service_id)
    instance = await session.get(Instance, rec.instance_id)
    target = await session.get(Target, service.target_id)
    dns = _provider_for(instance)
    assert isinstance(dns, DnsProvider)
    try:
        ref = await dns.create_record(service.domain, target.default_cname_target)
        rec.external_ref = ref.external_id
        rec.status = RecordStatus.ACTIVE
        rec.detail = ""
        await session.commit()
        await emit(session, "repair", "ok",
                   f"**Repaired** CNAME for `{service.domain}` on `{instance.name}`",
                   [{"instance": instance.name, "kind": "cname", "status": "ok"}])
        return True
    except Exception as exc:
        rec.detail = str(exc)[:500]
        await session.commit()
        return False
    finally:
        await dns.close()


async def unpublish_service(session: AsyncSession, service_id: int, on_step=None) -> bool:
    async def step(**ev):
        if on_step:
            await on_step(ev)
    """Tear down everything in the ledger for a service.

    Returns True if every row was removed and the service deleted; False
    if some rows failed (they stay in DELETING with detail for retry).
    """
    service = await session.get(Service, service_id)
    if service is None:
        raise OrchestratorError(f"Service {service_id} not found")

    all_ok = True
    records = (
        await session.scalars(select(Record).where(Record.service_id == service.id))
    ).all()
    detail_rows = []
    for rec in records:
        instance = await session.get(Instance, rec.instance_id)
        provider = _provider_for(instance)
        await step(instance=instance.name, kind=rec.kind, status="running")
        try:
            if rec.kind == "proxy_host":
                assert isinstance(provider, ProxyProvider)
                await provider.delete_host(
                    HostRef(
                        domain=service.domain,
                        forward_host=service.forward_ip,
                        forward_port=service.forward_port,
                        external_id=rec.external_ref,
                    )
                )
            else:
                assert isinstance(provider, DnsProvider)
                await provider.delete_record(
                    RecordRef(name=service.domain, target="", external_id=rec.external_ref)
                )
            await session.delete(rec)
            detail_rows.append({"instance": instance.name, "kind": rec.kind, "status": "ok"})
            await step(instance=instance.name, kind=rec.kind, status="ok")
        except Exception as exc:
            rec.status = RecordStatus.DELETING
            rec.detail = str(exc)[:500]
            all_ok = False
            detail_rows.append({"instance": instance.name, "kind": rec.kind, "status": "fail", "detail": str(exc)[:200]})
            await step(instance=instance.name, kind=rec.kind, status="fail", detail=str(exc)[:200])
        finally:
            await provider.close()

    if all_ok:
        await session.delete(service)
    await session.commit()
    if all_ok:
        await emit(session, "unpublish", "ok",
                   f"**Unpublished** `{service.domain}` \u2014 proxy host and DNS records removed", detail_rows)
    else:
        await emit(session, "unpublish", "bad",
                   f"**Unpublish incomplete** for `{service.domain}` \u2014 some records failed to delete", detail_rows)
    return all_ok
