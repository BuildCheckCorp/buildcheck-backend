"""Regard (regard.ru) search parser.

Regard is a Next.js site: every page carries its Redux state in
``<script id="__NEXT_DATA__">``, so plain HTTP is enough and no browser is needed.
A search (``/catalog?search=...``) redirects to the category with the most hits;
the products are in ``props.initialState.listing.data[<group>].pages[<n>].data``.
A product record has ``title`` ("AMD Ryzen 5 5600 OEM"), ``vendor`` (brand),
``vendorcode`` (manufacturer part number), ``price`` (roubles, integer) and
``show_flag`` (1 = in stock: the card shows "В наличии" and "В корзину";
0 = "Нет в наличии").

An archived product is listed without a price: a part Regard sold before is then
shown as "нет в наличии" with its last price (see `RegardParser.normalize`).

A search for a model Regard does not sell returns "similar" products from an
unrelated category; the normalizer rejects them by MPN / model, so an empty
match is not an error.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

from sqlalchemy import select

from app.models import Offer
from parsers.base import BaseParser
from parsers.normalizer import NormalizedOffer, RawOffer, SkipOffer, search_query

__all__ = ["RegardParser", "products", "search_url", "vendor_codes"]

BASE_URL = "https://www.regard.ru"

_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)
# "100-100001488(BOX/CBX)": one base code, several packaging suffixes.
_SUFFIX_GROUP = re.compile(r"^(?P<base>[^()]+?)\s*\((?P<suffixes>[A-Za-z0-9]+(?:/[A-Za-z0-9]+)+)\)$")
_USED = re.compile(r"(?<!\w)(уцен\w*|б/у)(?!\w)", re.IGNORECASE)
# A part of "CODE/CODE" shorter than this is a piece of one code ("KF432C16BB1/16", "SNV3S/1000G").
_MIN_ALTERNATIVE = 6


def vendor_codes(code: str | None) -> list[str]:
    """Regard's `vendorcode` -> manufacturer part numbers. One product may list several:
    "100-100000927BOX/100-100000927CBX", "100-100001488(BOX/CBX)"."""
    code = " ".join((code or "").split())
    if not code:
        return []
    if match := _SUFFIX_GROUP.match(code):
        return [match["base"] + suffix for suffix in match["suffixes"].split("/")]
    parts = [p.strip() for p in code.split("/")]
    if len(parts) > 1 and all(len(p) >= _MIN_ALTERNATIVE for p in parts):
        return parts
    return [code]


def search_url(text: str) -> str:
    return f"{BASE_URL}/catalog?search={quote(text)}"


def _listing_groups(html: str) -> dict[str, Any]:
    match = _NEXT_DATA.search(html)
    if not match:
        raise ValueError("на странице нет данных __NEXT_DATA__ (изменилась вёрстка Регарда?)")
    state = json.loads(match.group(1)).get("props", {}).get("initialState", {})
    return (state.get("listing") or {}).get("data") or {}


def found_nothing(html: str) -> bool:
    """The search answered "Ничего не найдено": every result group reports 0 records.
    (Seen live 2026-11-28: Regard no longer shows "similar" products for every miss.)"""
    try:
        groups = _listing_groups(html)
    except ValueError:
        return False
    counts = [(g or {}).get("recordsFiltered") for g in groups.values()]
    return bool(counts) and all(c == 0 for c in counts)


def products(html: str) -> list[dict[str, Any]]:
    """Product records of a listing / search page; ValueError when the page has no state."""
    groups = _listing_groups(html)
    found: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for group in groups.values():
        for page in ((group or {}).get("pages") or {}).values():
            for item in (page or {}).get("data") or []:
                if isinstance(item, dict) and item.get("id") not in seen:
                    seen.add(item.get("id"))
                    found.append(item)
    return found


class RegardParser(BaseParser):
    store = "regard"
    title = "Регард"
    needs_browser = False

    def start_urls(self) -> list[str]:
        """One search per catalogue component ("brand model"), stalest prices first."""
        return [search_url(search_query(c.brand, c.model)) for c in self.stale_components()]

    def empty_page_is_error(self, url: str) -> bool:
        # A search for a model the store does not sell is not a layout problem.
        return "search=" not in url

    def found_nothing(self, html: str, url: str) -> bool:
        return found_nothing(html)

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        """A product Regard lists without a price is archived (no longer sold). It is not a
        broken card: a catalogue part with a real Regard price saved earlier keeps that
        price and is shown as "нет в наличии" (a demo price is never turned into a real
        one); anything else is skipped."""
        if raw.price is not None:
            return super().normalize(raw)
        if not raw.condition_new:
            raise SkipOffer("товар не новый")
        match = self.normalizer.find_component(raw.mpn, raw.brand, raw.model, raw.title)
        if match is None:
            raise SkipOffer(f"товара нет в каталоге: {raw.title}")
        component_id, matched_by = match
        known = self.db.scalar(
            select(Offer).where(Offer.component_id == component_id, Offer.store == self.store)
        )
        if known is None or known.is_demo:
            raise SkipOffer("товара нет в наличии")
        return NormalizedOffer(
            store=self.store,
            url=known.url,
            component_id=component_id,
            price=known.price,
            in_stock=False,
            matched_by=matched_by,
        )

    def parse(self, html: str, url: str) -> list[RawOffer]:
        offers: list[RawOffer] = []
        for item in products(html):
            offer = self._offer(item)
            if offer:
                offers.append(offer)
        return offers

    def _offer(self, item: dict[str, Any]) -> RawOffer | None:
        title = " ".join(str(item.get("title") or "").split())
        product_id = item.get("id")
        if not title or not product_id:
            return None
        slug = item.get("seo_url") or ""
        price = item.get("price")
        if isinstance(price, bool) or not isinstance(price, int | float) or price <= 0:
            price = None  # an archived product: listed without a price (see normalize)
        in_stock = item.get("show_flag") == 1 and price is not None
        codes = vendor_codes(str(item.get("vendorcode") or ""))
        # The codes go into the title in brackets, like other stores print them: the
        # normalizer then matches any of them and refuses a model match to another part.
        coded_title = " ".join([title, *(f"[{c}]" for c in codes if " " not in c)])
        return RawOffer(
            store=self.store,
            url=f"{BASE_URL}/product/{product_id}/{slug}".rstrip("/"),
            title=coded_title,
            brand=(item.get("vendor") or None),
            mpn=codes[0] if codes else None,
            price=price,
            in_stock=in_stock,
            # Markdown ("уценка") and used items are listed as separate products with such titles.
            condition_new=not _USED.search(title),
        )
