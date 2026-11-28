"""DNS (dns-shop.ru) parser.

One search per catalogue component ("brand model"), stalest prices first: the site
redirects /search/?q= to the matching category filtered by the query, with the usual
product cards. Category listings hold only a few catalogue models on their first
pages. robots.txt of DNS disallows /search/, so with PARSER_RESPECT_ROBOTS=true the
parser walks the category listings instead.

Card parsing lives in parsers/dns/listing.py (shared with the host-side
collector, scripts/dns_collect.py).

The site answers 401 with an anti-bot challenge; Obscura with the playwright-stealth
evasions (parsers/stealth.py) passes it and the listing renders (the fetcher then
reports the page as 200). If the site still blocks, the run is recorded as failed and
the last saved prices stay in place; then prices are collected on the owner's computer
with scripts/dns_collect.py and loaded through the price import (parsers/feed.py).
"""

from __future__ import annotations

from sqlalchemy import select

from app.models import Offer
from parsers.base import BaseParser
from parsers.dns.listing import (
    BASE_URL,
    CARD_SELECTOR,
    CATEGORY_PATHS,
    PRODUCT_BUY_SELECTOR,
    clean_title,
    page_number,
    page_url,
    parse_cards,
    parse_product_page,
    search_url,
)
from parsers.normalizer import NormalizationError, NormalizedOffer, RawOffer, SkipOffer, search_query

__all__ = ["DnsParser", "clean_title"]

READY_CONDITION = (
    f"[...document.querySelectorAll({CARD_SELECTOR!r})].every("
    "c => c.querySelector('.product-buy__price, .product-buy__price-wrap_not-avail'))"
)


class DnsParser(BaseParser):
    store = "dns"
    title = "DNS"
    needs_browser = True
    # A listing card's price, or the product page a single-result search redirects to.
    wait_selector = (
        f"{CARD_SELECTOR} .product-buy__price, {PRODUCT_BUY_SELECTOR} .product-buy__price,"
        f" {PRODUCT_BUY_SELECTOR} .product-buy__price-wrap_not-avail"
    )
    # Cards appended while the listing is scrolled get their price a moment later:
    # the page is complete when every card shows a price or "Нет в наличии".
    ready_condition = READY_CONDITION
    pages_per_category = 2

    def start_urls(self) -> list[str]:
        if self.settings.parser_respect_robots:
            return self.category_urls()
        return self.search_urls(lambda c: search_url(search_query(c.brand, c.model)))

    def category_urls(self) -> list[str]:
        return [BASE_URL + path for path in CATEGORY_PATHS]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        cards = parse_cards(html)
        if not cards:
            # A search with exactly one result opens that product's page instead of a listing.
            product = parse_product_page(html)
            cards = [product] if product else []
        offers = []
        for card in cards:
            if card.sold_out:
                self._sold_out_urls.add(card.url)
            offers.append(
                RawOffer(
                    store=self.store, url=card.url, title=card.title, price=card.price, in_stock=card.in_stock
                )
            )
        return offers

    @property
    def _sold_out_urls(self) -> set[str]:
        if not hasattr(self, "_sold_out"):
            self._sold_out: set[str] = set()
        return self._sold_out

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        """A card DNS shows as "Нет в наличии" has no price. It is not a broken card:
        a catalogue part with a real DNS price saved earlier keeps that price and is
        marked out of stock (a demo price is never turned into a real one); anything
        else is skipped.

        A card without a price that is not "Нет в наличии" is still loading: DNS appends
        the next page's cards while the listing is scrolled and fills their prices a moment
        later. Such a card of a product outside the catalogue is skipped like any other
        one; for a catalogue part the journal says the price did not load."""
        sold_out = raw.url in self._sold_out_urls
        if not sold_out and raw.price not in (None, ""):
            return super().normalize(raw)
        match = self.normalizer.find_component(raw.mpn, raw.brand, raw.model, raw.title)
        if match is None:
            raise SkipOffer(f"товара нет в каталоге: {raw.title}")
        if not sold_out:
            raise NormalizationError("DNS не успел показать цену (карточка ещё загружалась)")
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

    def next_page_url(self, html: str, url: str) -> str | None:
        if "/search/" in url:
            return None  # the first page of a search holds the model if DNS sells it
        current = page_number(url)
        if current >= self.pages_per_category or not parse_cards(html):
            return None
        return page_url(url, current + 1)
