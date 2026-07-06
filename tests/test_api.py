"""API-level tests: exercise the full HTTP surface with an in-memory DB
and the fake providers from test_core."""

from __future__ import annotations

import os

os.environ["DALEEL_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.db as db
from app.models import Base
from tests.test_core import FakeDns, FakeProxy  # noqa: F401  (registers fakes)


@pytest_asyncio.fixture
async def client(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "SessionMaker", async_sessionmaker(engine, expire_on_commit=False))

    from app.main import create_app

    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await engine.dispose()


async def do_setup(client: AsyncClient) -> None:
    r = await client.post("/api/setup/init", json={"admin_password": "hunter2hunter2"})
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_setup_flow_and_auth_gate(client: AsyncClient):
    r = await client.get("/api/setup/status")
    assert r.json() == {"needs_setup": True}

    # Everything is gated before setup
    r = await client.get("/api/instances")
    assert r.status_code == 409

    await do_setup(client)
    assert (await client.get("/api/setup/status")).json() == {"needs_setup": False}

    # Second setup attempt rejected
    r = await client.post("/api/setup/init", json={"admin_password": "another-password"})
    assert r.status_code == 403

    # Setup logged us in via cookie
    assert (await client.get("/api/instances")).status_code == 200

    # A fresh client (no cookie) must log in
    r = await client.post("/api/auth/login", json={"password": "wrong"})
    assert r.status_code == 401
    r = await client.post("/api/auth/login", json={"password": "hunter2hunter2"})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_providers_listed_without_fakes(client: AsyncClient):
    await do_setup(client)
    r = await client.get("/api/providers")
    type_ids = {p["type_id"] for p in r.json()}
    assert {"pihole_v6", "npm"} <= type_ids
    assert not any(t.startswith("fake_") for t in type_ids)


@pytest.mark.asyncio
async def test_instance_secrets_masked_and_preserved(client: AsyncClient):
    await do_setup(client)
    r = await client.post(
        "/api/instances",
        json={
            "name": "npm-main",
            "provider_type": "npm",
            "config": {"base_url": "http://10.6.6.40:81", "email": "a@b.c", "password": "s3cret"},
        },
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["config"]["password"] == "••••••••"
    assert out["config"]["base_url"] == "http://10.6.6.40:81"

    # PATCH with the mask keeps the stored secret; changing email works
    r = await client.patch(
        f"/api/instances/{out['id']}",
        json={"config": {"email": "new@b.c", "password": "••••••••"}},
    )
    assert r.json()["config"]["email"] == "new@b.c"

    # Stored value is encrypted, and still decrypts to the original
    from sqlalchemy import select
    from app import security
    from app.config import settings
    from app.models import Instance

    async with db.SessionMaker() as s:
        inst = await s.scalar(select(Instance))
        assert inst.config["password"].startswith("enc::")
        assert security.decrypt_config(settings.secret_key, dict(inst.config))["password"] == "s3cret"


@pytest.mark.asyncio
async def test_full_publish_flow_over_http(client: AsyncClient):
    await do_setup(client)
    # fakes registered via import; create instances of them
    proxy = (await client.post("/api/instances", json={
        "name": "npm-main", "provider_type": "fake_proxy", "config": {}})).json()
    d1 = (await client.post("/api/instances", json={
        "name": "pihole-p920", "provider_type": "fake_dns", "config": {"label": "p920"}})).json()
    d2 = (await client.post("/api/instances", json={
        "name": "pihole-nuc", "provider_type": "fake_dns", "config": {"label": "nuc", "fail": True}})).json()

    r = await client.post("/api/targets", json={
        "name": "homelab-default",
        "proxy_instance_id": proxy["id"],
        "dns_instance_ids": [d1["id"], d2["id"]],
        "default_cname_target": "npm.klawchi.com",
    })
    assert r.status_code == 201, r.text
    target = r.json()

    r = await client.post("/api/services", json={
        "name": "jellyfin", "domain": "Jellyfin.klawchi.com",
        "forward_ip": "10.6.6.90", "forward_port": 8096, "target_id": target["id"],
    })
    assert r.status_code == 201, r.text
    pub = r.json()
    assert pub["fully_synced"] is False  # nuc is failing
    assert pub["dns_results"] == {"pihole-p920": True, "pihole-nuc": False}
    svc = pub["service"]
    assert svc["domain"] == "jellyfin.klawchi.com"  # normalized lowercase
    assert svc["sync_status"] == "degraded"

    # drift: find the failed record, fix the instance, retry
    failed = [rec for rec in svc["records"] if rec["status"] == "failed"][0]
    await client.patch(f"/api/instances/{d2['id']}", json={"config": {"label": "nuc", "fail": False}})
    r = await client.post(f"/api/records/{failed['id']}/retry")
    assert r.json() == {"ok": True}
    svc2 = (await client.get("/api/services")).json()[0]
    assert svc2["sync_status"] == "synced"

    # duplicate domain rejected cleanly over HTTP
    r = await client.post("/api/services", json={
        "name": "dup", "domain": "jellyfin.klawchi.com",
        "forward_ip": "10.6.6.1", "forward_port": 80, "target_id": target["id"],
    })
    assert r.status_code == 422

    # instance referenced by target can't be deleted
    assert (await client.delete(f"/api/instances/{d1['id']}")).status_code == 409

    # unpublish tears everything down
    r = await client.delete(f"/api/services/{svc['id']}")
    assert r.json()["ok"] is True
    assert (await client.get("/api/services")).json() == []

    # now the target, then the instance, can go
    assert (await client.delete(f"/api/targets/{target['id']}")).status_code == 204
    assert (await client.delete(f"/api/instances/{d1['id']}")).status_code == 204


@pytest.mark.asyncio
async def test_ui_served_at_root(client: AsyncClient):
    r = await client.get("/")
    assert r.status_code == 200
    assert "Daleel" in r.text and 'id="app"' in r.text
    r = await client.get("/static/app.js")
    assert r.status_code == 200 and "renderWizard" in r.text
    r = await client.get("/static/style.css")
    assert r.status_code == 200 and 'data-theme="terminal"' in r.text
