"""Reconciliation tests with stateful fakes that simulate real remote state."""

from __future__ import annotations

import os

os.environ["DALEEL_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

import pytest
from httpx import AsyncClient

from app.providers import register
from app.providers.base import (
    DnsProvider,
    NotifyProvider,
    HealthStatus,
    HostRef,
    ProviderInfo,
    ProviderRole,
    ProxyProvider,
    RecordRef,
    SslConfig,
)
from tests.test_api import client, do_setup  # noqa: F401  (fixture reuse)

# In-memory "remote systems", keyed by a store name in the instance config.
REMOTE_HOSTS: dict[str, dict[str, HostRef]] = {}
REMOTE_RECORDS: dict[str, dict[str, RecordRef]] = {}


@register
class StatefulProxy(ProxyProvider):
    info = ProviderInfo(type_id="sfake_proxy", display_name="Stateful Proxy", role=ProviderRole.PROXY)

    def _store(self):
        return REMOTE_HOSTS.setdefault(self.config["store"], {})

    async def test_connection(self):
        return HealthStatus(True)

    async def create_host(self, domain, forward_ip, forward_port, ssl=None, forward_scheme="http"):
        ref = HostRef(domain=domain, forward_host=forward_ip, forward_port=forward_port,
                      external_id=str(len(self._store()) + 1), raw={"forward_scheme": forward_scheme})
        self._store()[domain] = ref
        return ref

    async def delete_host(self, ref):
        self._store().pop(ref.domain, None)

    async def list_hosts(self):
        return list(self._store().values())


@register
class StatefulDns(DnsProvider):
    info = ProviderInfo(type_id="sfake_dns", display_name="Stateful DNS", role=ProviderRole.DNS)

    def _store(self):
        return REMOTE_RECORDS.setdefault(self.config["store"], {})

    async def test_connection(self):
        return HealthStatus(True)

    async def create_record(self, name, target):
        ref = RecordRef(name=name, target=target, external_id=f"{name},{target}")
        self._store()[name] = ref
        return ref

    async def delete_record(self, ref):
        self._store().pop(ref.name, None)

    async def list_records(self):
        return list(self._store().values())


async def seed_env(client: AsyncClient):
    """Setup + instances + target; returns (proxy, d1, d2, target) dicts."""
    REMOTE_HOSTS.clear()
    REMOTE_RECORDS.clear()
    await do_setup(client)
    proxy = (await client.post("/api/instances", json={
        "name": "npm-main", "provider_type": "sfake_proxy", "config": {"store": "npm1"}})).json()
    d1 = (await client.post("/api/instances", json={
        "name": "pihole-p920", "provider_type": "sfake_dns", "config": {"store": "ph1"}})).json()
    d2 = (await client.post("/api/instances", json={
        "name": "pihole-nuc", "provider_type": "sfake_dns", "config": {"store": "ph2"}})).json()
    target = (await client.post("/api/targets", json={
        "name": "default", "proxy_instance_id": proxy["id"],
        "dns_instance_ids": [d1["id"], d2["id"]],
        "default_cname_target": "npm.klawchi.com"})).json()
    return proxy, d1, d2, target


@pytest.mark.asyncio
async def test_scan_finds_unmanaged_and_dns_only(client: AsyncClient):
    await seed_env(client)
    # Pre-existing, hand-made state: a host with a CNAME on one pihole only,
    # and one orphaned CNAME with no host at all.
    REMOTE_HOSTS.setdefault("npm1", {})["jellyfin.klawchi.com"] = HostRef(
        domain="jellyfin.klawchi.com", forward_host="10.6.6.90", forward_port=8096, external_id="7",
        raw={"forward_scheme": "http"})
    REMOTE_RECORDS.setdefault("ph1", {})["jellyfin.klawchi.com"] = RecordRef(
        name="jellyfin.klawchi.com", target="npm.klawchi.com", external_id="x")
    REMOTE_RECORDS.setdefault("ph1", {})["ghost.klawchi.com"] = RecordRef(
        name="ghost.klawchi.com", target="npm.klawchi.com", external_id="y")

    scan = (await client.get("/api/drift")).json()
    assert scan["drifted"] == []
    assert len(scan["unmanaged"]) == 1
    u = scan["unmanaged"][0]
    assert u["domain"] == "jellyfin.klawchi.com"
    assert u["forward_host"] == "10.6.6.90" and u["forward_port"] == 8096
    assert u["cname_on"] == ["pihole-p920"]
    assert scan["dns_only"] == ["ghost.klawchi.com"]


@pytest.mark.asyncio
async def test_adopt_creates_service_with_gap_marked_for_retry(client: AsyncClient):
    _, _, _, target = await seed_env(client)
    REMOTE_HOSTS.setdefault("npm1", {})["jellyfin.klawchi.com"] = HostRef(
        domain="jellyfin.klawchi.com", forward_host="10.6.6.90", forward_port=8096, external_id="7",
        raw={"forward_scheme": "http"})
    REMOTE_RECORDS.setdefault("ph1", {})["jellyfin.klawchi.com"] = RecordRef(
        name="jellyfin.klawchi.com", target="npm.klawchi.com", external_id="x")

    r = await client.post("/api/services/adopt",
                          json={"domain": "jellyfin.klawchi.com", "target_id": target["id"]})
    assert r.status_code == 201, r.text

    svc = (await client.get("/api/services")).json()[0]
    assert svc["domain"] == "jellyfin.klawchi.com"
    assert svc["forward_ip"] == "10.6.6.90" and svc["forward_port"] == 8096
    assert svc["sync_status"] == "degraded"  # nuc lacks the CNAME
    by_name = {rec["instance_name"]: rec for rec in svc["records"]}
    assert by_name["npm-main"]["status"] == "active"
    assert by_name["pihole-p920"]["status"] == "active"
    assert by_name["pihole-nuc"]["status"] == "failed"

    # Retry creates the missing CNAME on nuc -> fully synced
    r = await client.post(f"/api/records/{by_name['pihole-nuc']['id']}/retry")
    assert r.json()["ok"] is True
    assert "jellyfin.klawchi.com" in REMOTE_RECORDS["ph2"]
    assert (await client.get("/api/services")).json()[0]["sync_status"] == "synced"

    # Re-adopting is rejected; scan no longer lists it as unmanaged
    r = await client.post("/api/services/adopt",
                          json={"domain": "jellyfin.klawchi.com", "target_id": target["id"]})
    assert r.status_code == 422
    assert (await client.get("/api/drift")).json()["unmanaged"] == []


@pytest.mark.asyncio
async def test_scan_flags_drift_when_remote_artifact_vanishes(client: AsyncClient):
    _, _, _, target = await seed_env(client)
    r = await client.post("/api/services", json={
        "name": "ha", "domain": "ha.klawchi.com",
        "forward_ip": "10.6.6.104", "forward_port": 8123, "target_id": target["id"]})
    assert r.status_code == 201 and r.json()["fully_synced"]

    # Someone deletes the CNAME by hand in the Pi-hole UI
    del REMOTE_RECORDS["ph2"]["ha.klawchi.com"]

    scan = (await client.get("/api/drift")).json()
    assert len(scan["drifted"]) == 1
    d = scan["drifted"][0]
    assert d["domain"] == "ha.klawchi.com" and d["instance_name"] == "pihole-nuc" and d["kind"] == "cname"

    # The flagged record is now FAILED and retry-able through the normal flow
    r = await client.post(f"/api/records/{d['record_id']}/retry")
    assert r.json()["ok"] is True
    assert (await client.get("/api/drift")).json()["drifted"] == []


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------

SENT: list[tuple[str, str]] = []


@register
class FakeNotify(NotifyProvider):
    info = ProviderInfo(type_id="fake_notify", display_name="Fake Notify", role=ProviderRole.NOTIFY)

    async def test_connection(self):
        return HealthStatus(True)

    async def send(self, message: str, level: str = "ok") -> None:
        if self.config.get("fail"):
            raise RuntimeError("webhook down")
        SENT.append((level, message))


@pytest.mark.asyncio
async def test_notifications_fire_and_never_break_operations(client: AsyncClient):
    _, _, _, target = await seed_env(client)
    SENT.clear()
    # One working notifier, one broken one — the broken one must be harmless.
    await client.post("/api/instances", json={
        "name": "discord-lab", "provider_type": "fake_notify", "config": {}})
    await client.post("/api/instances", json={
        "name": "discord-dead", "provider_type": "fake_notify", "config": {"fail": True}})

    r = await client.post("/api/services", json={
        "name": "jf", "domain": "jf.klawchi.com",
        "forward_ip": "10.6.6.90", "forward_port": 8096, "target_id": target["id"]})
    assert r.status_code == 201 and r.json()["fully_synced"]
    assert len(SENT) == 1
    level, msg = SENT[0]
    assert level == "ok" and "Published" in msg and "jf.klawchi.com" in msg

    svc_id = r.json()["service"]["id"]
    r = await client.delete(f"/api/services/{svc_id}")
    assert r.json()["ok"] is True
    assert len(SENT) == 2 and "Unpublished" in SENT[1][1]


@pytest.mark.asyncio
async def test_drift_scan_notifies(client: AsyncClient):
    _, _, _, target = await seed_env(client)
    await client.post("/api/instances", json={
        "name": "discord-lab", "provider_type": "fake_notify", "config": {}})
    await client.post("/api/services", json={
        "name": "ha", "domain": "ha.klawchi.com",
        "forward_ip": "10.6.6.104", "forward_port": 8123, "target_id": target["id"]})
    SENT.clear()
    del REMOTE_RECORDS["ph2"]["ha.klawchi.com"]
    scan = (await client.get("/api/drift")).json()
    assert len(scan["drifted"]) == 1
    assert len(SENT) == 1
    assert SENT[0][0] == "bad" and "Drift detected" in SENT[0][1] and "ha.klawchi.com" in SENT[0][1]


# --------------------------------------------------------------------------
# Streaming + events log
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_publish_stream_emits_steps_and_done(client: AsyncClient):
    _, _, _, target = await seed_env(client)
    lines = []
    async with client.stream("POST", "/api/services/stream", json={
        "name": "jf", "domain": "jf.klawchi.com",
        "forward_ip": "10.6.6.90", "forward_port": 8096, "target_id": target["id"]}) as resp:
        assert resp.status_code == 200
        async for line in resp.aiter_lines():
            if line.strip():
                lines.append(__import__("json").loads(line))
    steps = [l for l in lines if l["type"] == "step"]
    assert {"proxy_host", "cname"} == {s["kind"] for s in steps}
    assert steps[0]["status"] == "running"
    assert [l for l in lines if l["type"] == "done"][0]["fully_synced"] is True

    # unpublish stream too
    svc = (await client.get("/api/services")).json()[0]
    lines = []
    async with client.stream("POST", f"/api/services/{svc['id']}/unpublish-stream") as resp:
        async for line in resp.aiter_lines():
            if line.strip():
                lines.append(__import__("json").loads(line))
    assert [l for l in lines if l["type"] == "done"][0]["ok"] is True
    assert (await client.get("/api/services")).json() == []


@pytest.mark.asyncio
async def test_events_log_records_operations(client: AsyncClient):
    _, _, _, target = await seed_env(client)
    await client.post("/api/services", json={
        "name": "jf", "domain": "jf.klawchi.com",
        "forward_ip": "10.6.6.90", "forward_port": 8096, "target_id": target["id"]})
    svc = (await client.get("/api/services")).json()[0]
    await client.delete(f"/api/services/{svc['id']}")

    events = (await client.get("/api/events")).json()
    kinds = [e["kind"] for e in events]
    assert kinds[:2] == ["unpublish", "publish"]  # newest first
    pub = events[1]
    assert pub["level"] == "ok" and "jf.klawchi.com" in pub["message"]
    assert {d["instance"] for d in pub["details"]} == {"npm-main", "pihole-p920", "pihole-nuc"}
    assert all(d["status"] == "ok" for d in pub["details"])
