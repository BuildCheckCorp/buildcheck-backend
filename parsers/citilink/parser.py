"""Citilink (citilink.ru) listing parser.

Listing pages are server-rendered product grids. A product card is the element
with data-meta-name="SnippetProductVerticalLayout"; its link carries a `title`
of the form "Процессор AMD Ryzen 5 5600, ... OEM [100-000000927]" (the vendor
code in square brackets on category pages, after " / " on search pages).
"""

from __future__ import annotations

import re
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup, Tag

from parsers.base import BaseParser
from parsers.normalizer import RawOffer

BASE_URL = "https://www.citilink.ru"

CATEGORY_PATHS = [
    "/catalog/processory/",
    "/catalog/materinskie-platy/",
    "/catalog/moduli-pamyati/",
    "/catalog/videokarty/",
    "/catalog/bloki-pitaniya/",
    "/catalog/korpusa/",
    "/catalog/sistemy-ohlazhdeniya-processora/",
    "/catalog/ssd-nakopiteli/",
    "/catalog/zhestkie-diski/",
]

_CODE_IN_BRACKETS = re.compile(r"\[([^\[\]]{3,60})\]\s*$")
_CODE_AFTER_SLASH = re.compile(r"\s/\s([^/]{3,60})$")


def split_title(title: str) -> tuple[str, str | None]:
    """'Name ... [CODE]' or 'Name ... / CODE' -> (name, code)."""
    title = " ".join(title.split())
    for pattern in (_CODE_IN_BRACKETS, _CODE_AFTER_SLASH):
        match = pattern.search(title)
        if match:
            return title[: match.start()].strip(" ,"), match.group(1).strip()
    return title, None


def search_url(text: str) -> str:
    return f"{BASE_URL}/search/?text={quote(text)}"


_PACKAGING = re.compile(r"\b(box|oem|tray|ret|retail|wof)\b", re.IGNORECASE)


def search_query(brand: str, model: str) -> str:
    """Text to type into the store search: words that narrow the result the wrong
    way (packaging, years and standards in brackets) are left out. The match
    itself still checks the full model, packaging included."""
    text = re.sub(r"\([^)]*\)", " ", f"{brand} {model}")
    text = _PACKAGING.sub(" ", text)
    return " ".join(text.split())


class CitilinkParser(BaseParser):
    store = "citilink"
    title = "Ситилинк"
    needs_browser = True
    wait_selector = '[data-meta-name="SnippetProductVerticalLayout"]'
    pages_per_category = 2

    def start_urls(self) -> list[str]:
        """One search per catalogue component ("brand model"), stalest prices first.

        Searching is far more precise than walking category listings, where the
        catalogue's models are scattered over dozens of pages.
        """
        return [search_url(search_query(c.brand, c.model)) for c in self.stale_components()]

    def category_urls(self) -> list[str]:
        """Category listings (same card markup); useful for discovering new products."""
        return [BASE_URL + path for path in CATEGORY_PATHS]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        soup = BeautifulSoup(html, "lxml")
        offers: list[RawOffer] = []
        for card in soup.find_all(attrs={"data-meta-name": "SnippetProductVerticalLayout"}):
            offer = self._parse_card(card)
            if offer:
                offers.append(offer)
        return offers

    def _parse_card(self, card: Tag) -> RawOffer | None:
        link = card.find("a", href=re.compile(r"^/product/"))
        if not link:
            return None
        name, code = split_title(link.get("title") or link.get_text(" ", strip=True))
        if not name:
            return None  # placeholder card (advertising slot, skeleton)
        price_node = card.find(attrs={"data-meta-name": "Snippet__price"})
        price_text = price_node.get_text(" ", strip=True) if price_node else None
        buttons = " ".join(b.get_text(" ", strip=True).lower() for b in card.find_all("button"))
        return RawOffer(
            store=self.store,
            url=urljoin(BASE_URL, link["href"]),
            title=name,
            mpn=code,
            price=price_text,
            in_stock="в корзину" in buttons and price_text is not None,
        )

    def next_page_url(self, html: str, url: str) -> str | None:
        if "/search/" in url:
            return None  # the first results page is enough for an exact model query
        current = int(m.group(1)) if (m := re.search(r"[?&]p=(\d+)", url)) else 1
        if current >= self.pages_per_category:
            return None
        soup = BeautifulSoup(html, "lxml")
        pagination = soup.find(attrs={"data-meta-name": "Pagination"})
        if not pagination or not pagination.find("a", href=re.compile(rf"[?&]p={current + 1}\b")):
            return None
        return f"{url.split('?')[0]}?p={current + 1}"
