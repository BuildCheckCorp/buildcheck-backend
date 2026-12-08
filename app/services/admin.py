from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, delete, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.compat.rules import ALL_RULES
from app.errors import ConflictError, NotFoundError, ValidationFailed
from app.models import STORES, CompatRule, Component, Offer, ParserRun, StoreSearch
from app.schemas.admin import ParserRunOut, ParserRunReport, RuleOut, RunReportItem, StoreStatus

RULE_CLASSES = {rule.code: rule for rule in ALL_RULES}
ACTIVE_STATUSES = ("queued", "running")
# Runs that search the store part by part (a price file or a catalogue import does not).
SEARCH_TRIGGERS = ("schedule", "manual")
# Keep in sync with parsers.scheduler.STALE_AFTER.
STALE_AFTER = timedelta(hours=20)


class AdminService:
    """Operations of the administrator panel."""

    def __init__(self, db: Session) -> None:
        self.db = db

    # ---- parsers ----

    def request_runs(self, store: str | None) -> list[ParserRun]:
        """Queue a manual update for one store or for all of them.

        The parser worker picks queued runs up. A store that already has a
        queued/running update is not queued twice.
        """
        stores = [store] if store else list(STORES)
        # A run "running" for hours is dead (the worker closes it on its next poll)
        # and must not block new requests.
        alive_since = datetime.now(UTC) - STALE_AFTER
        busy = set(
            self.db.scalars(
                select(ParserRun.store).where(
                    or_(
                        ParserRun.status == "queued",
                        and_(ParserRun.status == "running", ParserRun.started_at >= alive_since),
                    )
                )
            )
        )
        runs = [ParserRun(store=s, trigger="manual", status="queued") for s in stores if s not in busy]
        if not runs:
            raise ConflictError("Обновление уже выполняется или стоит в очереди")
        self.db.add_all(runs)
        self.db.commit()
        return runs

    def request_catalog_import(self) -> ParserRun:
        """Queue an import of new components from DNS into the database.

        It runs in the parser worker like a store update (trigger "catalog") and shares
        DNS with the price update, so it is not queued next to another DNS run.
        """
        alive_since = datetime.now(UTC) - STALE_AFTER
        busy = self.db.scalar(
            select(ParserRun.id).where(
                ParserRun.store == "dns",
                or_(
                    ParserRun.status == "queued",
                    and_(ParserRun.status == "running", ParserRun.started_at >= alive_since),
                    # an import takes hours: a long "running" one is not dead
                    and_(ParserRun.status == "running", ParserRun.trigger == "catalog"),
                ),
            )
        )
        if busy is not None:
            raise ConflictError("DNS уже обновляется или стоит в очереди")
        run = ParserRun(store="dns", trigger="catalog", status="queued")
        self.db.add(run)
        self.db.commit()
        return run

    def list_runs(
        self, store: str | None, status: str | None, page: int, page_size: int
    ) -> tuple[list[ParserRun], int]:
        stmt = select(ParserRun)
        if store:
            stmt = stmt.where(ParserRun.store == store)
        if status:
            stmt = stmt.where(ParserRun.status == status)
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.db.scalars(
            stmt.order_by(ParserRun.id.desc()).limit(page_size).offset((page - 1) * page_size)
        ).all()
        return list(rows), total

    def get_run(self, run_id: int) -> ParserRun:
        run = self.db.scalar(
            select(ParserRun).where(ParserRun.id == run_id).options(selectinload(ParserRun.errors))
        )
        if not run:
            raise NotFoundError("Запуск не найден")
        return run

    def clear_search_journal(self, store: str | None = None) -> int:
        """Delete the search journal (of one store or all): every part is searched again."""
        stmt = delete(StoreSearch)
        if store:
            stmt = stmt.where(StoreSearch.store == store)
        deleted = self.db.execute(stmt).rowcount or 0
        self.db.commit()
        return deleted

    def run_report(self, run_id: int) -> ParserRunReport:
        """Parts a store update searched for, found or not, with the links to check them.

        The search journal keeps the latest search of every part, so the report of a run
        holds the parts whose latest search happened during that run. Price imports and
        catalogue imports do not search: their report is empty.
        """
        from parsers.registry import search_url_for

        run = self.db.get(ParserRun, run_id)
        if run is None:
            raise NotFoundError("Запуск не найден")
        items: list[RunReportItem] = []
        if run.started_at is not None and run.trigger in SEARCH_TRIGGERS:
            until = run.finished_at or datetime.now(UTC)
            rows = self.db.execute(
                select(StoreSearch, Component, Offer)
                .join(Component, Component.id == StoreSearch.component_id)
                .outerjoin(
                    Offer,
                    and_(
                        Offer.component_id == StoreSearch.component_id,
                        Offer.store == StoreSearch.store,
                        Offer.is_demo.is_(False),
                    ),
                )
                .where(
                    StoreSearch.store == run.store,
                    StoreSearch.searched_at >= run.started_at,
                    StoreSearch.searched_at <= until,
                )
                .order_by(StoreSearch.found.desc(), Component.category, Component.brand, Component.model)
            ).all()
            for search, component, offer in rows:
                found = search.found and offer is not None
                items.append(
                    RunReportItem(
                        component_id=component.id,
                        category=component.category,
                        brand=component.brand,
                        model=component.model,
                        found=found,
                        searched_at=search.searched_at,
                        price=offer.price if found else None,
                        in_stock=offer.in_stock if found else None,
                        offer_url=offer.url if found else None,
                        search_url=search_url_for(run.store, component.brand, component.model) or "",
                    )
                )
        found_count = sum(1 for item in items if item.found)
        return ParserRunReport(
            run_id=run.id,
            store=run.store,
            found_count=found_count,
            not_found_count=len(items) - found_count,
            items=items,
        )

    def store_statuses(self) -> list[StoreStatus]:
        stats = {
            row.store: row
            for row in self.db.execute(
                select(
                    Offer.store,
                    func.count().label("total"),
                    func.sum(case((Offer.is_demo.is_(True), 1), else_=0)).label("demo"),
                    func.max(case((Offer.is_demo.is_(False), Offer.updated_at))).label("last_update"),
                ).group_by(Offer.store)
            )
        }
        result = []
        for store in STORES:
            runs = self.db.scalars(
                select(ParserRun).where(ParserRun.store == store).order_by(ParserRun.id.desc()).limit(20)
            ).all()
            last = next((r for r in runs if r.status not in ACTIVE_STATUSES), None)
            active = next((r for r in runs if r.status in ACTIVE_STATUSES), None)
            row = stats.get(store)
            result.append(
                StoreStatus(
                    store=store,
                    offers_count=row.total if row else 0,
                    demo_offers_count=int(row.demo or 0) if row else 0,
                    last_price_update=row.last_update if row else None,
                    last_run=ParserRunOut.model_validate(last) if last else None,
                    active_run=ParserRunOut.model_validate(active) if active else None,
                )
            )
        return result

    # ---- compatibility rules ----

    def _rule_out(self, row: CompatRule) -> RuleOut:
        cls = RULE_CLASSES.get(row.code)
        defaults = dict(cls.default_params) if cls else {}
        return RuleOut(
            code=row.code,
            description=row.description,
            severity=row.severity,
            default_severity=cls.default_severity if cls else row.severity,
            enabled=row.enabled,
            params={**defaults, **(row.params or {})},
            default_params=defaults,
        )

    def list_rules(self) -> list[RuleOut]:
        rows = self.db.scalars(select(CompatRule).order_by(CompatRule.id)).all()
        return [self._rule_out(r) for r in rows]

    def update_rule(
        self,
        code: str,
        enabled: bool | None,
        severity: str | None,
        params: dict[str, Any] | None,
    ) -> RuleOut:
        row = self.db.scalar(select(CompatRule).where(CompatRule.code == code))
        if not row:
            raise NotFoundError("Правило не найдено")
        if enabled is not None:
            row.enabled = enabled
        if severity is not None:
            row.severity = severity
        if params is not None:
            row.params = {**(row.params or {}), **self._validated_params(code, params)}
        self.db.commit()
        return self._rule_out(row)

    @staticmethod
    def _validated_params(code: str, params: dict[str, Any]) -> dict[str, Any]:
        cls = RULE_CLASSES.get(code)
        defaults = cls.default_params if cls else {}
        clean: dict[str, Any] = {}
        for key, value in params.items():
            if key not in defaults:
                raise ValidationFailed(f"У правила нет параметра «{key}»")
            default = defaults[key]
            if isinstance(default, list):
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise ValidationFailed(f"Параметр «{key}» должен быть списком строк")
            elif isinstance(default, int | float):
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise ValidationFailed(f"Параметр «{key}» должен быть числом")
                if value < 0 or value > 100_000:
                    raise ValidationFailed(f"Параметр «{key}» вне допустимого диапазона")
            clean[key] = value
        return clean
