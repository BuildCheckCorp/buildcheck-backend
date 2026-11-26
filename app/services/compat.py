from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compat.base import Part, RuleConfig
from app.compat.engine import CompatEngine, CompatReport
from app.models import CompatRule, Component
from app.schemas.build import CompatOut, IssueOut


def to_part(component: Component, qty: int = 1) -> Part:
    return Part(
        component_id=component.id,
        category=component.category,
        title=component.title,
        specs=component.specs or {},
        qty=qty,
    )


def report_to_out(report: CompatReport) -> CompatOut:
    return CompatOut(
        compatible=report.compatible,
        errors_count=len(report.errors),
        warnings_count=len(report.warnings),
        issues=[
            IssueOut(code=i.code, severity=i.severity, message=i.message, component_ids=list(i.component_ids))
            for i in report.issues
        ],
        component_status=report.severity_by_component(),
    )


class CompatService:
    """Bridges the database (rule settings, components) and the pure engine."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._engine: CompatEngine | None = None

    def load_configs(self) -> dict[str, RuleConfig]:
        rows = self.db.scalars(select(CompatRule)).all()
        return {
            r.code: RuleConfig(enabled=r.enabled, severity=r.severity, params=dict(r.params or {}))
            for r in rows
        }

    def engine(self) -> CompatEngine:
        """Engine configured from `compat_rules` (cached for the request)."""
        if self._engine is None:
            self._engine = CompatEngine(configs=self.load_configs())
        return self._engine

    def check(self, items: list[tuple[Component, int]]) -> CompatOut:
        report = self.engine().check([to_part(c, qty) for c, qty in items])
        return report_to_out(report)
