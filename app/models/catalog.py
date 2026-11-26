from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

CATEGORY_CODES = ("cpu", "motherboard", "ram", "gpu", "psu", "case", "cooler", "storage")
STORES = ("dns", "citilink", "ozon")


class Category(Base):
    __tablename__ = "categories"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    components: Mapped[list[Component]] = relationship(back_populates="category_ref")


class Component(Base):
    __tablename__ = "components"
    __table_args__ = (
        UniqueConstraint("mpn_normalized", name="uq_components_mpn_normalized"),
        Index("ix_components_category_brand", "category", "brand"),
        Index("ix_components_specs", "specs", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    category: Mapped[str] = mapped_column(ForeignKey("categories.code"), index=True)
    brand: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(200))
    # Manufacturer part number as printed, and its normalized form used for matching
    # the same product across stores (upper case, no spaces/dashes).
    mpn: Mapped[str] = mapped_column(String(100))
    mpn_normalized: Mapped[str] = mapped_column(String(100))
    # Category-specific characteristics, validated by app.schemas.specs.
    specs: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    category_ref: Mapped[Category] = relationship(back_populates="components")
    offers: Mapped[list[Offer]] = relationship(
        back_populates="component", cascade="all, delete-orphan", order_by="Offer.store"
    )

    @property
    def title(self) -> str:
        return f"{self.brand} {self.model}"


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        UniqueConstraint("component_id", "store", name="uq_offers_component_store"),
        CheckConstraint("store IN ('dns', 'citilink', 'ozon')", name="ck_offers_store"),
        CheckConstraint("price >= 0", name="ck_offers_price"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    component_id: Mapped[int] = mapped_column(ForeignKey("components.id", ondelete="CASCADE"), index=True)
    store: Mapped[str] = mapped_column(String(16))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    url: Mapped[str] = mapped_column(String(1000))
    # Marketplace seller name; only meaningful for Ozon.
    seller: Mapped[str | None] = mapped_column(String(200))
    # True for seed prices that were never confirmed by a real parser run.
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    component: Mapped[Component] = relationship(back_populates="offers")
