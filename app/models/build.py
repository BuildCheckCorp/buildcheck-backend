from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

if TYPE_CHECKING:
    from app.models.catalog import Component
    from app.models.user import User


class Build(Base):
    __tablename__ = "builds"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    # Public read-only link token (/b/{share_token}); NULL means sharing is off.
    share_token: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[User] = relationship(back_populates="builds")
    items: Mapped[list[BuildItem]] = relationship(
        back_populates="build", cascade="all, delete-orphan", order_by="BuildItem.id"
    )


class BuildItem(Base):
    __tablename__ = "build_items"
    __table_args__ = (
        UniqueConstraint("build_id", "component_id", name="uq_build_items_build_component"),
        CheckConstraint("qty >= 1 AND qty <= 8", name="ck_build_items_qty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    build_id: Mapped[int] = mapped_column(ForeignKey("builds.id", ondelete="CASCADE"), index=True)
    component_id: Mapped[int] = mapped_column(ForeignKey("components.id", ondelete="CASCADE"), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    build: Mapped[Build] = relationship(back_populates="items")
    component: Mapped[Component] = relationship()
