"""API request/response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

MASK = "••••••••"


# -- setup / auth ------------------------------------------------------------

class SetupInit(BaseModel):
    admin_password: str = Field(min_length=8)


class LoginRequest(BaseModel):
    password: str


# -- providers / instances ---------------------------------------------------

class ConfigFieldOut(BaseModel):
    key: str
    label: str
    kind: str
    required: bool
    secret: bool
    placeholder: str


class ProviderOut(BaseModel):
    type_id: str
    display_name: str
    role: str
    config_fields: list[ConfigFieldOut]


class InstanceIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    provider_type: str
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        return v.strip()


class InstanceUpdate(BaseModel):
    name: str | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None


class InstanceOut(BaseModel):
    id: int
    name: str
    provider_type: str
    role: str
    config: dict[str, Any]  # secret fields masked
    enabled: bool
    created_at: datetime


class TestConnectionIn(BaseModel):
    provider_type: str
    config: dict[str, Any]


class HealthOut(BaseModel):
    ok: bool
    detail: str = ""
    version: str | None = None


# -- targets -------------------------------------------------------------

class TargetIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    proxy_instance_id: int
    dns_instance_ids: list[int] = Field(default_factory=list)
    default_cname_target: str
    default_certificate_id: int | None = None


class TargetOut(BaseModel):
    id: int
    name: str
    proxy_instance_id: int
    dns_instance_ids: list[int]
    default_cname_target: str
    default_certificate_id: int | None


# -- services / records ----------------------------------------------------

class ServiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    domain: str = Field(min_length=3, max_length=255)
    forward_ip: str
    forward_port: int = Field(ge=1, le=65535)
    forward_scheme: str = "http"
    target_id: int

    @field_validator("domain", "forward_ip")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip().lower()


class RecordOut(BaseModel):
    id: int
    instance_id: int
    instance_name: str
    kind: str
    status: str
    detail: str
    external_ref: str | None
    updated_at: datetime


class ServiceOut(BaseModel):
    id: int
    name: str
    domain: str
    forward_ip: str
    forward_port: int
    forward_scheme: str
    target_id: int
    created_at: datetime
    records: list[RecordOut]
    sync_status: str  # "synced" | "degraded" | "failed"


class PublishOut(BaseModel):
    service: ServiceOut
    fully_synced: bool
    dns_results: dict[str, bool]
