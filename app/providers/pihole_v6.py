"""Pi-hole v6 DNS provider.

Auth model: POST /api/auth with the app password returns a session SID
with a TTL. The SID is sent on subsequent requests via the X-FTL-SID
header. On 401 we re-authenticate once and retry.

CNAME records live at /api/config/dns/cnameRecords. Pi-hole represents
them as "name,target" strings; create/delete address a specific record
by appending the encoded value to the path.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from . import register
from .base import (
    ConfigField,
    DnsProvider,
    HealthStatus,
    ProviderInfo,
    ProviderRole,
    RecordRef,
)


class PiholeError(RuntimeError):
    pass


@register
class PiholeV6Provider(DnsProvider):
    info = ProviderInfo(
        type_id="pihole_v6",
        display_name="Pi-hole v6",
        role=ProviderRole.DNS,
        config_fields=[
            ConfigField("base_url", "Pi-hole URL", kind="url", placeholder="http://10.6.6.10"),
            ConfigField("app_password", "App password", kind="password", secret=True),
            ConfigField("verify_tls", "Verify TLS", kind="text", required=False),
        ],
    )

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.base_url: str = config["base_url"].rstrip("/")
        self._password: str = config["app_password"]
        verify = str(config.get("verify_tls", "true")).lower() != "false"
        self._client = httpx.AsyncClient(base_url=self.base_url, verify=verify, timeout=10)
        self._sid: str | None = None

    async def close(self) -> None:
        if self._sid:
            try:
                await self._client.delete("/api/auth", headers=self._headers())
            except httpx.HTTPError:
                pass
        await self._client.aclose()

    # -- auth -----------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {"X-FTL-SID": self._sid} if self._sid else {}

    async def _login(self) -> None:
        resp = await self._client.post("/api/auth", json={"password": self._password})
        if resp.status_code != 200:
            raise PiholeError(f"Pi-hole auth failed ({resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        session = data.get("session") or {}
        if not session.get("valid"):
            raise PiholeError("Pi-hole rejected the app password")
        self._sid = session["sid"]

    async def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        if self._sid is None:
            await self._login()
        resp = await self._client.request(method, path, headers=self._headers(), **kw)
        if resp.status_code == 401:  # session expired -> re-auth once
            self._sid = None
            await self._login()
            resp = await self._client.request(method, path, headers=self._headers(), **kw)
        return resp

    # -- interface ------------------------------------------------------

    async def test_connection(self) -> HealthStatus:
        try:
            resp = await self._request("GET", "/api/info/version")
            if resp.status_code != 200:
                return HealthStatus(False, f"HTTP {resp.status_code} from /api/info/version")
            core = (resp.json().get("version") or {}).get("core", {})
            ver = (core.get("local") or {}).get("version")
            return HealthStatus(True, "Connected", version=ver)
        except (httpx.HTTPError, PiholeError) as exc:
            return HealthStatus(False, str(exc))

    async def list_records(self) -> list[RecordRef]:
        resp = await self._request("GET", "/api/config/dns/cnameRecords")
        if resp.status_code != 200:
            raise PiholeError(f"Failed to list CNAMEs ({resp.status_code})")
        raw = resp.json().get("config", {}).get("dns", {}).get("cnameRecords", []) or []
        out: list[RecordRef] = []
        for entry in raw:
            parts = entry.split(",")
            if len(parts) >= 2:
                out.append(RecordRef(name=parts[0], target=parts[1], external_id=entry))
        return out

    async def create_record(self, name: str, target: str) -> RecordRef:
        value = f"{name},{target}"
        resp = await self._request(
            "PUT", f"/api/config/dns/cnameRecords/{quote(value, safe='')}"
        )
        if resp.status_code not in (200, 201):
            raise PiholeError(f"Failed to create CNAME {value} ({resp.status_code}): {resp.text[:200]}")
        return RecordRef(name=name, target=target, external_id=value)

    async def delete_record(self, ref: RecordRef) -> None:
        value = ref.external_id or f"{ref.name},{ref.target}"
        resp = await self._request(
            "DELETE", f"/api/config/dns/cnameRecords/{quote(value, safe='')}"
        )
        if resp.status_code not in (200, 204, 404):  # 404 = already gone, fine
            raise PiholeError(f"Failed to delete CNAME {value} ({resp.status_code})")
