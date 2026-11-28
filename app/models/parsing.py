from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# queued  - requested (by admin or scheduler), waiting for the parser worker
# running - worker picked it up
# success - finished without errors
# partial - finished, some items failed
# failed  - nothing could be processed (blocked, network down, crashed)
RUN_STATUSES = ("queued", "running", "success", "partial", "failed")
# import  - prices loaded by the administrator from a file (parsers/feed.py)
# catalog - new components from DNS into the catalogue (parsers/dns/catalog_import.py)
RUN_TRIGGERS = ("schedule", "manual", "import", "catalog")


class ParserRun(Base):
    __tablename__ = "parser_runs"
    __table_args__ = (
        CheckConstraint("store IN ('dns', 'citilink', 'regard')", name="ck_parser_runs_store"),
        CheckConstraint(
            "status IN ('queued', 'running', 'success', 'partial', 'failed')",
            name="ck_parser_runs_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    store: Mapped[str] = mapped_column(String(16), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="schedule", server_default="schedule")
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    items_processed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    errors_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    errors: Mapped[list[ParserError]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="ParserError.id"
    )


class StoreSearch(Base):
    """When a component was last searched for in a store and whether the store had it.

    The per-product parsers (DNS, Citilink, Regard) order their queue by it: components
    never searched first, then the stalest searches; a part the store does not sell is
    looked for again only after parsers.base.NOT_FOUND_RECHECK.
    """

    __tablename__ = "store_searches"
    __table_args__ = (
        CheckConstraint("store IN ('dns', 'citilink', 'regard')", name="ck_store_searches_store"),
    )

    component_id: Mapped[int] = mapped_column(
        ForeignKey("components.id", ondelete="CASCADE"), primary_key=True
    )
    store: Mapped[str] = mapped_column(String(16), primary_key=True)
    searched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    found: Mapped[bool] = mapped_column(Boolean)


class ParserError(Base):
    __tablename__ = "parser_errors"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("parser_runs.id", ondelete="CASCADE"), index=True)
    message: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    run: Mapped[ParserRun] = relationship(back_populates="errors")
