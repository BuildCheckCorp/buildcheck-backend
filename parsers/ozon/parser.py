"""Ozon (ozon.ru) search parser.

Ozon is a marketplace: the same product is sold by many sellers, new and used.
Only offers that are NEW, IN STOCK and sold by a seller from `trusted_sellers`
are accepted; everything else is skipped.

The parser searches Ozon for each catalogue component by its part number. A
results page embeds its data as JSON in the `data-state` attribute of
`div[id^="state-searchResultsV2"]`:

    {"items": [{"action": {"link": "/product/...-123/"},
                "mainState": [{"atom": {"type": "textAtom", "textAtom": {"text": "<title>"}}},
                              {"atom": {"type": "priceV2", "priceV2": {"price": [{"text": "18 350 ₽"}]}}},
                              {"atom": {"type": "labelList",
                                        "labelList": {"items": [{"title": "<seller / badge>"}]}}}],
                "multiButton": {...}  # present when the item can be added to the cart
               }]}

The seller is taken from the item's `seller`/`sellerName` field or from a label
starting with "Продавец". Items without a recognisable seller are skipped,
because the trusted-seller rule could not be verified for them.

The site answers 403 with an anti-bot page to automated clients; the parser
does not try to get around it - the run is recorded as failed and the last
saved prices stay in place.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup
from sqlalchemy import select

from app.models import Offer, TrustedSeller
from app.services.prices import normalize_seller
from parsers.base import BaseParser
from parsers.normalizer import NormalizedOffer, RawOffer, SkipOffer

BASE_URL = "https://www.ozon.ru"
_USED_MARKERS = ("уцен", "б/у", "бывш", "восстановлен", "refurb", "витринный")
_UNAVAILABLE_MARKERS = ("нет в наличии", "закончился", "недоступен")


def _walk(node: Any):
    """Yield every dict inside a nested JSON structure."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


class OzonParser(BaseParser):
    store = "ozon"
    title = "Ozon"
    needs_browser = True
    wait_selector = 'div[id^="state-searchResultsV2"]'

    def start_urls(self) -> list[str]:
        """Search pages for catalogue components, least recently updated first."""
        return [f"{BASE_URL}/search/?text={quote(c.mpn)}" for c in self.stale_components()]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        soup = BeautifulSoup(html, "lxml")
        offers: list[RawOffer] = []
        for node in soup.select('div[id^="state-searchResultsV2"]'):
            try:
                state = json.loads(node.get("data-state") or "{}")
            except json.JSONDecodeError:
                continue
            for item in state.get("items") or []:
                offer = self._parse_item(item)
                if offer:
                    offers.append(offer)
        return offers

    def _parse_item(self, item: dict[str, Any]) -> RawOffer | None:
        link = (item.get("action") or {}).get("link")
        if not link:
            return None
        title = price = None
        labels: list[str] = []
        for node in _walk(item.get("mainState") or []):
            if "textAtom" in node and title is None:
                title = (node["textAtom"] or {}).get("text")
            if "priceV2" in node and price is None:
                prices = (node["priceV2"] or {}).get("price") or []
                price = prices[0].get("text") if prices else None
            if "labelList" in node:
                labels += [str(i.get("title", "")) for i in (node["labelList"] or {}).get("items") or []]
        if not title:
            return None
        seller = item.get("sellerName") or (item.get("seller") or {}).get("name")
        for label in labels:
            if seller is None and label.lower().startswith("продавец"):
                seller = label.split(":", 1)[-1].replace("Продавец", "").strip()
        text = " ".join([title, *labels]).lower()
        return RawOffer(
            store=self.store,
            url=urljoin(BASE_URL, link.split("?")[0]),
            title=" ".join(title.split()),
            price=price,
            in_stock=bool(item.get("multiButton")) and not any(m in text for m in _UNAVAILABLE_MARKERS),
            seller=seller,
            condition_new=not any(marker in text for marker in _USED_MARKERS),
        )

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        if not raw.condition_new:
            raise SkipOffer("товар не новый")
        if normalize_seller(raw.seller) not in self._trusted_sellers():
            raise SkipOffer(f"продавец не входит в список доверенных: {raw.seller or 'не указан'}")
        offer = super().normalize(raw)
        if not offer.in_stock:
            # New out-of-stock offers are not collected, but an offer saved earlier
            # must not keep advertising a price that can no longer be bought.
            known = self.db.scalar(
                select(Offer.id).where(Offer.component_id == offer.component_id, Offer.store == self.store)
            )
            if known is None:
                raise SkipOffer("товара нет в наличии")
        return offer

    def _trusted_sellers(self) -> set[str]:
        if not hasattr(self, "_trusted"):
            self._trusted = set(self.db.scalars(select(TrustedSeller.name_normalized)))
        return self._trusted
