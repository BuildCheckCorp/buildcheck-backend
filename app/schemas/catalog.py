from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CategoryCode = Literal["cpu", "motherboard", "ram", "gpu", "psu", "case", "cooler", "storage"]
StoreCode = Literal["dns", "citilink", "ozon"]
SortOrder = Literal["price_asc", "price_desc", "name"]


class CategoryOut(BaseModel):
    code: CategoryCode
    name: str
    components_count: int


class OfferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    store: StoreCode
    price: float
    in_stock: bool
    url: str
    seller: str | None = None
    is_demo: bool
    updated_at: datetime


class ComponentOut(BaseModel):
    id: int
    category: CategoryCode
    brand: str
    model: str
    title: str
    mpn: str
    specs: dict[str, Any]
    is_demo: bool
    offers: list[OfferOut]
    min_price: float | None = Field(description="Lowest in-stock price across stores")
    min_price_store: StoreCode | None


class ComponentPage(BaseModel):
    items: list[ComponentOut]
    total: int
    page: int
    page_size: int


class SpecFacet(BaseModel):
    key: str
    label: str
    values: list[str]


class FacetsOut(BaseModel):
    brands: list[str]
    price_min: float | None
    price_max: float | None
    specs: list[SpecFacet]
