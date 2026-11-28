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


SnapshotKind = Literal["rate_limit", "blocked", "http_error", "parse_error", "empty"]


class SnapshotOut(BaseModel):
    """An unexpected store response saved as an HTML file (one per kind of problem)."""

    id: str
    store: StoreCode
    kind: SnapshotKind
    kind_label: str
    status: int | None = Field(description="HTTP status of the response")
    url: str = Field(description="Address the parser requested")
    final_url: str = Field(description="Address after redirects")
    message: str
    title: str = Field(description="<title> of the page")
    first_seen: datetime
    last_seen: datetime
    count: int = Field(description="How many times the same problem occurred")
    run_id: int | None = Field(description="Run in which it was first seen")
    last_run_id: int | None
    size: int = Field(description="Size of the saved file, bytes")
    truncated: bool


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
