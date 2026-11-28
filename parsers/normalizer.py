"""Normalization of raw store data and matching of products across stores."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Component

_PACKAGING = re.compile(r"\b(box|oem|tray|ret|retail|wof)\b", re.IGNORECASE)


def search_query(brand: str, model: str) -> str:
    """Text to type into a store search (Citilink, DNS): words that narrow the result
    the wrong way (packaging, years and standards in brackets) are left out. The match
    itself still checks the full model, packaging included."""
    text = re.sub(r"\([^)]*\)", " ", f"{brand} {model}")
    text = _PACKAGING.sub(" ", text)
    return " ".join(text.split())


_MPN_STRIP = re.compile(r"[\s\-_/.,\\]+")
_NON_ALNUM = re.compile(r"[^0-9a-zа-яё]+", re.IGNORECASE)
_PRICE_JUNK = re.compile(r"[^\d.,]")

# Words that stores add to titles but manufacturers do not use in model names.
_NOISE_WORDS = {
    "процессор",
    "видеокарта",
    "материнская",
    "плата",
    "оперативная",
    "память",
    "блок",
    "питания",
    "корпус",
    "кулер",
    "накопитель",
    "ssd",
    "hdd",
    "oem",
    "box",
    "ret",
    "retail",
    "новый",
    "для",
    "комплект",
    "система",
    "охлаждения",
    "жидкостного",
    "устройство",
    "охлаждение",
}


# Tokens that turn a model into a different product.
_VARIANT_MARKERS = {
    "ti",
    "super",
    "xt",
    "xtx",
    "pro",
    "max",
    "plus",
    "mini",
    "lite",
    "se",
    "v2",
    "ii",
    "f",
    "kf",
    "ks",
    # "MAG B550 TOMAHAWK" and "MAG B550 TOMAHAWK WIFI" are different boards.
    "wifi",
}

# A part number in square brackets inside a store title (DNS: "AK400 ZERO DARK
# [R-AK400-BKNNMN-G-2] черный"). Spec lists in brackets have spaces and commas and do not match.
_BRACKETED_CODE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9\-_/.]{4,})\]")
# A catalogue MPN that is a real part number, not just the model name repeated.
_PART_NUMBER = re.compile(r"(?=.*\d)(?=.*[A-Z])[A-Z0-9]{6,}")


OTHER_PRODUCT = "other"

# A model code: letters and digits together, e.g. pf450, ak400, sn850x, 7800x3d.
_MODEL_CODE = re.compile(r"(?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{4,}")
_BOX_WORDS = {"box", "ret", "retail"}
_OEM_WORDS = {"oem", "tray"}


def variant_markers(text: str | None) -> set[str]:
    """Variant words in a store title. "80 PLUS" (a PSU efficiency certificate) is not
    the "Plus" of a model name and is ignored."""
    tokens = normalize_text(text).split()
    found = set()
    for i, token in enumerate(tokens):
        if token in _VARIANT_MARKERS and not (token == "plus" and i > 0 and tokens[i - 1] == "80"):
            found.add(token)
    return found


def packaging(text: str | None) -> str | None:
    """'box' / 'oem' when the text names the packaging of a processor, else None."""
    tokens = set(normalize_text(text).split())
    has_box, has_oem = bool(tokens & _BOX_WORDS), bool(tokens & _OEM_WORDS)
    if has_box == has_oem:
        return None
    return "box" if has_box else "oem"


# How stores start product titles -> catalogue category. Checked in order.
_KIND_PREFIXES: list[tuple[tuple[str, ...], str]] = [
    (
        (
            "компьютер",
            "системный блок",
            "игровой",
            "ноутбук",
            "моноблок",
            "неттоп",
            "сервер",
            "планшет",
            "монитор",
            "комплект",
            "набор",
            "мини пк",
            "платформа",
        ),
        OTHER_PRODUCT,
    ),
    (("процессор",), "cpu"),
    (("материнская плата", "системная плата"), "motherboard"),
    (("оперативная память", "модуль памяти", "память оперативная", "комплект памяти"), "ram"),
    (("видеокарта",), "gpu"),
    (("блок питания",), "psu"),
    (("корпус",), "case"),
    (
        (
            "кулер",
            "устройство охлаждения",
            "система охлаждения",
            "система жидкостного охлаждения",
            "система водяного охлаждения",
            "сжо",
            "водяное охлаждение",
        ),
        "cooler",
    ),
    (("ssd", "накопитель", "жесткий диск", "жёсткий диск", "твердотельный", "hdd"), "storage"),
]


def product_kind(title: str | None) -> str | None:
    """Catalogue category named at the start of a store title, OTHER_PRODUCT for
    things that merely contain components (PCs, laptops), None when unknown."""
    head = normalize_text(title)
    for prefixes, kind in _KIND_PREFIXES:
        if any(head.startswith(prefix) for prefix in prefixes):
            return kind
    return None


def normalize_mpn(mpn: str | None) -> str:
    """Manufacturer part number in canonical form: upper case, no spaces/dashes/slashes/dots."""
    return _MPN_STRIP.sub("", (mpn or "").strip()).upper()


# Intel order code with the S-spec appended, as DNS lists it: "CM8071504553828-SRL4N".
# Other stores name the part by the order code alone ("[CM8071504553828]").
_INTEL_SSPEC = re.compile(r"^\s*([A-Za-z0-9]{8,})\s*-\s*S[A-Za-z0-9]{4}\s*$")


def mpn_aliases(mpn: str | None) -> list[str]:
    """Canonical forms a store may use for a catalogue MPN, the full one first."""
    full = normalize_mpn(mpn)
    aliases = [full] if full else []
    match = _INTEL_SSPEC.match(mpn or "")
    if match:
        aliases.append(normalize_mpn(match.group(1)))
    return aliases


# Russian colour adjectives (any gender / number) -> the English word the catalogue uses:
# the DNS catalogue import turns "черный" into "Black", store titles keep "черная", "белые".
_RU_COLOURS = {
    "черн": "black",
    "бел": "white",
    "сер": "gray",
    "серебрист": "silver",
    "розов": "pink",
    "син": "blue",
    "красн": "red",
    "зелен": "green",
}
_RU_COLOUR = re.compile(r"^(черн|бел|серебрист|сер|розов|син|красн|зелен)(ый|ий|ая|яя|ое|ее|ые|ие)$")


def _english_colour(token: str) -> str:
    match = _RU_COLOUR.match(token.replace("ё", "е"))
    return _RU_COLOURS[match.group(1)] if match else token


# "128 ГБ" (DNS titles) and "128GB" (catalogue models) are one token: "128gb".
_CAPACITY = re.compile(r"(?<![\w.])(\d+)\s*(гб|gb|тб|tb)(?![\w])")
_CAPACITY_UNIT = {"гб": "gb", "gb": "gb", "тб": "tb", "tb": "tb"}


def normalize_text(text: str | None) -> str:
    """Lower-cased alphanumeric tokens joined by single spaces (Russian colours in English,
    capacities as one token)."""
    lowered = _CAPACITY.sub(lambda m: m.group(1) + _CAPACITY_UNIT[m.group(2)], (text or "").lower())
    return " ".join(_english_colour(t) for t in _NON_ALNUM.sub(" ", lowered).split())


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
    # False for used / refurbished items: they are skipped.
    condition_new: bool = True
    # Where the offer came from inside its source ("строка 12" of an imported file).
    source_ref: str | None = None


@dataclass
class NormalizedOffer:
    store: str
    url: str
    component_id: int
    price: Decimal
    in_stock: bool
    matched_by: str  # "mpn" | "model"


class NormalizationError(ValueError):
    """The raw offer is broken (no price, no link): reported in the parser journal."""


class SkipOffer(Exception):
    """The offer is valid but not wanted (not in the catalogue, used item)."""


class Normalizer:
    """Maps raw offers onto catalogue components: by MPN first, then by brand+model."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._by_model: dict[str, int] | None = None
        self._by_mpn: dict[str, int] | None = None
        self._categories: dict[int, str] | None = None
        self._packaging: dict[int, str | None] | None = None

    def find_component(
        self, mpn: str | None, brand: str | None, model: str | None, title: str = ""
    ) -> tuple[int, str] | None:
        """Return (component_id, matched_by) or None when the product is not in the catalogue."""
        normalized = normalize_mpn(mpn)
        if normalized and normalized in self._mpn_index():
            return self._mpn_index()[normalized], "mpn"
        # Store titles often contain the MPN in brackets or at the end.
        if title:
            known = self._mpn_index()
            for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-_/.]{4,}", title):
                candidate = normalize_mpn(token)
                # "SE-224-XTS" inside "SE-224-XTS ARGB" is the model name, not a part number:
                # the words decide which variant it is (below).
                if candidate in known and candidate not in self._model_like_mpns:
                    return known[candidate], "mpn"
        store_text = f"{brand or ''} {model or ''} {title}"
        # The title names its own part number and it is not ours: by model words alone
        # "AK400" would match "AK400 ZERO DARK [R-AK400-BKNNMN-G-2]", a different product.
        codes = {normalize_mpn(code) for code in _BRACKETED_CODE.findall(title)}
        index = self._model_index()
        for key in (model_key(brand, model), model_key(None, title)):
            if (
                key
                and key in index
                and self._same_packaging(index[key], store_text)
                and self._same_part(index[key], codes)
            ):
                return index[key], "model"
        # Fallback: every token of a catalogue "brand model" occurs in the store title.
        best = self._match_by_tokens(store_text, codes)
        if best is not None:
            return best, "model"
        return None

    def _same_part(self, component_id: int, codes: set[str]) -> bool:
        """False when the store title names a part number and the component has a
        different real one; a component whose MPN is just its model name passes."""
        parts = self._part_number_index().get(component_id)
        return not codes or parts is None or not parts.isdisjoint(codes)

    def _part_number_index(self) -> dict[int, set[str]]:
        """Real part numbers of the components (with the forms stores use, see mpn_aliases)."""
        if not hasattr(self, "_part_numbers"):
            rows = self.db.execute(
                select(
                    Component.id, Component.brand, Component.model, Component.mpn, Component.mpn_normalized
                )
            ).all()
            self._part_numbers = {
                r.id: set(mpn_aliases(r.mpn)) | {r.mpn_normalized}
                for r in rows
                if _PART_NUMBER.fullmatch(r.mpn_normalized or "")
                and r.mpn_normalized not in (normalize_mpn(r.model), normalize_mpn(f"{r.brand} {r.model}"))
            }
        return self._part_numbers

    def _match_by_tokens(self, text: str, codes: set[str] | frozenset[str] = frozenset()) -> int | None:
        """Most specific catalogue model whose tokens are all present in `text`.

        Rejected when the title carries a variant marker the catalogue model
        lacks ("RTX 4060 Ti" must not match "RTX 4060"), or when two different
        components match equally well.
        """
        title_tokens = set(normalize_text(text).split())
        if not title_tokens:
            return None
        kind = product_kind(text)
        if kind == OTHER_PRODUCT:
            return None  # a ready-made PC "with Ryzen 7 9800X3D" is not that processor
        categories = self._category_index()
        markers = variant_markers(text)
        matches: list[tuple[int, int]] = []
        for key, component_id in self._model_index().items():
            tokens = set(key.split())
            if not tokens <= title_tokens:
                continue
            if len(tokens) < 3:
                # "DeepCool PF450", "DeepCool AK400": two words are enough only with a
                # model code and when the title says it is a product of the same kind.
                has_code = any(_MODEL_CODE.fullmatch(t) for t in tokens)
                if len(tokens) < 2 or not has_code or kind is None:
                    continue
            if kind is not None and categories.get(component_id) != kind:
                continue
            if markers - tokens:
                continue
            if not self._same_packaging(component_id, text):
                continue
            if not self._same_part(component_id, codes):
                continue
            matches.append((len(tokens), component_id))
        if not matches:
            return None
        matches.sort(reverse=True)
        if len(matches) > 1 and matches[0][0] == matches[1][0] and matches[0][1] != matches[1][1]:
            return None
        return matches[0][1]

    def _same_packaging(self, component_id: int, store_text: str) -> bool:
        """A catalogue part sold "BOX" (with cooler, retail box) is a different item
        from the same chip "OEM" (tray) and vice versa; unspecified matches either."""
        wanted = self._packaging_index().get(component_id)
        offered = packaging(store_text)
        return wanted is None or offered is None or wanted == offered

    def _packaging_index(self) -> dict[int, str | None]:
        if self._packaging is None:
            rows = self.db.execute(select(Component.id, Component.model)).all()
            self._packaging = {r.id: packaging(r.model) for r in rows}
        return self._packaging

    def _category_index(self) -> dict[int, str]:
        if self._categories is None:
            self._categories = dict(self.db.execute(select(Component.id, Component.category)).all())
        return self._categories

    def _mpn_index(self) -> dict[str, int]:
        if self._by_mpn is None:
            rows = self.db.execute(
                select(Component.mpn, Component.mpn_normalized, Component.model, Component.id)
            ).all()
            self._by_mpn = {r.mpn_normalized: r.id for r in rows if r.mpn_normalized}
            for r in rows:
                for alias in mpn_aliases(r.mpn)[1:]:
                    self._by_mpn.setdefault(alias, r.id)  # an exact MPN of another part wins
            # "MPNs" that are just the start of the model name ("SE-224-XTS" of "SE-224-XTS
            # Black"): found inside a store title they say nothing about the variant.
            self._model_like_mpns = {
                r.mpn_normalized
                for r in rows
                if r.mpn_normalized and normalize_mpn(r.model).startswith(r.mpn_normalized)
            }
        return self._by_mpn

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        """Validate a raw offer and attach it to a component.

        Raises NormalizationError for broken data and SkipOffer for products
        that are not in the catalogue.
        """
        price = parse_price(raw.price)
        if price is None:
            raise NormalizationError(f"не удалось разобрать цену: {raw.price!r}")
        if not raw.url or not raw.url.startswith(("http://", "https://")):
            raise NormalizationError("у предложения нет ссылки на товар")
        if not raw.condition_new:
            raise SkipOffer("товар не новый")
        match = self.find_component(raw.mpn, raw.brand, raw.model, raw.title)
        if match is None:
            name = raw.mpn or raw.title or f"{raw.brand} {raw.model}"
            raise SkipOffer(f"товара нет в каталоге: {name}")
        component_id, matched_by = match
        return NormalizedOffer(
            store=raw.store,
            url=raw.url[:1000],
            component_id=component_id,
            price=price,
            in_stock=bool(raw.in_stock),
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
