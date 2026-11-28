from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import STORES, Component, Offer
from app.schemas.build import PriceLine, PricingOut, StoreTotal
from app.schemas.catalog import OfferOut


class PriceService:
    """Price tables and totals for a set of components."""

    def __init__(self, db: Session, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or get_settings()

    def visible_offers(self, component: Component) -> list[Offer]:
        """Offers shown to users: real prices only (demo seed prices are never shown)."""
        return [o for o in component.offers if not o.is_demo]

    def best_offer(self, component: Component) -> Offer | None:
        """Cheapest in-stock offer of a component, or None."""
        in_stock = [o for o in self.visible_offers(component) if o.in_stock]
        return min(in_stock, key=lambda o: (o.price, STORES.index(o.store)), default=None)

    def calculate(self, items: list[tuple[Component, int]]) -> PricingOut:
        """Per-part price table, per-store totals and the cheapest mixed total."""
        lines: list[PriceLine] = []
        store_sum = {s: 0.0 for s in STORES}
        store_have = {s: 0 for s in STORES}
        min_total = 0.0
        unavailable: list[int] = []
        has_demo = False

        for component, qty in items:
            offers = self.visible_offers(component)
            best = self.best_offer(component)
            has_demo = has_demo or any(o.is_demo for o in offers)
            for offer in offers:
                if offer.in_stock:
                    store_sum[offer.store] += float(offer.price) * qty
                    store_have[offer.store] += 1
            if best is None:
                unavailable.append(component.id)
            else:
                min_total += float(best.price) * qty
            lines.append(
                PriceLine(
                    component_id=component.id,
                    category=component.category,
                    title=component.title,
                    qty=qty,
                    offers=[OfferOut.model_validate(o) for o in offers],
                    best_offer=OfferOut.model_validate(best) if best else None,
                    line_min_total=round(float(best.price) * qty, 2) if best else None,
                )
            )

        count = len(items)
        stores = [
            StoreTotal(
                store=s,
                total=round(store_sum[s], 2),
                available_count=store_have[s],
                missing_count=count - store_have[s],
                complete=count > 0 and store_have[s] == count,
            )
            for s in STORES
        ]
        complete = [s for s in stores if s.complete]
        return PricingOut(
            lines=lines,
            stores=stores,
            min_total=round(min_total, 2),
            min_total_complete=not unavailable,
            unavailable_component_ids=unavailable,
            best_single_store=min(complete, key=lambda s: s.total).store if complete else None,
            has_demo_prices=has_demo,
        )
