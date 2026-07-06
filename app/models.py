"""Daleel data model.

instances  — a configured backend (one Pi-hole, one NPM, ...)
targets    — a publish destination: one proxy instance + N dns instances
services   — the things you've published (jellyfin -> 10.6.6.90:8096)
records    — the ledger: what Daleel actually created, where, with what
             remote id and in what state. Delete, rollback, and drift
             detection all read from here.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Table,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class RecordStatus(str, enum.Enum):
    PENDING = "pending"
    ACTIVE = "active"
    FAILED = "failed"
    DELETING = "deleting"
    ORPHANED = "orphaned"  # exists remotely but its service is gone


target_dns_links = Table(
    "target_dns_links",
    Base.metadata,
    Column("target_id", ForeignKey("targets.id", ondelete="CASCADE"), primary_key=True),
    Column("instance_id", ForeignKey("instances.id", ondelete="CASCADE"), primary_key=True),
)


class Instance(Base):
    __tablename__ = "instances"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)  # "pihole-p920"
    provider_type: Mapped[str] = mapped_column(String(32))  # "pihole_v6" | "npm"
    role: Mapped[str] = mapped_column(String(8))  # "dns" | "proxy"
    # Provider config as JSON; fields marked secret=True are Fernet-encrypted
    # (see security.py) before storage and decrypted on load.
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    records: Mapped[list["Record"]] = relationship(back_populates="instance")


class Target(Base):
    __tablename__ = "targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)  # "homelab-default"
    proxy_instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id"))
    default_cname_target: Mapped[str] = mapped_column(String(255))  # e.g. npm.klawchi.com
    default_certificate_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    proxy_instance: Mapped[Instance] = relationship(foreign_keys=[proxy_instance_id])
    dns_instances: Mapped[list[Instance]] = relationship(secondary=target_dns_links)
    services: Mapped[list["Service"]] = relationship(back_populates="target")


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (UniqueConstraint("domain", name="uq_service_domain"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64))  # "jellyfin"
    domain: Mapped[str] = mapped_column(String(255))  # "jellyfin.klawchi.com"
    forward_ip: Mapped[str] = mapped_column(String(64))
    forward_port: Mapped[int] = mapped_column(Integer)
    forward_scheme: Mapped[str] = mapped_column(String(8), default="http")
    target_id: Mapped[int] = mapped_column(ForeignKey("targets.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    target: Mapped[Target] = relationship(back_populates="services")
    records: Mapped[list["Record"]] = relationship(
        back_populates="service", cascade="all, delete-orphan"
    )


class Record(Base):
    """Ledger row: one artifact Daleel created (or tried to) on one instance."""

    __tablename__ = "records"

    id: Mapped[int] = mapped_column(primary_key=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="CASCADE"))
    instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id"))
    kind: Mapped[str] = mapped_column(String(16))  # "proxy_host" | "cname"
    external_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[RecordStatus] = mapped_column(
        Enum(RecordStatus, values_callable=lambda e: [m.value for m in e]),
        default=RecordStatus.PENDING,
    )
    detail: Mapped[str] = mapped_column(String(500), default="")  # last error, etc.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    service: Mapped[Service] = relationship(back_populates="records")
    instance: Mapped[Instance] = relationship(back_populates="records")


class AppSetting(Base):
    """Key-value store for UI-entered settings (theme, admin password hash, ...).

    Precedence rule lives in config.py: an env var with the same key wins
    and the settings UI shows the field as locked.
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(2000))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class Event(Base):
    """Activity log entry. `details` holds per-instance step results:
    [{"instance": "...", "kind": "proxy_host|cname|notify", "status": "ok|fail", "detail": "..."}]
    """

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))  # publish|unpublish|adopt|repair|drift
    level: Mapped[str] = mapped_column(String(8), default="ok")  # ok|warn|bad|info
    message: Mapped[str] = mapped_column(String(500))
    details: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthSession(Base):
    """Server-side session: logout actually revokes, tokens are hashed at
    rest (a DB leak doesn't yield usable cookies)."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(160), default="")
