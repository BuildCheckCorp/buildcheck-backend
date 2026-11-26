"""Normalization of raw store data and matching of products across stores."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Component

_MPN_STRIP = re.compile(r"[\s\-_/.,\\]+")
_NON_ALNUM = re.compile(r"[^0-9a-zа-яё]+", re.IGNORECASE)
_PRICE_JUNK = re.compile(r"[^\d.,]")

# Words that stores add to titles but manufacturers do not use in model names.
_NOISE_WORDS = {
    "процессор", "видеокарта", "материнская", "плата", "оперативная", "память", "блок", "питания",
    "корпус", "кулер", "накопитель", "ssd", "hdd", "oem", "box", "ret", "retail", "новый", "для",
    "комплект", "система", "охлаждения", "жидкостного", "устройство", "охлаждение",
}


def normalize_mpn(mpn: str | None) -> str:
    """Manufacturer part number in canonical form: upper case, no spaces/dashes/slashes/dots."""
    return _MPN_STRIP.sub("", (mpn or "").strip()).upper()


def normalize_text(text: str | None) -> str:
    """Lower-cased alphanumeric tokens joined by single spaces."""
    return " ".join(_NON_ALNUM.sub(" ", (text or "").lower()).split())


def model_key(brand: str | None, model: str | None) -> str:
    """Key for the brand+model fallback match: brand and model tokens without store noise."""
    tokens = [t for t in normalize_text(f"{brand or ''} {model or ''}").split() if t not in _NOISE_WORDS]
    seen: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.append(token)
    return " ".join(seen)


def parse_price(raw: str | int | float | Decimal | None) -> Decimal | None:
    """'18 999 ₽' / '18999.00' / 18999 -> Decimal('18999.00'); None when it is not a price."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int | float | Decimal):
        value = Decimal(str(raw))
    else:
        cleaned = _PRICE_JUNK.sub("", raw.replace("\xa0", "").replace(" ", "").replace(" ", ""))
        if not cleaned:
            return None
        if "," in cleaned and "." in cleaned:
            cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            # "18,999" is a thousands separator, "18999,50" is a decimal comma
            head, _, tail = cleaned.rpartition(",")
            cleaned = head + tail if len(tail) == 3 else f"{head}.{tail}"
        try:
            value = Decimal(cleaned)
        except InvalidOperation:
            return None
    if value <= 0 or value > Decimal("100000000"):
        return None
    return value.quantize(Decimal("0.01"))


@dataclass
class RawOffer:
    """What a parser extracts from a store page. Descriptions and images are never collected."""

    store: str
    url: str
    title: str = ""
    brand: str | None = None
    model: str | None = None
    mpn: str | None = None
    price: str | int | float | Decimal | None = None
    in_stock: bool = True
    seller: str | None = None
    condition_new: bool = True


@dataclass
class NormalizedOffer:
    store: str
    url: str
    component_id: int
    price: Decimal
    in_stock: bool
    seller: str | None
    matched_by: str  # "mpn" | "model"


class NormalizationError(ValueError):
    """The raw offer cannot be used (no price, no match, ...)."""


class Normalizer:
    """Maps raw offers onto catalogue components: by MPN first, then by brand+model."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._by_model: dict[str, int] | None = None

    def find_component(self, mpn: str | None, brand: str | None, model: str | None, title: str = "") -> tuple[int, str] | None:
        """Return (component_id, matched_by) or None when the product is not in the catalogue."""
        normalized = normalize_mpn(mpn)
        if normalized:
            component_id = self.db.scalar(select(Component.id).where(Component.mpn_normalized == normalized))
            if component_id:
                return component_id, "mpn"
        index = self._model_index()
        for key in (model_key(brand, model), model_key(None, title)):
            if key and key in index:
                return index[key], "model"
        # Store titles often contain the MPN in brackets or at the end.
        if title:
            for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-_/.]{4,}", title):
                component_id = self.db.scalar(
                    select(Component.id).where(Component.mpn_normalized == normalize_mpn(token))
                )
                if component_id:
                    return component_id, "mpn"
        return None

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        """Validate a raw offer and attach it to a component; raises NormalizationError."""
        price = parse_price(raw.price)
        if price is None:
            raise NormalizationError(f"не удалось разобрать цену: {raw.price!r}")
        if not raw.url or not raw.url.startswith(("http://", "https://")):
            raise NormalizationError("у предложения нет ссылки на товар")
        match = self.find_component(raw.mpn, raw.brand, raw.model, raw.title)
        if match is None:
            name = raw.mpn or raw.title or f"{raw.brand} {raw.model}"
            raise NormalizationError(f"товар не найден в каталоге: {name}")
        component_id, matched_by = match
        seller = " ".join(raw.seller.split()) if raw.seller else None
        return NormalizedOffer(
            store=raw.store,
            url=raw.url[:1000],
            component_id=component_id,
            price=price,
            in_stock=bool(raw.in_stock),
            seller=seller,
            matched_by=matched_by,
        )

    def _model_index(self) -> dict[str, int]:
        if self._by_model is None:
            rows = self.db.execute(select(Component.id, Component.brand, Component.model)).all()
            self._by_model = {model_key(r.brand, r.model): r.id for r in rows}
            self._by_model.pop("", None)
        return self._by_model

    def components_count(self) -> int:
        return self.db.scalar(select(func.count()).select_from(Component)) or 0
