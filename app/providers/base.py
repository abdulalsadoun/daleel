"""Provider abstractions.

Daleel's core never talks to Pi-hole or NPM directly. It talks to roles:
a DnsProvider creates name records, a ProxyProvider creates proxy hosts.
Concrete providers register themselves in the registry (see __init__.py)
and declare their own config schema so the settings UI can render forms
dynamically.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ProviderRole(str, Enum):
    DNS = "dns"
    PROXY = "proxy"
    NOTIFY = "notify"


@dataclass
class ConfigField:
    """One field in a provider's config form."""

    key: str
    label: str
    kind: str = "text"  # text | url | password | number
    required: bool = True
    secret: bool = False  # encrypted at rest, masked in UI
    placeholder: str = ""


@dataclass
class ProviderInfo:
    """Static metadata a provider class exposes to the registry/UI."""

    type_id: str  # e.g. "pihole_v6"
    display_name: str  # e.g. "Pi-hole v6"
    role: ProviderRole
    config_fields: list[ConfigField] = field(default_factory=list)


@dataclass
class HealthStatus:
    ok: bool
    detail: str = ""
    version: str | None = None


@dataclass
class RecordRef:
    """A DNS record as known by the remote system."""

    name: str  # e.g. jellyfin.klawchi.com
    target: str  # e.g. npm.klawchi.com (CNAME target)
    external_id: str | None = None  # remote identifier, if the API has one
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class SslConfig:
    certificate_id: int | None = None
    force_ssl: bool = True
    http2: bool = True
    hsts: bool = False


@dataclass
class HostRef:
    """A proxy host as known by the remote system."""

    domain: str
    forward_host: str
    forward_port: int
    external_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class BaseProvider(ABC):
    """Common surface for all providers."""

    info: ProviderInfo  # set by subclasses as a class attribute

    def __init__(self, config: dict[str, Any]):
        self.config = config

    @abstractmethod
    async def test_connection(self) -> HealthStatus: ...

    async def close(self) -> None:  # optional cleanup
        return None


class DnsProvider(BaseProvider):
    @abstractmethod
    async def create_record(self, name: str, target: str) -> RecordRef: ...

    @abstractmethod
    async def delete_record(self, ref: RecordRef) -> None: ...

    @abstractmethod
    async def list_records(self) -> list[RecordRef]: ...


class ProxyProvider(BaseProvider):
    @abstractmethod
    async def create_host(
        self,
        domain: str,
        forward_ip: str,
        forward_port: int,
        ssl: SslConfig | None = None,
        forward_scheme: str = "http",
    ) -> HostRef: ...

    @abstractmethod
    async def delete_host(self, ref: HostRef) -> None: ...

    @abstractmethod
    async def list_hosts(self) -> list[HostRef]: ...


class NotifyProvider(BaseProvider):
    """Receives events (publish/unpublish/drift) as human-readable messages.

    level is "ok" | "warn" | "bad" so implementations can color-code.
    Notification failures must never break the operation that fired them.
    """

    @abstractmethod
    async def send(self, message: str, level: str = "ok") -> None: ...
