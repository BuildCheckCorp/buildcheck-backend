from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Component
from app.schemas.build import RecommendationIn, RecommendationItem, RecommendationOut
from app.services.catalog import CatalogService
from app.services.compat import CompatService, to_part
from app.services.prices import PriceService

MULTI_PART_CATEGORIES = ("ram", "storage")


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
                    or_(
                        Component.brand.ilike(pattern),
                        Component.model.ilike(pattern),
                        Component.mpn.ilike(pattern),
                    )
                )
        if request.brands:
            stmt = stmt.where(func.lower(Component.brand).in_([b.lower() for b in request.brands]))
        candidates = list(self.db.scalars(stmt))

        engine = self.compat.engine()
        if request.replace_component_id is not None:
            # replacing one specific line (e.g. one of two memory kits)
            kept = [(c, qty) for c, qty in build if c.id != request.replace_component_id]
        elif request.category in MULTI_PART_CATEGORIES:
            # memory and storage are added next to what is already there, so slot
            # and capacity limits are judged against the whole set
            kept = list(build)
        else:
            # single-part categories: the candidate replaces the current part
            kept = [(c, qty) for c, qty in build if c.category != request.category]

        ranked: list[tuple[tuple, Component, list[str]]] = []
        for candidate in candidates:
            best = self.prices.best_offer(candidate)
            if request.in_stock_only and best is None:
                continue
            others = [to_part(c, qty) for c, qty in kept if c.id != candidate.id]
            already = next((qty for c, qty in kept if c.id == candidate.id), 0)
            report = engine.check([*others, to_part(candidate, already + 1 if already else 1)])
            reasons = [i.message for i in report.errors if candidate.id in i.component_ids]
            if request.only_compatible and reasons:
                continue
            price_key = float(best.price) if best else float("inf")
            ranked.append(((bool(reasons), price_key, candidate.title.lower()), candidate, reasons))

        ranked.sort(key=lambda row: row[0])
        # Full cards are built only for the requested page.
        page = ranked[request.offset : request.offset + request.limit]
        return RecommendationOut(
            items=[
                RecommendationItem(component=self.catalog.to_out(c), compatible=not reasons, reasons=reasons)
                for _, c, reasons in page
            ],
            total=len(ranked),
            compatible_total=sum(1 for _, _, reasons in ranked if not reasons),
        )
