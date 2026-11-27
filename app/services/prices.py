from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import STORES, Component, Offer, TrustedSeller
from app.schemas.build import PriceLine, PricingOut, StoreTotal
from app.schemas.catalog import OfferOut


def normalize_seller(name: str | None) -> str:
    return " ".join((name or "").lower().split())


class PriceService:
    """Price tables and totals for a set of components."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._trusted: set[str] | None = None

    def trusted_sellers(self) -> set[str]:
        if self._trusted is None:
            self._trusted = set(self.db.scalars(select(TrustedSeller.name_normalized)))
        return self._trusted

    def visible_offers(self, component: Component) -> list[Offer]:
        """Offers shown to users: real prices only, Ozon ones only from trusted sellers."""
        trusted = self.trusted_sellers()
        return [
            o
            for o in component.offers
            if not o.is_demo and (o.store != "ozon" or normalize_seller(o.seller) in trusted)
        ]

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
