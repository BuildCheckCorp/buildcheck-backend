from __future__ import annotations

from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.errors import NotFoundError
from app.models import Category, Component, Offer, TrustedSeller
from app.schemas.catalog import (
    CategoryOut,
    ComponentOut,
    FacetsOut,
    OfferOut,
    SpecFacet,
)
from app.services.prices import PriceService

# Spec fields offered as catalogue filters, with their Russian labels.
FACET_FIELDS: dict[str, list[tuple[str, str]]] = {
    "cpu": [("socket", "Сокет"), ("generation", "Поколение"), ("mem_type", "Тип памяти"), ("cores", "Ядер")],
    "motherboard": [
        ("socket", "Сокет"),
        ("form_factor", "Форм-фактор"),
        ("mem_type", "Тип памяти"),
        ("chipset", "Чипсет"),
    ],
    "ram": [
        ("type", "Тип"),
        ("capacity", "Объём комплекта, ГБ"),
        ("modules", "Модулей"),
        ("speed", "Частота, МГц"),
    ],
    "gpu": [("vram_gb", "Видеопамять, ГБ"), ("power_connector", "Питание")],
    "psu": [("form_factor", "Форм-фактор"), ("wattage", "Мощность, Вт"), ("efficiency", "Сертификат")],
    "case": [("supported_mb_form_factors", "Форм-фактор платы"), ("psu_form_factor", "Блок питания")],
    "cooler": [("type", "Тип"), ("supported_sockets", "Сокет")],
    "storage": [("interface", "Интерфейс"), ("capacity_gb", "Объём, ГБ")],
}


def _sort_key(value: str) -> tuple[int, float, str]:
    try:
        return (0, float(value), "")
    except ValueError:
        return (1, 0.0, value)


class CatalogService:
    """Catalogue search, filters and component cards."""

    def __init__(self, db: Session, prices: PriceService | None = None) -> None:
        self.db = db
        self.prices = prices or PriceService(db)

    # ---- output ----

    def to_out(self, component: Component) -> ComponentOut:
        best = self.prices.best_offer(component)
        return ComponentOut(
            id=component.id,
            category=component.category,
            brand=component.brand,
            model=component.model,
            title=component.title,
            mpn=component.mpn,
            specs=component.specs,
            is_demo=component.is_demo,
            offers=[OfferOut.model_validate(o) for o in self.prices.visible_offers(component)],
            min_price=float(best.price) if best else None,
            min_price_store=best.store if best else None,
        )

    # ---- queries ----

    def list_categories(self) -> list[CategoryOut]:
        counts = dict(
            self.db.execute(select(Component.category, func.count()).group_by(Component.category)).all()
        )
        categories = self.db.scalars(select(Category).order_by(Category.sort_order)).all()
        return [
            CategoryOut(code=c.code, name=c.name, components_count=counts.get(c.code, 0)) for c in categories
        ]

    def get(self, component_id: int) -> Component:
        component = self.db.scalar(
            select(Component).where(Component.id == component_id).options(selectinload(Component.offers))
        )
        if not component:
            raise NotFoundError("Деталь не найдена")
        return component

    def get_many(self, component_ids: list[int]) -> dict[int, Component]:
        if not component_ids:
            return {}
        rows = self.db.scalars(
            select(Component).where(Component.id.in_(component_ids)).options(selectinload(Component.offers))
        )
        return {c.id: c for c in rows}

    def _min_price_subquery(self):
        """Lowest visible in-stock price per component (real prices only)."""
        trusted = select(TrustedSeller.name_normalized)
        visible = or_(Offer.store != "ozon", func.lower(func.btrim(Offer.seller)).in_(trusted))
        return (
            select(Offer.component_id, func.min(Offer.price).label("min_price"))
            .where(Offer.in_stock.is_(True), Offer.is_demo.is_(False), visible)
            .group_by(Offer.component_id)
            .subquery()
        )

    @staticmethod
    def _spec_condition(key: str, value: str):
        """Match a spec that is either a scalar equal to `value` or a list containing it."""
        field = Component.specs[key]
        candidates: list[Any] = [value]
        try:
            number = float(value)
            candidates.append(int(number) if number.is_integer() else number)
        except ValueError:
            pass
        if value.lower() in ("true", "false"):
            candidates.append(value.lower() == "true")
        conditions = [field.astext == value]
        conditions += [field.contains([c]) for c in candidates]
        return or_(*conditions)

    def search(
        self,
        *,
        category: str | None = None,
        q: str | None = None,
        brands: list[str] | None = None,
        price_min: float | None = None,
        price_max: float | None = None,
        in_stock: bool = False,
        spec_filters: dict[str, list[str]] | None = None,
        sort: str = "price_asc",
        page: int = 1,
        page_size: int = 24,
    ) -> tuple[list[Component], int]:
        """Filtered, sorted page of components and the total number of matches."""
        prices = self._min_price_subquery()
        stmt: Select = select(Component).outerjoin(prices, prices.c.component_id == Component.id)

        if category:
            stmt = stmt.where(Component.category == category)
        if q and q.strip():
            for word in q.split()[:6]:
                pattern = f"%{word.replace('%', '').replace('_', '')}%"
                stmt = stmt.where(
                    or_(
                        Component.brand.ilike(pattern),
                        Component.model.ilike(pattern),
                        Component.mpn.ilike(pattern),
                    )
                )
        if brands:
            stmt = stmt.where(func.lower(Component.brand).in_([b.lower() for b in brands]))
        if price_min is not None:
            stmt = stmt.where(prices.c.min_price >= price_min)
        if price_max is not None:
            stmt = stmt.where(prices.c.min_price <= price_max)
        if in_stock:
            stmt = stmt.where(prices.c.min_price.is_not(None))
        for key, values in (spec_filters or {}).items():
            # values of one key are alternatives, different keys must all match
            stmt = stmt.where(and_(or_(*[self._spec_condition(key, v) for v in values])))

        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0

        if sort == "price_desc":
            stmt = stmt.order_by(prices.c.min_price.desc().nulls_last(), Component.id)
        elif sort == "name":
            stmt = stmt.order_by(Component.brand, Component.model, Component.id)
        else:
            stmt = stmt.order_by(prices.c.min_price.asc().nulls_last(), Component.id)

        stmt = stmt.options(selectinload(Component.offers)).limit(page_size).offset((page - 1) * page_size)
        return list(self.db.scalars(stmt)), total

    def facets(self, category: str | None = None) -> FacetsOut:
        """Values available for filtering: brands, price range and spec values."""
        prices = self._min_price_subquery()
        stmt = select(Component.brand, Component.specs, prices.c.min_price).outerjoin(
            prices, prices.c.component_id == Component.id
        )
        if category:
            stmt = stmt.where(Component.category == category)
        rows = self.db.execute(stmt).all()

        brands = sorted({r.brand for r in rows}, key=str.lower)
        known_prices = [float(r.min_price) for r in rows if r.min_price is not None]
        spec_facets: list[SpecFacet] = []
        for key, label in FACET_FIELDS.get(category or "", []):
            values: set[str] = set()
            for r in rows:
                raw = (r.specs or {}).get(key)
                if raw is None:
                    continue
                for v in raw if isinstance(raw, list) else [raw]:
                    values.add(str(v))
            if values:
                spec_facets.append(SpecFacet(key=key, label=label, values=sorted(values, key=_sort_key)))
        return FacetsOut(
            brands=brands,
            price_min=min(known_prices) if known_prices else None,
            price_max=max(known_prices) if known_prices else None,
            specs=spec_facets,
        )
