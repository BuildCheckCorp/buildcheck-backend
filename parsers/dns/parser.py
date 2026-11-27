"""DNS (dns-shop.ru) listing parser.

Card parsing lives in parsers/dns/listing.py (shared with the host-side
collector, scripts/dns_collect.py).

The site answers 401/403 to headless browsers from the server; the parser does
not try to get around it - the run is recorded as failed and the last saved
prices stay in place. Real DNS prices are collected on the owner's computer with
scripts/dns_collect.py (a visible, ordinary browser window) and loaded through
the price import (parsers/feed.py).
"""

from __future__ import annotations

from parsers.base import BaseParser
from parsers.dns.listing import (
    BASE_URL,
    CARD_SELECTOR,
    CATEGORY_PATHS,
    clean_title,
    page_number,
    page_url,
    parse_cards,
)
from parsers.normalizer import RawOffer

__all__ = ["DnsParser", "clean_title"]


class DnsParser(BaseParser):
    store = "dns"
    title = "DNS"
    needs_browser = True
    wait_selector = f"{CARD_SELECTOR} .product-buy__price"
    pages_per_category = 2

    def start_urls(self) -> list[str]:
        return [BASE_URL + path for path in CATEGORY_PATHS]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        return [
            RawOffer(
                store=self.store, url=card.url, title=card.title, price=card.price, in_stock=card.in_stock
            )
            for card in parse_cards(html)
        ]

    def next_page_url(self, html: str, url: str) -> str | None:
        current = page_number(url)
        if current >= self.pages_per_category or not parse_cards(html):
            return None
        return page_url(url, current + 1)
