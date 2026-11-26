from __future__ import annotations

from typing import Any

from sqlalchemy import Boolean, CheckConstraint, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

SEVERITIES = ("error", "warning")


class CompatRule(Base):
    """Admin-editable settings of a compatibility rule.

    The logic lives in app.compat.rules (one class per `code`); this row lets an
    administrator switch a rule on/off, change its severity and tune parameters.
    """

    __tablename__ = "compat_rules"
    __table_args__ = (
        CheckConstraint("severity IN ('error', 'warning')", name="ck_compat_rules_severity"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
