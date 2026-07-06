"""Fan events out to every enabled notify-role instance.

Deliberately best-effort and silent on failure: a dead webhook must never
break a publish. Failures are logged, nothing more.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Instance
from ..providers import build_provider
from ..providers.base import NotifyProvider
from ..security import decrypt_config

log = logging.getLogger("daleel.notify")


async def notify_all(session: AsyncSession, message: str, level: str = "ok") -> None:
    instances = (
        await session.scalars(
            select(Instance).where(Instance.role == "notify", Instance.enabled == True)  # noqa: E712
        )
    ).all()
    for inst in instances:
        provider = build_provider(
            inst.provider_type, decrypt_config(settings.secret_key, dict(inst.config))
        )
        if not isinstance(provider, NotifyProvider):
            continue
        try:
            await provider.send(message, level)
        except Exception as exc:
            log.warning("Notify via %s failed: %s", inst.name, exc)
        finally:
            await provider.close()
