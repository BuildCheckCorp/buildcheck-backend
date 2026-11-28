"""DNS catalogue page -> product cards. Pure HTML parsing: no database, no network.

Kept free of SQLAlchemy and app settings so that the host-side collector
(scripts/dns_collect.py) can use it with only beautifulsoup4 and lxml installed.

Markup checked against a real page on 2026-11-27 (processor category):
  div.catalog-product[data-code][data-avail-status]
    a.catalog-product__name           - link; text is the title, then
      span.catalog-product__short-specs  "[AM4, 8-ядерный, ...]"
    .product-buy__price               - "14 999 ₽" (may contain .product-buy__prev, the old price)
    .order-avail-wrap                 - "В наличии в 19 магазинах" / "При заказе 30 ноября"
DNS does not print the manufacturer part number in listings, so products are
matched by brand + model taken from the title.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup, Tag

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

CARD_SELECTOR = "div.catalog-product"
# The buy block of a product page (see parse_product_page).
PRODUCT_BUY_SELECTOR = ".product-card-top__buy"

_SPECS_IN_BRACKETS = re.compile(r"\s*\[[^\[\]]*\]\s*$")
# The crossed-out old price inside .product-buy__price: .product-buy__prev in listings,
# span.product-buy__price-max ("9 099 ₽ <span>11 999</span>") on product pages (2026-11-28).
_OLD_PRICE = ".product-buy__prev, .product-buy__price-max"
_UNAVAILABLE = ("нет в наличии", "товара нет", "снят с продажи", "ожидается")
_PAGE_PARAM = re.compile(r"[?&]p=(\d+)")
_BRACKET_GROUP = re.compile(r"\[([^\[\]]+)\]")


@dataclass
class DnsCard:
    url: str
    title: str
    price: str | None
    in_stock: bool
    code: str | None = None
    # DNS shows "Нет в наличии" instead of a price (the link then leads to the analogs page).
    sold_out: bool = False


def clean_title(title: str) -> str:
    """Drop the trailing '[spec, spec, ...]' block DNS appends to product names."""
    return _SPECS_IN_BRACKETS.sub("", " ".join(title.split()))


def parse_cards(html: str) -> list[DnsCard]:
    soup = BeautifulSoup(html, "lxml")
    return [card for node in soup.select(CARD_SELECTOR) if (card := _parse_card(node))]


def _parse_card(node: Tag) -> DnsCard | None:
    link = node.select_one("a.catalog-product__name")
    if not link or not link.get("href"):
        return None
    buy = node.select_one(".catalog-product__buy")
    if buy is not None and not buy.get_text(strip=True) and not buy.find(True):
        # Cards appended by infinite scroll get an empty buy placeholder; their price
        # arrives a moment later. Such a card is the start of the next page (?p=N+1),
        # which is fetched on its own: skip it instead of reporting "no price".
        return None
    for specs in link.select(".catalog-product__short-specs"):
        specs.extract()
    price_text = None
    price_node = node.select_one(".product-buy__price")
    if price_node:
        for old in price_node.select(_OLD_PRICE):
            old.extract()
        price_text = price_node.get_text(" ", strip=True) or None
    availability = (node.select_one(".order-avail-wrap") or node).get_text(" ", strip=True).lower()
    in_stock = price_text is not None and not any(marker in availability for marker in _UNAVAILABLE)
    sold_out = price_node is None and node.select_one(".product-buy__price-wrap_not-avail") is not None
    # DNS names end with "[part number]" before the spec list ("Samsung 990 PRO [MZ-V9P1T0BW]
    # [PCIe 4.0 x4, ...]", the spec list sits in .catalog-product__short-specs). clean_title()
    # drops a trailing bracket, so the first bracket without commas (the part number, or the
    # full model name "[GeForce RTX 4060 VENTUS 2X WHITE 8G OC]") is put back: it is what
    # tells "990 PRO 1TB" from "990 PRO 2TB" and a model from its variants.
    name = link.get_text(" ", strip=True)
    title = clean_title(name)
    model_ref = next((g.strip() for g in _BRACKET_GROUP.findall(name) if g.strip() and "," not in g), None)
    if model_ref and f"[{model_ref}]" not in title:
        title = f"{title} [{model_ref}]"
    return DnsCard(
        url=urljoin(BASE_URL, link["href"]),
        title=title,
        price=price_text,
        in_stock=in_stock,
        code=node.get("data-code") or None,
        sold_out=sold_out,
    )


def parse_product_page(html: str) -> DnsCard | None:
    """The product page itself: a search with a single result redirects there.

    Markup checked on 167 real pages on 2026-11-28:
      link[rel=canonical]                    - the product URL
      h1.product-card-top__title             - "512 ГБ 2.5" SATA накопитель Apacer AS350X [AP512GAS350XR-1]"
      .product-card-top__buy
        .product-buy__price                  - "7 099 ₽"
        .product-buy__price-wrap_not-avail   - "Продажи прекращены" (instead of the price)
        .order-avail-wrap                    - "В наличии в 4 магазинах"
      .product-card-top__code                - "Код товара: 4857821"
    """
    soup = BeautifulSoup(html, "lxml")
    heading = soup.select_one("h1.product-card-top__title")
    canonical = soup.select_one("link[rel=canonical]")
    buy = soup.select_one(PRODUCT_BUY_SELECTOR)
    if (
        heading is None
        or buy is None
        or canonical is None
        or "/product/" not in (canonical.get("href") or "")
    ):
        return None
    price_text = None
    price_node = buy.select_one(".product-buy__price")
    if price_node:
        for old in price_node.select(_OLD_PRICE):
            old.extract()
        price_text = price_node.get_text(" ", strip=True) or None
    availability = (buy.select_one(".order-avail-wrap") or buy).get_text(" ", strip=True).lower()
    in_stock = price_text is not None and not any(marker in availability for marker in _UNAVAILABLE)
    sold_out = price_node is None and buy.select_one(".product-buy__price-wrap_not-avail") is not None
    name = heading.get_text(" ", strip=True)
    title = clean_title(name)
    model_ref = next((g.strip() for g in _BRACKET_GROUP.findall(name) if g.strip() and "," not in g), None)
    if model_ref and f"[{model_ref}]" not in title:
        title = f"{title} [{model_ref}]"
    code_node = soup.select_one(".product-card-top__code")
    code = re.sub(r"\D", "", code_node.get_text()) if code_node else ""
    return DnsCard(
        url=urljoin(BASE_URL, canonical["href"]),
        title=title,
        price=price_text,
        in_stock=in_stock,
        code=code or None,
        sold_out=sold_out,
    )


def characteristics_url(product_url: str) -> str:
    """/product/<code>/<slug>/ -> /product/characteristics/<code>/<slug>/ (the full list)."""
    path = product_url.split("?")[0].removeprefix(BASE_URL)
    if not path.startswith("/product/") or path.startswith("/product/characteristics/"):
        return urljoin(BASE_URL, path)
    return f"{BASE_URL}/product/characteristics/{path.removeprefix('/product/')}"


def search_url(text: str) -> str:
    """DNS search; the site redirects it to the matching category filtered by `q`."""
    return f"{BASE_URL}/search/?q={quote(text)}"


def page_url(url: str, number: int) -> str:
    """Listing page N.

    DNS pages its listings with `?p=N` (its own pagination links); `?page=N` is
    ignored and returns page 1 again (checked 2026-11-28 on the GPU listing).
    """
    base = url.split("?")[0]
    return base if number <= 1 else f"{base}?p={number}"


def page_number(url: str) -> int:
    return int(m.group(1)) if (m := _PAGE_PARAM.search(url)) else 1
