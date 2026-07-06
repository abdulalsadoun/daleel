"""Nginx Proxy Manager proxy provider.

Auth model: NPM has no long-lived API keys. POST /api/tokens with the
admin email/password returns a short-lived JWT; we cache it and
re-authenticate transparently on 401.
"""

from __future__ import annotations

from typing import Any

import httpx

from . import register
from .base import (
    ConfigField,
    HealthStatus,
    HostRef,
    ProviderInfo,
    ProviderRole,
    ProxyProvider,
    SslConfig,
)


class NpmError(RuntimeError):
    pass


@register
class NpmProvider(ProxyProvider):
    info = ProviderInfo(
        type_id="npm",
        display_name="Nginx Proxy Manager",
        role=ProviderRole.PROXY,
        config_fields=[
            ConfigField("base_url", "NPM URL", kind="url", placeholder="http://10.6.6.40:81"),
            ConfigField("email", "Admin email"),
            ConfigField("password", "Admin password", kind="password", secret=True),
            ConfigField("verify_tls", "Verify TLS", kind="text", required=False),
        ],
    )

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self.base_url: str = config["base_url"].rstrip("/")
        self._email: str = config["email"]
        self._password: str = config["password"]
        verify = str(config.get("verify_tls", "true")).lower() != "false"
        self._client = httpx.AsyncClient(base_url=self.base_url, verify=verify, timeout=15)
        self._token: str | None = None

    async def close(self) -> None:
        await self._client.aclose()

    # -- auth -----------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    async def _login(self) -> None:
        resp = await self._client.post(
            "/api/tokens", json={"identity": self._email, "secret": self._password}
        )
        if resp.status_code != 200:
            raise NpmError(f"NPM auth failed ({resp.status_code}): {resp.text[:200]}")
        self._token = resp.json()["token"]

    async def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        if self._token is None:
            await self._login()
        resp = await self._client.request(method, path, headers=self._headers(), **kw)
        if resp.status_code == 401:  # JWT expired -> re-auth once
            self._token = None
            await self._login()
            resp = await self._client.request(method, path, headers=self._headers(), **kw)
        return resp

    # -- interface ------------------------------------------------------

    async def test_connection(self) -> HealthStatus:
        try:
            resp = await self._request("GET", "/api/nginx/proxy-hosts")
            if resp.status_code != 200:
                return HealthStatus(False, f"HTTP {resp.status_code} from /api/nginx/proxy-hosts")
            return HealthStatus(True, f"Connected ({len(resp.json())} proxy hosts)")
        except (httpx.HTTPError, NpmError) as exc:
            return HealthStatus(False, str(exc))

    async def list_hosts(self) -> list[HostRef]:
        resp = await self._request("GET", "/api/nginx/proxy-hosts")
        if resp.status_code != 200:
            raise NpmError(f"Failed to list proxy hosts ({resp.status_code})")
        out: list[HostRef] = []
        for h in resp.json():
            domains = h.get("domain_names") or [""]
            out.append(
                HostRef(
                    domain=domains[0],
                    forward_host=h.get("forward_host", ""),
                    forward_port=h.get("forward_port", 0),
                    external_id=str(h["id"]),
                    raw=h,
                )
            )
        return out

    async def create_host(
        self,
        domain: str,
        forward_ip: str,
        forward_port: int,
        ssl: SslConfig | None = None,
        forward_scheme: str = "http",
    ) -> HostRef:
        ssl = ssl or SslConfig()
        payload: dict[str, Any] = {
            "domain_names": [domain],
            "forward_scheme": forward_scheme,
            "forward_host": forward_ip,
            "forward_port": forward_port,
            "access_list_id": "0",
            "certificate_id": ssl.certificate_id or 0,
            "ssl_forced": bool(ssl.certificate_id) and ssl.force_ssl,
            "http2_support": bool(ssl.certificate_id) and ssl.http2,
            "hsts_enabled": ssl.hsts,
            "hsts_subdomains": False,
            "block_exploits": True,
            "caching_enabled": False,
            "allow_websocket_upgrade": True,
            "advanced_config": "",
            "meta": {"daleel": True},
            "locations": [],
        }
        resp = await self._request("POST", "/api/nginx/proxy-hosts", json=payload)
        if resp.status_code not in (200, 201):
            raise NpmError(f"Failed to create proxy host {domain} ({resp.status_code}): {resp.text[:300]}")
        h = resp.json()
        return HostRef(
            domain=domain,
            forward_host=forward_ip,
            forward_port=forward_port,
            external_id=str(h["id"]),
            raw=h,
        )

    async def delete_host(self, ref: HostRef) -> None:
        if not ref.external_id:
            raise NpmError("Cannot delete proxy host without external_id")
        resp = await self._request("DELETE", f"/api/nginx/proxy-hosts/{ref.external_id}")
        if resp.status_code not in (200, 204, 404):
            raise NpmError(f"Failed to delete proxy host {ref.external_id} ({resp.status_code})")
