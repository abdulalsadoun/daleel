"""Reconciliation: compare what exists remotely with what the ledger says.

scan() classifies the world into:
  - drifted:   ledger rows marked ACTIVE whose artifact is gone remotely
               (flagged FAILED so the existing retry flow can recreate them)
  - unmanaged: proxy hosts that exist in NPM but not in any Daleel service,
               with a note of which DNS instances already carry a matching
               record — these are candidates for adoption
  - dns_only:  CNAME records with no matching proxy host and no service

adopt() takes an unmanaged proxy host and brings it under management:
creates the Service plus ledger rows — ACTIVE where the artifact already
exists, FAILED("not present") where a DNS instance lacks the record so
the retry button can create it. Adoption never writes to remote systems.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Instance, Record, RecordStatus, Service, Target
from ..providers import build_provider
from ..providers.base import DnsProvider, ProxyProvider
from ..security import decrypt_config
from .events import emit


def _provider_for(instance: Instance):
    return build_provider(
        instance.provider_type, decrypt_config(settings.secret_key, dict(instance.config))
    )


async def _remote_state(instances: list[Instance]) -> tuple[dict, dict, dict]:
    """Return (hosts_by_instance, records_by_instance, errors)."""
    hosts: dict[int, dict[str, Any]] = {}
    records: dict[int, dict[str, Any]] = {}
    errors: dict[int, str] = {}
    for inst in instances:
        if not inst.enabled:
            continue
        provider = _provider_for(inst)
        try:
            if isinstance(provider, ProxyProvider):
                hosts[inst.id] = {h.domain.lower(): h for h in await provider.list_hosts()}
            elif isinstance(provider, DnsProvider):
                records[inst.id] = {r.name.lower(): r for r in await provider.list_records()}
        except Exception as exc:
            errors[inst.id] = str(exc)[:300]
        finally:
            await provider.close()
    return hosts, records, errors


async def scan(session: AsyncSession) -> dict:
    instances = (await session.scalars(select(Instance))).all()
    by_id = {i.id: i for i in instances}
    hosts, records, errors = await _remote_state(list(instances))

    services = (
        await session.scalars(
            select(Service).options(selectinload(Service.records).selectinload(Record.instance))
        )
    ).all()
    managed_domains = {s.domain.lower() for s in services}

    # -- drift: ledger says ACTIVE, remote says gone ----------------------
    drifted = []
    for svc in services:
        for rec in svc.records:
            if rec.status != RecordStatus.ACTIVE or rec.instance_id in errors:
                continue
            if rec.kind == "proxy_host" and rec.instance_id in hosts:
                present = svc.domain.lower() in hosts[rec.instance_id]
            elif rec.kind == "cname" and rec.instance_id in records:
                present = svc.domain.lower() in records[rec.instance_id]
            else:
                continue  # instance unreachable or wrong role; don't judge
            if not present:
                rec.status = RecordStatus.FAILED
                rec.detail = "Missing remotely (drift detected)"
                drifted.append(
                    {
                        "record_id": rec.id,
                        "domain": svc.domain,
                        "instance_name": rec.instance.name,
                        "kind": rec.kind,
                    }
                )
    await session.commit()
    if drifted:
        lines = ", ".join(f"`{d['domain']}` on {d['instance_name']}" for d in drifted[:8])
        await emit(session, "drift", "bad", f"**Drift detected** \u2014 missing remotely: {lines}",
                   [{"instance": d["instance_name"], "kind": d["kind"], "status": "fail", "detail": d["domain"]} for d in drifted])

    # -- unmanaged: remote artifacts with no service -----------------------
    unmanaged = []
    seen_unmanaged: set[str] = set()
    for inst_id, host_map in hosts.items():
        for domain, host in host_map.items():
            if domain in managed_domains or domain in seen_unmanaged:
                continue
            seen_unmanaged.add(domain)
            cname_on = [
                by_id[rid].name for rid, recmap in records.items() if domain in recmap
            ]
            unmanaged.append(
                {
                    "domain": domain,
                    "proxy_instance_id": inst_id,
                    "proxy_instance_name": by_id[inst_id].name,
                    "forward_host": host.forward_host,
                    "forward_port": host.forward_port,
                    "cname_on": sorted(cname_on),
                }
            )
    unmanaged.sort(key=lambda u: u["domain"])

    # -- dns_only: records with no host and no service ----------------------
    all_host_domains = {d for m in hosts.values() for d in m}
    dns_only = sorted(
        {
            name
            for recmap in records.values()
            for name in recmap
            if name not in managed_domains and name not in all_host_domains
        }
    )

    return {
        "drifted": drifted,
        "unmanaged": unmanaged,
        "dns_only": dns_only,
        "instance_errors": {by_id[k].name: v for k, v in errors.items()},
    }


class AdoptError(RuntimeError):
    pass


async def adopt(session: AsyncSession, *, domain: str, target_id: int) -> Service:
    domain = domain.strip().lower()
    target = await session.scalar(
        select(Target).options(selectinload(Target.dns_instances)).where(Target.id == target_id)
    )
    if target is None:
        raise AdoptError(f"Target {target_id} not found")
    if await session.scalar(select(Service).where(Service.domain == domain)):
        raise AdoptError(f"{domain} is already managed")

    proxy_instance = await session.get(Instance, target.proxy_instance_id)
    proxy = _provider_for(proxy_instance)
    if not isinstance(proxy, ProxyProvider):
        raise AdoptError("Target's proxy instance is not a proxy provider")
    try:
        host = next(
            (h for h in await proxy.list_hosts() if h.domain.lower() == domain), None
        )
    finally:
        await proxy.close()
    if host is None:
        raise AdoptError(f"No proxy host for {domain} on {proxy_instance.name}")

    scheme = (host.raw or {}).get("forward_scheme", "http")
    service = Service(
        name=domain.split(".")[0],
        domain=domain,
        forward_ip=host.forward_host,
        forward_port=host.forward_port,
        forward_scheme=scheme,
        target_id=target.id,
    )
    session.add(service)
    await session.flush()

    session.add(
        Record(
            service_id=service.id,
            instance_id=proxy_instance.id,
            kind="proxy_host",
            external_ref=host.external_id,
            status=RecordStatus.ACTIVE,
        )
    )

    for inst in target.dns_instances:
        rec = Record(service_id=service.id, instance_id=inst.id, kind="cname")
        session.add(rec)
        dns = _provider_for(inst)
        try:
            assert isinstance(dns, DnsProvider)
            existing = next(
                (r for r in await dns.list_records() if r.name.lower() == domain), None
            )
            if existing is not None:
                rec.external_ref = existing.external_id
                rec.status = RecordStatus.ACTIVE
            else:
                rec.status = RecordStatus.FAILED
                rec.detail = "Not present on this instance — retry to create it"
        except Exception as exc:
            rec.status = RecordStatus.FAILED
            rec.detail = str(exc)[:500]
        finally:
            await dns.close()

    await session.commit()
    gaps = [r.instance.name for r in (await session.scalar(
        select(Service).options(selectinload(Service.records).selectinload(Record.instance)).where(Service.id == service.id)
    )).records if r.status == RecordStatus.FAILED]
    if gaps:
        await emit(session, "adopt", "warn", f"**Adopted** `{domain}` \u2014 missing DNS on: {', '.join(gaps)}")
    else:
        await emit(session, "adopt", "ok", f"**Adopted** `{domain}` \u2014 now managed by Daleel")
    return service
