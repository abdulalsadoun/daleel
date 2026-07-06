"""Provider registry.

Adding a new backend later (AdGuard, Traefik, ...) is: write a class
implementing DnsProvider or ProxyProvider, decorate it with @register.
The settings UI, instance table, and orchestrator pick it up with no
further changes.
"""

from __future__ import annotations

from typing import Any, Type

from .base import BaseProvider, DnsProvider, NotifyProvider, ProviderRole, ProxyProvider  # noqa: F401

PROVIDERS: dict[str, Type[BaseProvider]] = {}


def register(cls: Type[BaseProvider]) -> Type[BaseProvider]:
    type_id = cls.info.type_id
    if type_id in PROVIDERS:
        raise RuntimeError(f"Duplicate provider type_id: {type_id}")
    PROVIDERS[type_id] = cls
    return cls


def build_provider(type_id: str, config: dict[str, Any]) -> BaseProvider:
    try:
        cls = PROVIDERS[type_id]
    except KeyError:
        raise ValueError(f"Unknown provider type: {type_id!r}") from None
    return cls(config)


def providers_for_role(role: ProviderRole) -> list[Type[BaseProvider]]:
    return [c for c in PROVIDERS.values() if c.info.role == role]


# Import concrete providers so they self-register on package import.
from . import discord  # noqa: E402,F401
from . import npm  # noqa: E402,F401
from . import pihole_v6  # noqa: E402,F401
