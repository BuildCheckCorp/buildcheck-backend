from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.catalog import CategoryCode, ComponentOut, OfferOut, StoreCode


class ItemIn(BaseModel):
    component_id: int
    qty: int = Field(1, ge=1, le=8)


def merge_duplicate_items(items: list[ItemIn]) -> list[ItemIn]:
    """Lines with the same component are summed; the per-part limit still applies."""
    merged: dict[int, int] = {}
    for item in items:
        merged[item.component_id] = merged.get(item.component_id, 0) + item.qty
    if any(q > 8 for q in merged.values()):
        raise ValueError("Количество одной детали не может быть больше 8")
    return [ItemIn(component_id=cid, qty=qty) for cid, qty in merged.items()]


class ItemsIn(BaseModel):
    items: list[ItemIn] = Field(max_length=30)

    @field_validator("items")
    @classmethod
    def _merge_duplicates(cls, items: list[ItemIn]) -> list[ItemIn]:
        return merge_duplicate_items(items)


# ---- compatibility ----


class IssueOut(BaseModel):
    code: str
    severity: Literal["error", "warning"]
    message: str
    component_ids: list[int]


class CompatOut(BaseModel):
    compatible: bool
    errors_count: int
    warnings_count: int
    issues: list[IssueOut]
    component_status: dict[int, Literal["error", "warning"]] = Field(
        description="Worst issue severity per component id (parts to mark in the UI)"
    )


# ---- pricing ----


class PriceLine(BaseModel):
    component_id: int
    category: CategoryCode
    title: str
    qty: int
    offers: list[OfferOut]
    best_offer: OfferOut | None = Field(description="Cheapest in-stock offer")
    line_min_total: float | None = Field(description="best_offer.price * qty")


class StoreTotal(BaseModel):
    store: StoreCode
    total: float = Field(description="Sum of the parts this store has in stock")
    available_count: int
    missing_count: int
    complete: bool = Field(description="True when the store has every part of the build in stock")


class PricingOut(BaseModel):
    lines: list[PriceLine]
    stores: list[StoreTotal]
    min_total: float = Field(description="Cheapest total combining stores")
    min_total_complete: bool = Field(description="False when some parts have no in-stock offer at all")
    unavailable_component_ids: list[int]
    best_single_store: StoreCode | None = Field(description="Cheapest store that has the whole build")
    has_demo_prices: bool


# ---- builds ----


class BuildItemOut(BaseModel):
    component: ComponentOut
    qty: int


class EvaluationOut(BaseModel):
    items: list[BuildItemOut]
    compat: CompatOut
    pricing: PricingOut


class BuildCreateIn(ItemsIn):
    name: str = Field(min_length=1, max_length=120)


class BuildUpdateIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    items: list[ItemIn] | None = Field(None, max_length=30)

    @field_validator("items")
    @classmethod
    def _merge_duplicates(cls, items: list[ItemIn] | None) -> list[ItemIn] | None:
        return None if items is None else merge_duplicate_items(items)


class BuildItemQtyIn(BaseModel):
    qty: int = Field(1, ge=1, le=8)


class ReplaceItemIn(BaseModel):
    new_component_id: int


class BuildSummary(BaseModel):
    id: int
    name: str
    share_token: str | None
    items_count: int
    compatible: bool
    errors_count: int
    warnings_count: int
    min_total: float
    created_at: datetime
    updated_at: datetime


class BuildOut(EvaluationOut):
    id: int
    name: str
    share_token: str | None
    created_at: datetime
    updated_at: datetime


class SharedBuildOut(EvaluationOut):
    name: str
    updated_at: datetime


class ShareOut(BaseModel):
    share_token: str
    path: str = Field(description="Relative public URL, /b/{share_token}")


# ---- recommendations ----


class RecommendationIn(ItemsIn):
    category: CategoryCode
    replace_component_id: int | None = Field(
        None,
        description=(
            "Part of the build the candidate would replace. Without it the candidate replaces the "
            "whole category for single-part categories and is ADDED for memory and storage."
        ),
    )
    q: str | None = Field(None, max_length=100)
    brands: list[str] = Field(default_factory=list, max_length=20)
    only_compatible: bool = False
    in_stock_only: bool = False
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0)


class RecommendationItem(BaseModel):
    component: ComponentOut
    compatible: bool
    reasons: list[str] = Field(description="Why the part does not fit (empty for compatible parts)")


class RecommendationOut(BaseModel):
    items: list[RecommendationItem]
    total: int
    compatible_total: int
