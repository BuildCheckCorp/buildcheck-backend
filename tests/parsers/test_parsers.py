"""Parser tests on saved HTML fixtures - no network access.

Fixtures (tests/fixtures):
- citilink/category_processory.html - REAL page, reduced to the product grid;
- regard/search_*.html - REAL search pages (27.11), reduced to the __NEXT_DATA__
  listing state (images, badges and descriptions removed);
- dns/blocked_403.html - REAL anti-bot response;
- dns/catalog_processory.html - SYNTHETIC (DNS blocks automated clients, so a real
  listing page could not be saved).
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import Offer, ParserError, ParserRun
from parsers.base import BaseParser, ParserBlocked
from parsers.citilink.parser import CitilinkParser, split_title
from parsers.dns.listing import parse_product_page, search_url
from parsers.dns.parser import DnsParser, clean_title
from parsers.http import Fetcher, FetchError, FetchResult, RobotsDisallowed
from parsers.normalizer import (
    NormalizationError,
    Normalizer,
    RawOffer,
    SkipOffer,
    model_key,
    normalize_mpn,
    parse_price,
    search_query,
)
from parsers.regard.parser import RegardParser, vendor_codes
from parsers.registry import PARSERS, get_parser
from parsers.scheduler import ParserScheduler

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeFetcher:
    """Serves prepared pages instead of the network and records what was requested."""

    def __init__(
        self,
        pages: dict[str, FetchResult | Exception] | None = None,
        default: FetchResult | Exception | None = None,
    ):
        self.pages = pages or {}
        self.default = default
        self.requested: list[str] = []
        self.closed = False

    def get(
        self,
        url: str,
        browser: bool = False,
        wait_selector: str | None = None,
        ready_condition: str | None = None,
    ) -> FetchResult:
        self.requested.append(url)
        self.ready_condition = ready_condition
        result = self.pages.get(url, self.default)
        if result is None:
            raise FetchError("HTTP 404")
        if isinstance(result, Exception):
            raise result
        return result

    def close(self) -> None:
        self.closed = True


def page(html: str, status: int = 200, url: str = "https://example.test/") -> FetchResult:
    return FetchResult(url=url, status=status, html=html)


# ---------- normalizer ----------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("100-100000593WOF", "100100000593WOF"),
        (" bx8071514600kf ", "BX8071514600KF"),
        ("CMK32GX5M2B6000C30", "CMK32GX5M2B6000C30"),
        ("MZ-V9P2T0BW", "MZV9P2T0BW"),
        ("RTX 4060 VENTUS 2X/8G_OC", "RTX4060VENTUS2X8GOC"),
        (None, ""),
    ],
)
def test_normalize_mpn(raw, expected) -> None:
    assert normalize_mpn(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("18 999 ₽", "18999.00"),
        ("18\xa0999 ₽", "18999.00"),
        ("от 6990 ₽", "6990.00"),
        ("18999,50", "18999.50"),
        ("18,999", "18999.00"),
        ("1,234,567.89", "1234567.89"),
        (18999, "18999.00"),
        (18999.5, "18999.50"),
        ("", None),
        ("Нет в наличии", None),
        (None, None),
        (0, None),
        (-5, None),
        (True, None),
    ],
)
def test_parse_price(raw, expected) -> None:
    assert parse_price(raw) == (Decimal(expected) if expected else None)


def test_model_key_ignores_store_noise() -> None:
    assert model_key("AMD", "Ryzen 5 7600X") == "amd ryzen 5 7600x"
    assert model_key(None, "Процессор AMD Ryzen 5 7600X OEM") == "amd ryzen 5 7600x"
    assert model_key("MSI", "MSI MAG B650 TOMAHAWK WIFI") == "msi mag b650 tomahawk wifi"


def test_normalizer_matches_by_mpn_first(db, make_component) -> None:
    cpu = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF")
    other = make_component("cpu", brand="AMD", model="Ryzen 7 9800X3D", mpn="100-100001084WOF")
    normalizer = Normalizer(db)
    assert normalizer.find_component("100 100000593 wof", None, None) == (cpu.id, "mpn")
    # the MPN wins even when the title looks like another product
    assert normalizer.find_component("100-100000593WOF", "AMD", "Ryzen 7 9800X3D") == (cpu.id, "mpn")
    # MPN inside the store title
    assert normalizer.find_component(None, None, None, "Процессор AMD (100-100001084WOF) BOX") == (
        other.id,
        "mpn",
    )


def test_intel_order_code_matches_the_catalogue_mpn_with_s_spec(db, make_component) -> None:
    """DNS lists Intel CPUs as "<order code>-<S-spec>", Regard and Citilink by the order code."""
    k = make_component("cpu", brand="Intel", model="Core i7-12700K OEM", mpn="CM8071504553828-SRL4N")
    kf = make_component("cpu", brand="Intel", model="Core i7-12700KF OEM", mpn="CM8071504553829-SRL4P")
    normalizer = Normalizer(db)
    assert normalizer.find_component(
        "CM8071504553828", "Intel", None, "Intel Core i7 - 12700K OEM [CM8071504553828]"
    ) == (
        k.id,
        "mpn",
    )
    assert normalizer.find_component(None, None, None, "Intel Core i7 - 12700KF OEM [CM8071504553829]") == (
        kf.id,
        "mpn",
    )
    assert normalizer.find_component("CM8071504553828-SRL4N", None, None) == (k.id, "mpn")
    # the BOX version has its own code: not the OEM part
    assert (
        normalizer.find_component("BX8071512700K", None, None, "Intel Core i7 - 12700K BOX [BX8071512700K]")
        is None
    )


def test_store_titles_in_russian_match_the_catalogue(db, make_component) -> None:
    """Titles seen on DNS product pages (2026-11-28) against catalogue entries from the import."""
    case_black = make_component(
        "case", brand="ARDOR GAMING", model="Crystal CM2 Black", mpn="Crystal CM2 Black"
    )
    case_white = make_component(
        "case", brand="ARDOR GAMING", model="Crystal CM2 White", mpn="Crystal CM2 White"
    )
    ssd = make_component("storage", brand="DEXP", model="R100 128GB", mpn="R100 128GB")
    argb = make_component(
        "cooler", brand="ID-COOLING", model="SE-224-XTS ARGB Black", mpn="SE-224-XTS ARGB Black"
    )
    plain = make_component("cooler", brand="ID-COOLING", model="SE-224-XTS Black", mpn="SE-224-XTS")
    normalizer = Normalizer(db)
    find = lambda title: normalizer.find_component(None, None, None, title)  # noqa: E731
    assert find("Корпус ARDOR GAMING Crystal CM2 черный") == (case_black.id, "model")
    assert find("Корпус ARDOR GAMING Crystal CM2 белый") == (case_white.id, "model")
    assert find('128 ГБ 2.5" SATA накопитель DEXP R100') == (ssd.id, "model")
    assert find("Кулер для процессора ID-COOLING SE-224-XTS ARGB черный")[0] == argb.id
    assert find("Кулер для процессора ID-COOLING SE-224-XTS черный")[0] == plain.id


def test_normalizer_falls_back_to_brand_and_model(db, make_component) -> None:
    cpu = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF")
    gpu = make_component(
        "gpu", brand="MSI", model="GeForce RTX 4060 VENTUS 2X BLACK 8G OC", mpn="912-V516-012"
    )
    normalizer = Normalizer(db)
    assert normalizer.find_component("UNKNOWN-CODE", "AMD", "Ryzen 5 7600X") == (cpu.id, "model")
    assert normalizer.find_component(None, None, None, "Процессор AMD Ryzen 5 7600X OEM") == (cpu.id, "model")
    # every catalogue token is present in a longer store title
    assert normalizer.find_component(
        None, None, None, "Видеокарта MSI GeForce RTX 4060 VENTUS 2X BLACK 8G OC, 8ГБ GDDR6, Ret"
    ) == (gpu.id, "model")
    assert normalizer.find_component(None, "AMD", "Ryzen 5 7600") is None
    assert normalizer.find_component(None, None, None, "") is None


def test_normalizer_rejects_other_variant(db, make_component) -> None:
    """'RTX 4060 Ti ...' must not be attached to the plain 'RTX 4060' card."""
    make_component("gpu", brand="Palit", model="GeForce RTX 4060 Dual", mpn="NE64060019P1-1070D")
    normalizer = Normalizer(db)
    assert (
        normalizer.find_component(None, None, None, "Видеокарта Palit GeForce RTX 4060 Ti Dual 8ГБ") is None
    )
    assert (
        normalizer.find_component(None, None, None, "Видеокарта Palit GeForce RTX 4060 Dual 8ГБ") is not None
    )


def test_normalize_offer_errors(db, make_component) -> None:
    make_component("cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF")
    normalizer = Normalizer(db)
    good = RawOffer(
        store="dns", url="https://www.dns-shop.ru/product/x/", mpn="100-100000593WOF", price="18 999 ₽"
    )
    offer = normalizer.normalize(good)
    assert offer.price == Decimal("18999.00") and offer.matched_by == "mpn" and offer.in_stock is True
    with pytest.raises(NormalizationError):
        normalizer.normalize(RawOffer(store="dns", url=good.url, mpn=good.mpn, price="уточняйте"))
    with pytest.raises(NormalizationError):
        normalizer.normalize(RawOffer(store="dns", url="", mpn=good.mpn, price=100))
    with pytest.raises(SkipOffer):
        normalizer.normalize(RawOffer(store="dns", url=good.url, mpn="NOT-IN-CATALOGUE", price=100))


# ---------- Citilink (real fixture) ----------


def test_citilink_split_title() -> None:
    assert split_title("Процессор AMD Ryzen 5 5600, 3.5ГГц,  6 ядер,  AM4,  OEM [100-000000927]") == (
        "Процессор AMD Ryzen 5 5600, 3.5ГГц, 6 ядер, AM4, OEM",
        "100-000000927",
    )
    assert split_title("Картридж Epson C13T01D100, черный / C13T01D100") == (
        "Картридж Epson C13T01D100, черный",
        "C13T01D100",
    )
    assert split_title("Без кода") == ("Без кода", None)


def test_citilink_parse_real_page(db) -> None:
    offers = CitilinkParser(db, fetcher=FakeFetcher()).parse(
        fixture("citilink/category_processory.html"), "u"
    )
    assert len(offers) == 12
    for offer in offers:
        assert offer.store == "citilink"
        assert offer.url.startswith("https://www.citilink.ru/product/")
        assert offer.title and offer.mpn
        assert parse_price(offer.price) is not None and parse_price(offer.price) > 1000
    first = offers[0]
    assert first.title.startswith("Процессор AMD Ryzen 7 5700X")
    assert first.mpn == "100-000000926" and first.in_stock is True
    # the regular price is taken, not the lower "club" price shown next to it
    assert parse_price(first.price) == Decimal("14990.00")


def test_citilink_pagination(db) -> None:
    parser = CitilinkParser(db, fetcher=FakeFetcher())
    html = fixture("citilink/category_processory.html")
    base = "https://www.citilink.ru/catalog/processory/"
    assert parser.next_page_url(html, base) == base + "?p=2"
    assert parser.next_page_url(html, base + "?p=2") is None  # pages_per_category = 2
    assert parser.next_page_url("<html></html>", base) is None
    assert parser.next_page_url(html, "https://www.citilink.ru/search/?text=x") is None
    assert base in parser.category_urls()


def test_citilink_searches_stale_components_first(db, make_component) -> None:
    from datetime import UTC, datetime, timedelta

    fresh = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", prices={"citilink": 100}, demo=True)
    demo = make_component("cpu", brand="Intel", model="Core i5-12400F", prices={"citilink": 100}, demo=True)
    none = make_component("gpu", brand="MSI", model="RTX 4060", prices={"dns": 100}, demo=True)
    old = make_component("ram", brand="Kingston", model="Fury Beast", prices={"citilink": 100}, demo=True)
    now = datetime.now(UTC)
    for component, age in ((fresh, 0), (old, 5)):
        offer = component.offers[0]
        offer.is_demo, offer.updated_at = False, now - timedelta(days=age)
    db.commit()

    urls = CitilinkParser(db, fetcher=FakeFetcher()).start_urls()
    assert urls == [
        "https://www.citilink.ru/search/?text=MSI%20RTX%204060",  # no Citilink price at all
        "https://www.citilink.ru/search/?text=Intel%20Core%20i5-12400F",  # demo price
        "https://www.citilink.ru/search/?text=Kingston%20Fury%20Beast",  # oldest real price
        "https://www.citilink.ru/search/?text=AMD%20Ryzen%205%207600X",
    ]
    assert none.id and demo.id


def test_citilink_run_saves_matched_offers(db, make_component) -> None:
    cpu = make_component(
        "cpu", brand="AMD", model="Ryzen 7 5700X", mpn="100-000000926", prices={"citilink": 99999}
    )
    by_model = make_component("cpu", brand="AMD", model="Ryzen 5 5600", mpn="100-100000927BOX", prices={})
    parser = CitilinkParser(
        db, fetcher=FakeFetcher(default=page(fixture("citilink/category_processory.html")))
    )
    run = parser.run()

    assert run.status == "success" and run.errors_count == 0
    assert run.started_at and run.finished_at and run.finished_at >= run.started_at
    db.expire_all()
    updated = db.scalar(select(Offer).where(Offer.component_id == cpu.id, Offer.store == "citilink"))
    assert updated.price == Decimal("14990.00") and updated.is_demo is False and updated.in_stock is True
    assert updated.url.startswith("https://www.citilink.ru/product/processor-amd-ryzen-7-5700x")
    created = db.scalar(select(Offer).where(Offer.component_id == by_model.id, Offer.store == "citilink"))
    assert created is not None and created.price == Decimal("10990.00")
    # one offer per component and store, however many pages list it
    assert len(db.scalars(select(Offer).where(Offer.store == "citilink")).all()) == 2
    assert parser.fetcher.closed


# ---------- DNS ----------


def test_dns_clean_title() -> None:
    assert (
        clean_title("Процессор AMD Ryzen 5 7600X OEM [AM5, 6 x 4.7 ГГц, TDP 105 Вт]")
        == "Процессор AMD Ryzen 5 7600X OEM"
    )
    assert clean_title("Без скобок") == "Без скобок"


def test_dns_parse_listing(db) -> None:
    offers = DnsParser(db, fetcher=FakeFetcher()).parse(fixture("dns/catalog_processory.html"), "u")
    assert [o.title for o in offers] == [
        "Процессор AMD Ryzen 5 7600X OEM",
        "Процессор AMD Ryzen 7 9800X3D OEM",
        "Процессор Intel Core i5-12400F OEM",
        "Процессор Intel Celeron G6900 OEM",
        "Процессор AMD Ryzen 5 5600 BOX",
    ]
    assert offers[0].url == "https://www.dns-shop.ru/product/a1b2c3d40001/processor-amd-ryzen-5-7600x-oem/"
    assert parse_price(offers[0].price) == Decimal("18999.00") and offers[0].in_stock is True
    # the crossed-out previous price is ignored
    assert parse_price(offers[1].price) == Decimal("46499.00")
    assert offers[2].in_stock is False
    assert parse_price(offers[4].price) is None


def test_dns_searches_each_component_unless_robots_are_respected(db, make_component) -> None:
    make_component("cpu", brand="AMD", model="Ryzen 7 9800X3D BOX", mpn="100-100001084WOF", prices={})
    urls = DnsParser(db, fetcher=FakeFetcher(), settings=Settings(parser_respect_robots=False)).start_urls()
    assert urls == ["https://www.dns-shop.ru/search/?q=AMD%20Ryzen%207%209800X3D"]
    # robots.txt of DNS disallows /search/: obeying it means walking the categories
    polite = DnsParser(db, fetcher=FakeFetcher(), settings=Settings(parser_respect_robots=True))
    assert polite.start_urls() == polite.category_urls() and "/catalog/" in polite.start_urls()[0]


def _dns_sold_out_card(slug: str, title: str) -> str:
    """Real markup of a DNS card shown as "Нет в наличии" (no price, analogs link)."""
    return (
        '<div class="catalog-product ui-button-widget">'
        f'<a class="catalog-product__name ui-link" href="/product/analog/ff02/{slug}/">'
        f"<span>{title}</span></a>"
        '<div class="product-buy product-buy_one-line catalog-product__buy">'
        '<div class="product-buy__price-wrap product-buy__price-wrap_not-avail">Нет в наличии</div>'
        "</div></div>"
    )


def test_dns_sold_out_card_marks_real_price_out_of_stock(db, make_component) -> None:
    real = make_component(
        "cpu", brand="AMD", model="Ryzen 5 5600GT BOX", mpn="100-100001488BOX", prices={"dns": 15000}
    )
    demo = make_component(
        "cpu",
        brand="AMD",
        model="Ryzen 5 5600X BOX",
        mpn="100-100000065BOX",
        prices={"dns": 13000},
        demo=True,
    )
    cards = [
        _dns_sold_out_card("processor-amd-ryzen-5-5600gt-box", "Процессор AMD Ryzen 5 5600GT BOX"),
        _dns_sold_out_card("processor-amd-ryzen-5-5600x-box", "Процессор AMD Ryzen 5 5600X BOX"),
    ]
    html = "<div>" + "".join(cards) + "</div>"
    run = DnsParser(db, fetcher=FakeFetcher(default=page(html))).run()

    assert run.errors_count == 0, "a sold-out card is not a broken card"
    db.expire_all()
    offers = {o.component_id: o for o in db.scalars(select(Offer).where(Offer.store == "dns"))}
    assert offers[real.id].in_stock is False and offers[real.id].price == Decimal("15000.00")
    # a demo price is left alone: it must not become a "real" out-of-stock price
    assert offers[demo.id].is_demo is True and offers[demo.id].in_stock is True


def test_citilink_search_with_only_sold_out_cards_is_a_definite_miss(db, make_component) -> None:
    """Seen 2026-11-28: the search for one board shows a single "Нет в наличии" card of
    another board, without a title or price. Not a throttled page: no second try."""
    board = make_component("motherboard", brand="MSI", model="MPG B650I EDGE WIFI", prices={})
    html = (
        '<div data-meta-name="SnippetProductVerticalLayout" data-meta-product-id="2120354">'
        '<div data-meta-name="BadgesWrapper"><span>Нет в наличии</span></div>'
        '<a href="/product/materinskaya-plata-msi-mpg-b850i-edge-ti-wifi-2120354/"><img alt=""></a>'
        "</div>"
    )
    parser = CitilinkParser(db, fetcher=FakeFetcher(default=page(html)))
    assert parser.parse(html, "https://www.citilink.ru/search/?text=x") == []
    assert parser.found_nothing(html, "https://www.citilink.ru/search/?text=x") is True
    assert (
        parser.found_nothing("<html><body></body></html>", "https://www.citilink.ru/search/?text=x") is False
    )

    run = parser.run()
    assert run.errors_count == 0
    assert parser.fetcher.requested.count(parser.fetcher.requested[0]) == 1  # not retried
    from app.models import StoreSearch

    assert db.get(StoreSearch, (board.id, "citilink")).found is False


def _dns_product_page(slug: str, name: str, buy: str) -> str:
    """Product page markup (2026-11-28): a DNS search with one result redirects there."""
    return (
        f'<html><head><link rel="canonical" href="https://www.dns-shop.ru/product/{slug}/"></head><body>'
        f'<h1 class="product-card-top__title" data-product-title="">{name}</h1>'
        '<div class="product-card-top__code">Код товара: 4857821</div>'
        f'<div class="product-card-top__buy">{buy}</div></body></html>'
    )


def test_dns_search_that_opened_the_product_page(db, make_component) -> None:
    ssd = make_component("storage", brand="Apacer", model="AS350X 512GB", mpn="AP512GAS350XR-1", prices={})
    psu = make_component(
        "psu", brand="be quiet!", model="Pure Power 12 M 850W", mpn="BN344", prices={"dns": 11000}
    )
    in_stock = _dns_product_page(
        "478b9f9d0183d763/512-gb-25-sata-nakopitel-apacer-as350x-ap512gas350xr-1",
        '512 ГБ 2.5" SATA накопитель Apacer AS350X [AP512GAS350XR-1]',
        '<div class="product-buy product-buy_one-line"><div class="product-buy__price-wrap">'
        '<div class="product-buy__price">7 099&nbsp;₽</div></div></div>'
        '<div class="order-avail-wrap order-avail-wrap_main">В наличии в 4 магазинах</div>',
    )
    stopped = _dns_product_page(
        "12a40662de7bed20/blok-pitania-be-quiet-pure-power-12-m-fm-bn344-cernyj",
        "Блок питания be quiet! PURE POWER 12 M FM [BN344] черный",
        '<div class="product-buy__price-wrap product-buy__price-wrap_not-avail">Продажи прекращены</div>',
    )
    card = parse_product_page(in_stock)
    assert card is not None and card.price == "7 099\xa0₽" and card.in_stock and card.code == "4857821"
    assert card.url.endswith("/512-gb-25-sata-nakopitel-apacer-as350x-ap512gas350xr-1/")
    assert parse_product_page(stopped).sold_out is True
    assert parse_product_page("<html><body><div class='catalog-product'></div></body></html>") is None
    # A discounted product page shows the old price in span.product-buy__price-max.
    discounted = _dns_product_page(
        "36202d76ea40ed20/512-gb-m2-nvme-nakopitel-apacer-as2280q4u-ap512gas2280q4u-1",
        "512 ГБ M.2 NVMe накопитель Apacer AS2280Q4U [AP512GAS2280Q4U-1]",
        '<div class="product-buy__price-wrap product-buy__price-wrap_interactive">'
        '<div class="product-buy__price product-buy__price_active">9 099&nbsp;₽'
        '<span class="product-buy__price-max">11 999</span></div></div>',
    )
    assert parse_product_page(discounted).price == "9 099\xa0₽"

    ssd_url, psu_url = (search_url(search_query(c.brand, c.model)) for c in (ssd, psu))
    fetcher = FakeFetcher({ssd_url: page(in_stock), psu_url: page(stopped)}, default=page("<html></html>"))
    run = DnsParser(db, fetcher=fetcher).run()
    assert run.errors_count == 0
    db.expire_all()
    offers = {o.component_id: o for o in db.scalars(select(Offer).where(Offer.store == "dns"))}
    assert offers[ssd.id].price == Decimal("7099.00") and offers[ssd.id].in_stock is True
    assert offers[ssd.id].url == card.url
    # "Продажи прекращены": the last real price stays, marked out of stock
    assert offers[psu.id].price == Decimal("11000.00") and offers[psu.id].in_stock is False


def _dns_card(slug: str, name: str, specs: str, price: str) -> str:
    """Real DNS card markup (2026-11-27): the part number is in the link text,
    the spec list in .catalog-product__short-specs."""
    return (
        '<div class="catalog-product ui-button-widget">'
        f'<a class="catalog-product__name ui-link ui-link_black" href="/product/ff03/{slug}/">'
        f'{name} <span class="catalog-product__short-specs">[{specs}]</span></a>'
        '<div class="product-buy product-buy_one-line catalog-product__buy">'
        f'<div class="product-buy__price-wrap"><div class="product-buy__price">{price}</div></div>'
        "</div></div>"
    )


def test_dns_keeps_part_number_from_the_name(db, make_component) -> None:
    """Seen live: the part number was cut off with the specs, so no SSD or GPU matched."""
    ssd = make_component("storage", brand="Samsung", model="990 PRO 1TB", mpn="MZ-V9P1T0BW")
    ventus = "GeForce RTX 4060 VENTUS 2X"
    gpu = make_component("gpu", brand="MSI", model=f"{ventus} BLACK 8G OC", mpn="RTX 4060 VENTUS 2X BLACK 8G")
    ssd_name = "1000 ГБ M.2 NVMe накопитель Samsung 990 PRO"
    ssd_specs = "PCIe 4.0 x4, чтение - 7450 Мбайт/сек, TBW - 600 ТБ"
    gpu_specs = "PCIe 4.0, GPU 1830 МГц, 8 ГБ GDDR6, 128 бит"
    cards = [
        _dns_card("ssd-1", f"{ssd_name} [MZ-V9P1T0BW]", ssd_specs, "25 999 ₽"),
        _dns_card("ssd-2", f"{ssd_name} [MZ-V9P1T0CW]", ssd_specs, "26 199 ₽"),
        _dns_card("gpu-1", f"Видеокарта MSI {ventus} BLACK OC [{ventus} BLACK 8G OC]", gpu_specs, "31 999 ₽"),
        _dns_card("gpu-2", f"Видеокарта MSI {ventus} WHITE OC [{ventus} WHITE 8G OC]", gpu_specs, "29 999 ₽"),
    ]
    parser = DnsParser(db, fetcher=FakeFetcher())
    offers = parser.parse("<div>" + "".join(cards) + "</div>", "u")
    assert offers[0].title == f"{ssd_name} [MZ-V9P1T0BW]"
    assert "PCIe" not in offers[0].title
    find = parser.normalizer.find_component
    matched = {o.url.split("/")[-2]: find(None, None, None, o.title) for o in offers}
    assert matched["ssd-1"] == (ssd.id, "mpn")
    assert matched["ssd-2"] is None, "MZ-V9P1T0CW is another product (with a heatsink)"
    assert matched["gpu-1"] == (gpu.id, "model")
    assert matched["gpu-2"] is None, "the WHITE card is not the BLACK one"


def test_dns_search_does_not_paginate(db) -> None:
    parser = DnsParser(db, fetcher=FakeFetcher())
    html = fixture("dns/catalog_processory.html")
    assert parser.next_page_url(html, "https://www.dns-shop.ru/search/?q=AMD") is None
    assert parser.next_page_url(html, "https://www.dns-shop.ru/catalog/x/processory/").endswith("?p=2")
    assert parser.next_page_url(html, "https://www.dns-shop.ru/catalog/x/processory/?p=2") is None  # 2 pages


def test_dns_skips_cards_still_loading_after_infinite_scroll(db) -> None:
    """Real markup: a card appended by scrolling has an empty buy placeholder until its
    price arrives. It belongs to the next page and must not be reported as priceless."""
    loading = (
        '<div class="catalog-product ui-button-widget">'
        '<a class="catalog-product__name ui-link" href="/product/ff01/blok-pitania-x/">'
        "<span>Блок питания X [550 Вт]</span></a>"
        '<span id="as-6X80bK" class="catalog-product__buy product-buy"></span></div>'
    )
    html = fixture("dns/catalog_processory.html").replace(
        '<div class="pagination-widget">', loading + '<div class="pagination-widget">'
    )
    offers = DnsParser(db, fetcher=FakeFetcher()).parse(html, "u")
    assert len(offers) == 5 and all("blok-pitania-x" not in o.url for o in offers)


def test_dns_card_whose_price_is_still_rendering(db, make_component) -> None:
    """Seen live (2026-11-28, 48 errors "не удалось разобрать цену: None"): the cards appended
    by scrolling were caught half-rendered, a buy block without the price. Those of products
    outside the catalogue are skipped silently; a catalogue part gets a clear journal entry."""
    model = "Vengeance LPX DDR4-3200 2x8GB CL16"
    known = make_component("ram", brand="Corsair", model=model, mpn="CMK16GX4M2B3200C16", prices={})

    def half_rendered(slug: str, title: str) -> str:
        return (
            '<div class="catalog-product ui-button-widget">'
            f'<a class="catalog-product__name ui-link" href="/product/ff04/{slug}/"><span>{title}</span></a>'
            '<div class="product-buy product-buy_one-line catalog-product__buy">'
            '<div class="product-buy__price-wrap"></div><button class="buy-btn">Купить</button>'
            "</div></div>"
        )

    ram = "Оперативная память"
    cards = [
        half_rendered("ram-other", f"{ram} Silicon Power XPOWER Zenith [SP016GXLZU320BDD]"),
        half_rendered("ram-known", f"{ram} Corsair Vengeance LPX [CMK16GX4M2B3200C16]"),
    ]
    run = DnsParser(db, fetcher=FakeFetcher(default=page("<div>" + "".join(cards) + "</div>"))).run()

    messages = list(db.scalars(select(ParserError.message).where(ParserError.run_id == run.id)))
    assert messages == ["DNS не успел показать цену (карточка ещё загружалась)"]
    assert db.scalar(select(Offer).where(Offer.component_id == known.id, Offer.store == "dns")) is None


CITILINK_CAPTCHA = (
    "<html><head><title>429</title><style>"
    + "x" * 120_000  # the real page inlines its fonts: far over the 20 KB block-page limit
    + "</style></head><body><h1>Превышено допустимое количество запросов</h1></body></html>"
)


def test_citilink_captcha_page_is_a_rate_limit(db, make_component) -> None:
    """Seen live (2026-11-28): Citilink sends /waf/captcha/show/ instead of the product page.
    It is paused and retried like HTTP 429, not taken for an empty search result."""
    make_component("cpu", brand="AMD", model="Ryzen 7 9800X3D", mpn="100-100001084WOF", prices={})
    captcha = page(CITILINK_CAPTCHA, url="https://www.citilink.ru/waf/captcha/show/?_from=x")

    class CaptchaOnce(FakeFetcher):
        pauses: list[float] = []

        def get(self, url: str, browser: bool = False, wait_selector: str | None = None) -> FetchResult:
            self.requested.append(url)
            return captcha if len(self.requested) == 1 else page(fixture("citilink/category_processory.html"))

        def slow_down(self, url: str, pause_seconds: float) -> float:
            self.pauses.append(pause_seconds)
            return pause_seconds

    fetcher = CaptchaOnce()
    run = CitilinkParser(db, fetcher=fetcher).run()
    assert len(fetcher.requested) == 2 and fetcher.requested[0] == fetcher.requested[1]
    assert len(fetcher.pauses) == 1 and run.errors_count == 0

    parser = CitilinkParser(db, fetcher=FakeFetcher(default=captcha))
    assert parser.looks_rate_limited(200, CITILINK_CAPTCHA, "https://www.citilink.ru/waf/captcha/show/")
    assert parser.looks_rate_limited(200, CITILINK_CAPTCHA, "https://www.citilink.ru/search/?text=x")
    assert not parser.looks_rate_limited(200, fixture("citilink/category_processory.html"), "u")


def test_dns_run_partial_with_journal(db, make_component) -> None:
    cpu = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF", prices={"dns": 1})
    x3d = make_component("cpu", brand="AMD", model="Ryzen 7 9800X3D", mpn="100-100001084WOF", prices={})
    gone = make_component("cpu", brand="Intel", model="Core i5-12400F", mpn="CM8071504555318", prices={})
    broken = make_component(
        "cpu", brand="AMD", model="Ryzen 5 5600", mpn="100-100000927BOX", prices={"dns": 12000}, demo=True
    )
    parser = DnsParser(db, fetcher=FakeFetcher(default=page(fixture("dns/catalog_processory.html"))))
    parser.pages_per_category = 1
    run = parser.run()

    db.expire_all()
    offers = {o.component_id: o for o in db.scalars(select(Offer).where(Offer.store == "dns"))}
    assert offers[cpu.id].price == Decimal("18999.00") and offers[cpu.id].is_demo is False
    assert offers[x3d.id].price == Decimal("46499.00")
    assert offers[gone.id].in_stock is False
    # the card without a price is reported and the previous price is kept
    assert offers[broken.id].price == Decimal("12000.00") and offers[broken.id].is_demo is True
    assert run.status == "partial" and run.items_processed > 0 and run.errors_count > 0
    errors = db.scalars(select(ParserError).where(ParserError.run_id == run.id)).all()
    assert all("цену" in e.message for e in errors)
    assert errors[0].url.endswith("/processor-amd-ryzen-5-5600-box/")


@pytest.mark.parametrize(
    ("parser_cls", "blocked_page", "status"),
    [(DnsParser, "dns/blocked_403.html", 401), (RegardParser, "dns/blocked_403.html", 403)],
)
def test_blocked_store_fails_cleanly_and_keeps_prices(
    db, make_component, parser_cls, blocked_page, status
) -> None:
    """Real anti-bot responses: the run is 'failed', the error is journaled, old prices stay."""
    cpu = make_component("cpu", prices={parser_cls.store: 20000}, demo=True)
    fetcher = FakeFetcher(default=page(fixture(blocked_page), status=status))
    run = parser_cls(db, fetcher=fetcher).run()

    assert run.status == "failed" and run.items_processed == 0 and run.errors_count == 1
    assert len(fetcher.requested) == 1, "must stop after the first block instead of hammering the site"
    error = db.scalar(select(ParserError).where(ParserError.run_id == run.id))
    assert "защита от ботов" in error.message and error.url == fetcher.requested[0]
    db.expire_all()
    kept = db.scalar(select(Offer).where(Offer.component_id == cpu.id))
    assert kept.price == Decimal("20000.00") and kept.is_demo is True


def test_fetch_raises_parser_blocked(db) -> None:
    parser = DnsParser(db, fetcher=FakeFetcher(default=page(fixture("dns/blocked_403.html"), status=401)))
    with pytest.raises(ParserBlocked):
        parser.fetch("https://www.dns-shop.ru/catalog/x/")
    assert DnsParser(db, fetcher=FakeFetcher()).looks_blocked(200, "x" * 50_000) is False


# ---------- Regard (real fixtures) ----------


def test_regard_parse_search_results() -> None:
    offers = RegardParser(None, fetcher=FakeFetcher()).parse(fixture("regard/search_ryzen_5_5600.html"), "u")
    assert len(offers) == 13
    first = offers[0]
    assert first.url == "https://www.regard.ru/product/418665/processor-amd-ryzen-5-5600-oem"
    assert first.title == "AMD Ryzen 5 5600 OEM [100-000000927]"
    assert (first.brand, first.mpn, first.price) == ("AMD", "100-000000927", 11470)
    assert first.in_stock and first.condition_new
    box = next(o for o in offers if o.url.endswith("/418743/processor-amd-ryzen-5-5600-box"))
    # two part numbers in one vendorcode, out of stock ("Нет в наличии" on the card)
    assert box.mpn == "100-100000927BOX" and "[100-100000927CBX]" in box.title
    assert box.in_stock is False and parse_price(box.price) == Decimal("11770.00")


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("100-000000927", ["100-000000927"]),
        ("100-100000927BOX/100-100000927CBX", ["100-100000927BOX", "100-100000927CBX"]),
        ("100-100001488(BOX/CBX)", ["100-100001488BOX", "100-100001488CBX"]),
        ("100-000000065/100-000000065A", ["100-000000065", "100-000000065A"]),
        # a slash inside one part number
        ("KF432C16BB1/16", ["KF432C16BB1/16"]),
        ("SNV3S/1000G", ["SNV3S/1000G"]),
        ("SE-904-XT BLACK", ["SE-904-XT BLACK"]),
        ("", []),
        (None, []),
    ],
)
def test_regard_vendor_codes(code, expected) -> None:
    assert vendor_codes(code) == expected


def test_regard_run_matches_by_part_number_and_packaging(db, make_component) -> None:
    oem = make_component("cpu", brand="AMD", model="Ryzen 5 5600 OEM", mpn="100-000000927", prices={})
    box = make_component(
        "cpu",
        brand="AMD",
        model="Ryzen 5 5600 BOX",
        mpn="100-100000927BOX",
        prices={"regard": 9000},
        demo=True,
    )
    fetcher = FakeFetcher(default=page(fixture("regard/search_ryzen_5_5600.html")))
    run = RegardParser(db, fetcher=fetcher).run()

    db.expire_all()
    offers = {o.component_id: o for o in db.scalars(select(Offer).where(Offer.store == "regard"))}
    assert offers[oem.id].price == Decimal("11470.00") and offers[oem.id].in_stock
    assert offers[oem.id].url == "https://www.regard.ru/product/418665/processor-amd-ryzen-5-5600-oem"
    # "OEM (с кулером)" [100-100000927MPK] is another part: the BOX price is not taken from it
    assert offers[box.id].price == Decimal("11770.00") and offers[box.id].in_stock is False
    assert offers[box.id].is_demo is False
    assert run.status == "success" and run.errors_count == 0
    # one search per catalogue component; OEM and BOX share the query (packaging is left out)
    assert fetcher.requested == ["https://www.regard.ru/catalog?search=AMD%20Ryzen%205%205600"]


def test_regard_search_without_the_model_is_not_an_error(db, make_component) -> None:
    """Regard answers an unknown query with unrelated "similar" products: nothing is saved."""
    make_component("cooler", brand="ID-COOLING", model="SE-224-XTS", mpn="SE-224-XTS", prices={})
    run = RegardParser(
        db, fetcher=FakeFetcher(default=page(fixture("regard/search_nothing_found.html")))
    ).run()
    assert run.status == "success" and run.errors_count == 0 and run.items_processed == 0
    assert db.scalars(select(Offer).where(Offer.store == "regard")).all() == []


def test_regard_layout_change_is_reported(db, make_component) -> None:
    make_component("cpu", prices={})
    run = RegardParser(db, fetcher=FakeFetcher(default=page("<html><body>" + "x" * 30_000))).run()
    assert run.status == "failed" and run.errors_count == 1
    assert "__NEXT_DATA__" in db.scalar(select(ParserError.message).where(ParserError.run_id == run.id))


def test_regard_markdown_items_are_skipped(db, make_component) -> None:
    make_component("cpu", brand="AMD", model="Ryzen 5 5600 OEM", mpn="100-000000927", prices={})
    parser = RegardParser(db, fetcher=FakeFetcher())
    item = {"id": 1, "title": "AMD Ryzen 5 5600 OEM (уценка)", "vendor": "AMD", "vendorcode": "100-000000927"}
    raw = parser._offer({**item, "price": 9000, "show_flag": 1, "seo_url": "x"})
    assert raw.condition_new is False
    with pytest.raises(SkipOffer, match="не новый"):
        parser.normalize(raw)
    # an archived markdown item (no price) must not mark the new part out of stock
    with pytest.raises(SkipOffer, match="не новый"):
        parser.normalize(parser._offer({**item, "price": None, "show_flag": 0, "seo_url": "x"}))


def test_regard_archived_product_shows_out_of_stock(db, make_component) -> None:
    """Regard lists a product it no longer sells without a price: a part with a real Regard
    price keeps it and becomes "нет в наличии"; an unknown or demo one is skipped silently."""
    sold = make_component(
        "cpu", brand="AMD", model="Ryzen 5 5600 OEM", mpn="100-000000927", prices={"regard": 11000}
    )
    demo = make_component(
        "cpu",
        brand="AMD",
        model="Ryzen 5 5600 BOX",
        mpn="100-100000927BOX",
        prices={"regard": 9000},
        demo=True,
    )
    items = [
        {"id": 1, "title": "AMD Ryzen 5 5600 OEM", "vendor": "AMD", "vendorcode": "100-000000927"},
        {"id": 2, "title": "AMD Ryzen 5 5600 BOX", "vendor": "AMD", "vendorcode": "100-100000927BOX"},
        {"id": 3, "title": "AMD Ryzen 5 1600 BOX", "vendor": "AMD", "vendorcode": "YD1600BBAFBOX"},
    ]
    state = {
        "props": {
            "initialState": {
                "listing": {
                    "data": {
                        "1001": {
                            "pages": {
                                "0": {
                                    "data": [
                                        {**i, "price": None, "show_flag": 0, "seo_url": f"p{i['id']}"}
                                        for i in items
                                    ]
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(state)}</script>' + " " * 30_000
    run = RegardParser(db, fetcher=FakeFetcher(default=page(html))).run()

    db.expire_all()
    offers = {o.component_id: o for o in db.scalars(select(Offer).where(Offer.store == "regard"))}
    assert offers[sold.id].in_stock is False and offers[sold.id].price == Decimal("11000.00")
    assert offers[demo.id].is_demo is True  # a demo price never becomes a real one
    assert run.errors_count == 0 and run.status == "success"


# ---------- pipeline behaviour ----------


class TwoPageParser(BaseParser):
    store = "citilink"
    title = "test"

    def start_urls(self) -> list[str]:
        return ["https://shop.test/a", "https://shop.test/b", "https://shop.test/c"]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        if "boom" in html:
            raise ValueError("unexpected layout")
        return [RawOffer(store=self.store, url=url, mpn=code, price=100) for code in html.split()]


def test_run_survives_network_and_parse_errors(db, make_component) -> None:
    a = make_component("cpu", mpn="AAA-1", prices={})
    c = make_component("cpu", mpn="CCC-3", prices={})
    fetcher = FakeFetcher(
        {
            "https://shop.test/a": page("AAA-1 UNKNOWN-9"),
            "https://shop.test/b": FetchError("ошибка сети: ReadTimeout"),
            "https://shop.test/c": page("CCC-3"),
        }
    )
    run = TwoPageParser(db, fetcher=fetcher).run()
    assert run.status == "partial" and run.items_processed == 2 and run.errors_count == 1
    db.expire_all()
    assert {o.component_id for o in db.scalars(select(Offer))} == {a.id, c.id}

    fetcher = FakeFetcher({"https://shop.test/a": page("boom")}, default=FetchError("HTTP 500"))
    run = TwoPageParser(db, fetcher=fetcher).run()
    assert run.status == "failed" and run.errors_count == 3
    messages = [e.message for e in db.scalars(select(ParserError).where(ParserError.run_id == run.id))]
    assert any("не удалось разобрать страницу" in m for m in messages)


def test_page_that_did_not_open_in_time_is_tried_again_at_the_end(db, make_component) -> None:
    from parsers.http import PageTimeout

    b = make_component("cpu", mpn="BBB-2", prices={})

    class SlowOnce(FakeFetcher):
        def get(self, url, browser=False, wait_selector=None):
            if url.endswith("/b") and self.requested.count(url) == 0:
                self.requested.append(url)
                raise PageTimeout("страница не открылась за 20 с (сайт отвечал медленно)")
            return super().get(url, browser, wait_selector)

    fetcher = SlowOnce(default=page("BBB-2"))
    run = TwoPageParser(db, fetcher=fetcher).run()
    assert fetcher.requested[-1] == "https://shop.test/b"  # retried after the others
    assert run.status == "success" and run.errors_count == 0
    assert db.scalar(select(Offer).where(Offer.component_id == b.id)) is not None

    # still too slow on the second try: one error in the journal
    slow = PageTimeout("страница не открылась за 20 с (сайт отвечал медленно)")
    fetcher = FakeFetcher({"https://shop.test/a": slow}, default=page("BBB-2"))
    run = TwoPageParser(db, fetcher=fetcher).run()
    assert fetcher.requested == [f"https://shop.test/{p}" for p in ("a", "b", "c", "a")]
    assert run.status == "partial" and run.errors_count == 1


def test_browser_parser_passes_its_ready_condition(db) -> None:
    fetcher = FakeFetcher(default=page("<html></html>"))
    DnsParser(db, fetcher=fetcher).fetch("https://www.dns-shop.ru/search/?q=x")
    assert "product-buy__price-wrap_not-avail" in fetcher.ready_condition
    assert "catalog-product" in fetcher.ready_condition


def test_run_respects_page_limit(db) -> None:
    fetcher = FakeFetcher(default=page("X-1"))
    parser = TwoPageParser(db, fetcher=fetcher, settings=Settings(parser_max_pages_per_run=2))
    parser.run()
    assert len(fetcher.requested) == 2


def test_run_has_no_page_limit_by_default(db) -> None:
    """0 (the default) = no limit: every queued page is visited in one run."""
    assert Settings.model_fields["parser_max_pages_per_run"].default == 0
    for limit in (0, -1):
        fetcher = FakeFetcher(default=page("X-1"))
        TwoPageParser(db, fetcher=fetcher, settings=Settings(parser_max_pages_per_run=limit)).run()
        assert fetcher.requested == [f"https://shop.test/{p}" for p in ("a", "b", "c")]


def test_empty_page_is_reported(db) -> None:
    run = TwoPageParser(db, fetcher=FakeFetcher(default=page(""))).run()
    assert run.status == "failed"
    assert "не найдено ни одного товара" in db.scalar(
        select(ParserError.message).where(ParserError.run_id == run.id)
    )


# ---------- fetcher: robots.txt and rate limit ----------


class FakeResponse:
    def __init__(self, text: str = "", status_code: int = 200, url: str = "") -> None:
        self.text, self.status_code, self.url, self.encoding = text, status_code, url, "utf-8"
        self.headers = {"content-type": "text/html; charset=utf-8"}
        self.apparent_encoding = "utf-8"


class FakeSession:
    def __init__(self, robots: FakeResponse) -> None:
        self.robots, self.calls, self.headers = robots, [], {}

    def get(self, url: str, timeout: float = 0) -> FakeResponse:
        self.calls.append(url)
        return self.robots if url.endswith("/robots.txt") else FakeResponse("<html>ok</html>", 200, url)

    def close(self) -> None:
        pass


def make_fetcher(robots: FakeResponse, **settings) -> tuple[Fetcher, FakeSession, list[float]]:
    sleeps: list[float] = []
    fetcher = Fetcher(Settings(parser_use_browser=False, **settings), sleep=sleeps.append)
    session = FakeSession(robots)
    fetcher._session = session  # noqa: SLF001
    return fetcher, session, sleeps


def test_fetcher_respects_robots_txt() -> None:
    fetcher, session, _ = make_fetcher(
        FakeResponse("User-agent: *\nDisallow: /search/\n"), parser_respect_robots=True
    )
    with pytest.raises(RobotsDisallowed):
        fetcher.get("https://shop.test/search/?q=1")
    assert fetcher.get("https://shop.test/catalog/cpu/").html == "<html>ok</html>"
    assert session.calls.count("https://shop.test/robots.txt") == 1  # cached per host


def test_fetcher_robots_edge_cases() -> None:
    forbidden, _, _ = make_fetcher(FakeResponse("", 403), parser_respect_robots=True)
    with pytest.raises(RobotsDisallowed):
        forbidden.get("https://shop.test/catalog/")
    missing, _, _ = make_fetcher(FakeResponse("", 404), parser_respect_robots=True)
    assert missing.get("https://shop.test/catalog/").status == 200
    ignoring, session, _ = make_fetcher(
        FakeResponse("User-agent: *\nDisallow: /\n"), parser_respect_robots=False
    )
    assert ignoring.get("https://shop.test/catalog/").status == 200
    assert "https://shop.test/robots.txt" not in session.calls


def test_fetcher_rate_limit_per_host() -> None:
    fetcher, _, sleeps = make_fetcher(
        FakeResponse("", 404), parser_delay_seconds=3, parser_respect_robots=False
    )
    fetcher.get("https://shop.test/a")
    assert sleeps == []
    fetcher.get("https://shop.test/b")
    fetcher.get("https://shop.test/c")
    assert len(sleeps) == 2 and all(2.5 < s <= 3 for s in sleeps)
    fetcher.get("https://other.test/a")  # another host is not delayed
    assert len(sleeps) == 2


# ---------- registry and scheduler ----------


def test_registry() -> None:
    assert set(PARSERS) == {"dns", "citilink", "regard"}
    assert get_parser("regard") is RegardParser
    assert get_parser("dns") is DnsParser
    with pytest.raises(KeyError):
        get_parser("wildberries")
    for parser_cls in PARSERS.values():
        assert issubclass(parser_cls, BaseParser) and parser_cls.title


class OkParser(TwoPageParser):
    store = "citilink"

    def run(self, run=None, trigger="manual"):
        run.status, run.items_processed = "success", 7
        self.db.commit()
        return run


class CrashingParser(TwoPageParser):
    store = "dns"

    def run(self, run=None, trigger="manual"):
        raise RuntimeError("driver exploded")


def test_scheduler_isolates_store_failures(db) -> None:
    from app.db import SessionLocal

    scheduler = ParserScheduler(SessionLocal, {"dns": CrashingParser, "citilink": OkParser})
    ids = scheduler.enqueue_all()
    assert len(ids) == 2
    assert scheduler.enqueue_all() == []  # nothing is queued twice
    assert scheduler.process_queue() == 2

    runs = {r.store: r for r in db.scalars(select(ParserRun))}
    assert runs["dns"].status == "failed" and runs["dns"].errors_count == 1
    assert "driver exploded" in db.scalar(
        select(ParserError.message).where(ParserError.run_id == runs["dns"].id)
    )
    assert runs["citilink"].status == "success" and runs["citilink"].items_processed == 7
    assert all(r.trigger == "schedule" for r in runs.values())
    assert scheduler.process_queue() == 0


def test_scheduler_executes_admin_queued_run_and_recovers(db, client, admin_headers) -> None:
    from app.db import SessionLocal

    scheduler = ParserScheduler(SessionLocal, {"citilink": OkParser})
    client.post("/api/admin/parsers/run", json={"store": "citilink"}, headers=admin_headers)
    client.post(
        "/api/admin/parsers/run", json={"store": "regard"}, headers=admin_headers
    )  # no parser registered here
    assert scheduler.process_queue() == 2
    runs = {r.store: r for r in db.scalars(select(ParserRun))}
    assert runs["citilink"].status == "success" and runs["citilink"].trigger == "manual"
    assert runs["regard"].status == "failed"

    db.add(ParserRun(store="dns", status="running"))
    db.commit()
    assert scheduler.recover_interrupted() == 1
    db.expire_all()
    assert db.scalar(select(ParserRun).where(ParserRun.store == "dns")).status == "failed"


def test_poll_while_processing_returns_and_new_runs_start_early(db) -> None:
    import threading

    from app.db import SessionLocal

    release_dns = threading.Event()
    regard_done = threading.Event()

    class SlowDns(TwoPageParser):
        store = "dns"

        def run(self, run=None, trigger="manual"):
            release_dns.wait(timeout=20)
            run.status = "success"
            self.db.commit()
            return run

    class QuickRegard(TwoPageParser):
        store = "regard"

        def run(self, run=None, trigger="manual"):
            run.status = "success"
            self.db.commit()
            regard_done.set()
            return run

    scheduler = ParserScheduler(SessionLocal, {"dns": SlowDns, "regard": QuickRegard})
    db.add(ParserRun(store="dns", status="queued", trigger="manual"))
    db.commit()
    worker = threading.Thread(target=scheduler.poll_queue)
    worker.start()
    try:
        assert scheduler.poll_queue() == 0  # the queue is already being processed
        # Regard queued while DNS is still running starts without waiting for DNS
        db.add(ParserRun(store="regard", status="queued", trigger="manual"))
        db.commit()
        assert regard_done.wait(timeout=15)
    finally:
        release_dns.set()
        worker.join(timeout=20)


def test_scheduler_runs_stores_in_parallel_and_one_store_in_turn(db) -> None:
    import threading

    from app.db import SessionLocal

    # Three stores meet at the barrier only if their runs overlap in time.
    barrier = threading.Barrier(3, timeout=10)
    lock = threading.Lock()
    running: dict[str, int] = {}
    overlaps: list[str] = []

    def make(store_name: str) -> type[BaseParser]:
        class Meeting(TwoPageParser):
            store = store_name

            def run(self, run=None, trigger="manual"):
                with lock:
                    running[self.store] = running.get(self.store, 0) + 1
                    if running[self.store] > 1:
                        overlaps.append(self.store)
                if run.trigger == "schedule":
                    barrier.wait()
                with lock:
                    running[self.store] -= 1
                run.status = "success"
                self.db.commit()
                return run

        return Meeting

    scheduler = ParserScheduler(SessionLocal, {s: make(s) for s in ("dns", "citilink", "regard")})
    assert len(scheduler.enqueue_all()) == 3
    db.add_all([ParserRun(store="dns", status="queued", trigger="manual") for _ in range(2)])
    db.commit()

    assert scheduler.process_queue() == 5
    assert overlaps == []  # the second and third DNS runs waited for the first one
    db.expire_all()
    assert {r.status for r in db.scalars(select(ParserRun))} == {"success"}
