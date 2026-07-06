"""Discord webhook notify provider.

Config is just the webhook URL. test_connection GETs the webhook (Discord
returns its metadata without posting anything), so the wizard's test
button doesn't spam the channel. send() posts a color-coded embed.
"""

from __future__ import annotations

from typing import Any

import httpx

from . import register
from .base import ConfigField, HealthStatus, NotifyProvider, ProviderInfo, ProviderRole

_COLORS = {"ok": 0x34C98E, "warn": 0xE8B339, "bad": 0xF0645C}


class DiscordError(RuntimeError):
    pass


@register
class DiscordWebhookProvider(NotifyProvider):
    info = ProviderInfo(
        type_id="discord_webhook",
        display_name="Discord webhook",
        role=ProviderRole.NOTIFY,
        config_fields=[
            ConfigField(
                "webhook_url",
                "Webhook URL",
                kind="password",
                secret=True,
                placeholder="https://discord.com/api/webhooks/…",
            ),
            ConfigField("username", "Bot name shown in Discord", required=False, placeholder="Daleel"),
        ],
    )

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self._url: str = config["webhook_url"].strip()
        self._username: str = config.get("username") or "Daleel"
        self._client = httpx.AsyncClient(timeout=10)

    async def close(self) -> None:
        await self._client.aclose()

    async def test_connection(self) -> HealthStatus:
        try:
            resp = await self._client.get(self._url)
            if resp.status_code != 200:
                return HealthStatus(False, f"Discord answered HTTP {resp.status_code} — check the URL")
            data = resp.json()
            where = data.get("name") or "webhook"
            return HealthStatus(True, f"Webhook valid ({where})")
        except httpx.HTTPError as exc:
            return HealthStatus(False, str(exc))

    async def send(self, message: str, level: str = "ok") -> None:
        payload = {
            "username": self._username,
            "embeds": [{"description": message, "color": _COLORS.get(level, _COLORS["ok"])}],
        }
        resp = await self._client.post(self._url, json=payload)
        if resp.status_code not in (200, 204):
            raise DiscordError(f"Discord webhook returned {resp.status_code}: {resp.text[:200]}")
