"""DNS (dns-shop.ru) listing parser.

Catalogue pages are rendered by JavaScript, so the page is opened in headless
Chromium. A product card is `div.catalog-product` with:
  - `a.catalog-product__name` - link and title, e.g.
    "Процессор AMD Ryzen 5 7600X OEM [AM5, 6 x 4.7 ГГц, L2 - 6 МБ, ...]";
  - `.product-buy__price` - current price (filled in by a script after load);
  - `.order-avail-wrap` - availability text ("В наличии: в 12 магазинах" /
    "Товара нет в наличии").
DNS does not print the manufacturer part number in listings, so products are
matched by brand + model.

The site is protected by an anti-bot service that answers 401/403 to automated
clients; the parser does not try to get around it - the run is recorded as
failed and the last saved prices stay in place.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from parsers.base import BaseParser
from parsers.normalizer import RawOffer

BASE_URL = "https://www.dns-shop.ru"

CATEGORY_PATHS = [
    "/catalog/17a899cd16404e77/processory/",
    "/catalog/17a89a0416404e77/materinskie-platy/",
    "/catalog/17a89a3916404e77/operativnaya-pamyat-dimm/",
    "/catalog/17a89aab16404e77/videokarty/",
    "/catalog/17a89c2216404e77/bloki-pitaniya/",
    "/catalog/17a89c5616404e77/korpusa/",
    "/catalog/17a9cc2d16404e77/kulery-dlya-processorov/",
    "/catalog/8a9ddfba20724e77/ssd-nakopiteli/",
]

_SPECS_IN_BRACKETS = re.compile(r"\s*\[[^\[\]]*\]\s*$")
_UNAVAILABLE = ("нет в наличии", "товара нет", "снят с продажи", "ожидается")


def clean_title(title: str) -> str:
    """Drop the trailing '[spec, spec, ...]' block DNS appends to product names."""
    return _SPECS_IN_BRACKETS.sub("", " ".join(title.split()))


class DnsParser(BaseParser):
    store = "dns"
    title = "DNS"
    needs_browser = True
    wait_selector = "div.catalog-product .product-buy__price"
    pages_per_category = 2

    def start_urls(self) -> list[str]:
        return [BASE_URL + path for path in CATEGORY_PATHS]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        soup = BeautifulSoup(html, "lxml")
        offers: list[RawOffer] = []
        for card in soup.select("div.catalog-product"):
            offer = self._parse_card(card)
            if offer:
                offers.append(offer)
        return offers

    def _parse_card(self, card: Tag) -> RawOffer | None:
        link = card.select_one("a.catalog-product__name")
        if not link or not link.get("href"):
            return None
        price_node = card.select_one(".product-buy__price")
        price_text = None
        if price_node:
            # the node may also contain the crossed-out previous price
            for old in price_node.select(".product-buy__prev"):
                old.extract()
            price_text = price_node.get_text(" ", strip=True)
        availability = (card.select_one(".order-avail-wrap") or card).get_text(" ", strip=True).lower()
        in_stock = price_text is not None and not any(marker in availability for marker in _UNAVAILABLE)
        return RawOffer(
            store=self.store,
            url=urljoin(BASE_URL, link["href"]),
            title=clean_title(link.get_text(" ", strip=True)),
            price=price_text,
            in_stock=in_stock,
        )

    def next_page_url(self, html: str, url: str) -> str | None:
        current = int(m.group(1)) if (m := re.search(r"[?&]p=(\d+)", url)) else 1
        if current >= self.pages_per_category:
            return None
        soup = BeautifulSoup(html, "lxml")
        if not soup.select_one(f'a.pagination-widget__page-link[href*="p={current + 1}"]'):
            return None
        return f"{url.split('?')[0]}?p={current + 1}"
