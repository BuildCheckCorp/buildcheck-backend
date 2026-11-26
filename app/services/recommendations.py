from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Component
from app.schemas.build import RecommendationIn, RecommendationItem, RecommendationOut
from app.services.catalog import CatalogService
from app.services.compat import CompatService, to_part
from app.services.prices import PriceService


class RecommendationService:
    """Rule-based suggestions: parts of a category that fit the current build,
    compatible ones first, cheapest first. No machine learning involved."""

    def __init__(
        self,
        db: Session,
        compat: CompatService | None = None,
        catalog: CatalogService | None = None,
        prices: PriceService | None = None,
    ) -> None:
        self.db = db
        self.prices = prices or PriceService(db)
        self.compat = compat or CompatService(db)
        self.catalog = catalog or CatalogService(db, self.prices)

    def recommend(self, request: RecommendationIn, build: list[tuple[Component, int]]) -> RecommendationOut:
        """Candidates of `request.category` ranked for the given build."""
        stmt = (
            select(Component)
            .where(Component.category == request.category)
            .options(selectinload(Component.offers))
        )
        if request.q and request.q.strip():
            for word in request.q.split()[:6]:
                pattern = f"%{word.replace('%', '').replace('_', '')}%"
                stmt = stmt.where(
                    or_(Component.brand.ilike(pattern), Component.model.ilike(pattern), Component.mpn.ilike(pattern))
                )
        if request.brands:
            stmt = stmt.where(func.lower(Component.brand).in_([b.lower() for b in request.brands]))
        candidates = list(self.db.scalars(stmt))

        engine = self.compat.engine()
        # The candidate replaces whatever the build has in this category.
        others = [to_part(c, qty) for c, qty in build if c.category != request.category]

        ranked: list[tuple[tuple, RecommendationItem]] = []
        for candidate in candidates:
            best = self.prices.best_offer(candidate)
            if request.in_stock_only and best is None:
                continue
            report = engine.check([*others, to_part(candidate)])
            reasons = [i.message for i in report.errors if candidate.id in i.component_ids]
            compatible = not reasons
            if request.only_compatible and not compatible:
                continue
            item = RecommendationItem(
                component=self.catalog.to_out(candidate), compatible=compatible, reasons=reasons
            )
            price_key = float(best.price) if best else float("inf")
            ranked.append(((not compatible, price_key, candidate.title.lower()), item))

        ranked.sort(key=lambda pair: pair[0])
        items = [item for _, item in ranked]
        return RecommendationOut(
            items=items[request.offset : request.offset + request.limit],
            total=len(items),
            compatible_total=sum(1 for i in items if i.compatible),
        )
