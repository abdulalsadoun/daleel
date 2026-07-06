"""Core tests: registry, security round-trips, and — most importantly —
orchestrator semantics (anchor failure aborts; DNS partial failure is a
visible ledger state; unpublish tears down via the ledger)."""

from __future__ import annotations

import os

os.environ["DALEEL_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import security
from app.models import Base, Instance, Record, RecordStatus, Service, Target
from app.providers import PROVIDERS, build_provider, register
from app.providers.base import (
    DnsProvider,
    HealthStatus,
    HostRef,
    ProviderInfo,
    ProviderRole,
    ProxyProvider,
    RecordRef,
    SslConfig,
)
from app.services import orchestrator

# --------------------------------------------------------------------------
# Fake providers
# --------------------------------------------------------------------------

CALLS: dict[str, list] = {"dns_created": [], "dns_deleted": [], "hosts_created": [], "hosts_deleted": []}


@register
class FakeDns(DnsProvider):
    info = ProviderInfo(type_id="fake_dns", display_name="Fake DNS", role=ProviderRole.DNS)

    async def test_connection(self) -> HealthStatus:
        return HealthStatus(True)

    async def create_record(self, name: str, target: str) -> RecordRef:
        if self.config.get("fail"):
            raise RuntimeError("simulated DNS outage")
        CALLS["dns_created"].append((self.config["label"], name, target))
        return RecordRef(name=name, target=target, external_id=f"{name},{target}")

    async def delete_record(self, ref: RecordRef) -> None:
        CALLS["dns_deleted"].append((self.config["label"], ref.external_id))

    async def list_records(self) -> list[RecordRef]:
        return []


@register
class FakeProxy(ProxyProvider):
    info = ProviderInfo(type_id="fake_proxy", display_name="Fake Proxy", role=ProviderRole.PROXY)

    async def test_connection(self) -> HealthStatus:
        return HealthStatus(True)

    async def create_host(self, domain, forward_ip, forward_port, ssl=None, forward_scheme="http") -> HostRef:
        if self.config.get("fail"):
            raise RuntimeError("simulated NPM outage")
        CALLS["hosts_created"].append((domain, forward_ip, forward_port))
        return HostRef(domain=domain, forward_host=forward_ip, forward_port=forward_port, external_id="42")

    async def delete_host(self, ref: HostRef) -> None:
        CALLS["hosts_deleted"].append(ref.external_id)

    async def list_hosts(self) -> list[HostRef]:
        return []


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

@pytest_asyncio.fixture
async def session():
    for v in CALLS.values():
        v.clear()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def seed(session, *, pihole2_fails: bool = False) -> Target:
    proxy = Instance(name="npm-main", provider_type="fake_proxy", role="proxy", config={})
    d1 = Instance(name="pihole-p920", provider_type="fake_dns", role="dns", config={"label": "p920"})
    d2 = Instance(
        name="pihole-nuc", provider_type="fake_dns", role="dns",
        config={"label": "nuc", "fail": pihole2_fails},
    )
    session.add_all([proxy, d1, d2])
    await session.flush()
    target = Target(
        name="homelab-default", proxy_instance_id=proxy.id,
        default_cname_target="npm.klawchi.com", dns_instances=[d1, d2],
    )
    session.add(target)
    await session.commit()
    return target


# --------------------------------------------------------------------------
# Registry & security
# --------------------------------------------------------------------------

def test_registry_contains_real_and_fake_providers():
    assert {"pihole_v6", "npm", "fake_dns", "fake_proxy"} <= set(PROVIDERS)


def test_build_provider_unknown_type():
    with pytest.raises(ValueError):
        build_provider("nope", {})


def test_secret_roundtrip():
    key = "test-key"
    enc = security.encrypt_value(key, "hunter2")
    assert enc != "hunter2" and enc.startswith("enc::")
    assert security.decrypt_value(key, enc) == "hunter2"
    with pytest.raises(ValueError):
        security.decrypt_value("wrong-key", enc)


def test_password_hash_and_verify():
    stored = security.hash_password("correct horse")
    assert security.verify_password("correct horse", stored)
    assert not security.verify_password("wrong", stored)


def test_encrypt_config_only_touches_secret_fields():
    cfg = security.encrypt_config("k", {"base_url": "http://x", "password": "pw"}, {"password"})
    assert cfg["base_url"] == "http://x"
    assert cfg["password"].startswith("enc::")
    back = security.decrypt_config("k", cfg)
    assert back["password"] == "pw"


# --------------------------------------------------------------------------
# Orchestrator semantics
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_publish_happy_path_fans_out(session):
    target = await seed(session)
    result = await orchestrator.publish_service(
        session, name="jellyfin", domain="jellyfin.klawchi.com",
        forward_ip="10.6.6.90", forward_port=8096, target_id=target.id,
    )
    assert result.fully_synced
    assert CALLS["hosts_created"] == [("jellyfin.klawchi.com", "10.6.6.90", 8096)]
    assert sorted(c[0] for c in CALLS["dns_created"]) == ["nuc", "p920"]
    records = (await session.scalars(select(Record))).all()
    assert len(records) == 3  # 1 proxy_host + 2 cname
    assert all(r.status == RecordStatus.ACTIVE for r in records)


@pytest.mark.asyncio
async def test_publish_partial_dns_failure_is_visible_state(session):
    target = await seed(session, pihole2_fails=True)
    result = await orchestrator.publish_service(
        session, name="ha", domain="ha.klawchi.com",
        forward_ip="10.6.6.104", forward_port=8123, target_id=target.id,
    )
    assert result.proxy_ok and not result.fully_synced
    assert result.dns_results == {"pihole-p920": True, "pihole-nuc": False}
    failed = (
        await session.scalars(select(Record).where(Record.status == RecordStatus.FAILED))
    ).all()
    assert len(failed) == 1
    assert "simulated DNS outage" in failed[0].detail


@pytest.mark.asyncio
async def test_publish_anchor_failure_leaves_nothing_behind(session):
    target = await seed(session)
    proxy = await session.get(Instance, target.proxy_instance_id)
    proxy.config = {"fail": True}
    await session.commit()
    with pytest.raises(orchestrator.OrchestratorError, match="Proxy host creation failed"):
        await orchestrator.publish_service(
            session, name="x", domain="x.klawchi.com",
            forward_ip="10.6.6.1", forward_port=80, target_id=target.id,
        )
    assert (await session.scalars(select(Service))).all() == []
    assert (await session.scalars(select(Record))).all() == []
    assert CALLS["dns_created"] == []


@pytest.mark.asyncio
async def test_duplicate_domain_rejected(session):
    target = await seed(session)
    kw = dict(name="a", domain="dup.klawchi.com", forward_ip="10.6.6.2", forward_port=80, target_id=target.id)
    await orchestrator.publish_service(session, **kw)
    with pytest.raises(orchestrator.OrchestratorError, match="already exists"):
        await orchestrator.publish_service(session, **kw)


@pytest.mark.asyncio
async def test_retry_failed_record(session):
    target = await seed(session, pihole2_fails=True)
    await orchestrator.publish_service(
        session, name="ha", domain="ha.klawchi.com",
        forward_ip="10.6.6.104", forward_port=8123, target_id=target.id,
    )
    failed = await session.scalar(select(Record).where(Record.status == RecordStatus.FAILED))
    nuc = await session.get(Instance, failed.instance_id)
    nuc.config = {"label": "nuc", "fail": False}  # outage over
    await session.commit()
    assert await orchestrator.retry_record(session, failed.id)
    await session.refresh(failed)
    assert failed.status == RecordStatus.ACTIVE and failed.detail == ""


@pytest.mark.asyncio
async def test_unpublish_tears_down_via_ledger(session):
    target = await seed(session)
    result = await orchestrator.publish_service(
        session, name="jf", domain="jf.klawchi.com",
        forward_ip="10.6.6.90", forward_port=8096, target_id=target.id,
    )
    ok = await orchestrator.unpublish_service(session, result.service.id)
    assert ok
    assert CALLS["hosts_deleted"] == ["42"]
    assert len(CALLS["dns_deleted"]) == 2
    assert (await session.scalars(select(Service))).all() == []
    assert (await session.scalars(select(Record))).all() == []
