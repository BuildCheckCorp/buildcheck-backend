from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.catalog import StoreCode

RunStatus = Literal["queued", "running", "success", "partial", "failed"]


class ParserErrorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    message: str
    url: str | None
    created_at: datetime


class ParserRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    store: StoreCode
    trigger: Literal["schedule", "manual", "import", "catalog"]
    status: RunStatus
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    items_processed: int
    errors_count: int


class ParserRunDetail(ParserRunOut):
    errors: list[ParserErrorOut]


class ParserRunPage(BaseModel):
    items: list[ParserRunOut]
    total: int
    page: int
    page_size: int


class RunRequestIn(BaseModel):
    store: StoreCode | None = Field(None, description="One store, or null for all stores")


class StoreStatus(BaseModel):
    store: StoreCode
    offers_count: int
    demo_offers_count: int
    last_price_update: datetime | None
    last_run: ParserRunOut | None
    active_run: ParserRunOut | None = Field(description="Queued or running update, if any")


class RuleOut(BaseModel):
    code: str
    description: str
    severity: Literal["error", "warning"]
    default_severity: Literal["error", "warning"]
    enabled: bool
    params: dict[str, Any]
    default_params: dict[str, Any]


class RuleUpdateIn(BaseModel):
    enabled: bool | None = None
    severity: Literal["error", "warning"] | None = None
    params: dict[str, Any] | None = Field(None, description="Only keys listed in default_params are accepted")


class TrustedSellerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime


class TrustedSellerIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
