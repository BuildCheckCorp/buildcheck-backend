"""DNS catalogue import: characteristics -> specs, and the import run itself.

Rows below are copied from real DNS characteristics pages (2026-11-27).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models import Component
from parsers.dns.catalog_import import BASE_URL, IMPORT_SECTIONS, CatalogCollector, CatalogFile, load_file
from parsers.dns.listing import characteristics_url, page_url
from parsers.dns.specs import (
    NotImportable,
    build_component,
    gpu_power_connector,
    parse_characteristics,
)
from parsers.http import FetchError, FetchResult

GPU_ROWS = {
    "Тип": "видеокарта",
    "Модель": "MSI GeForce RTX 5070 VENTUS 3X OC",
    "Код производителя": "[RTX 5070 12G VENTUS 3X OC]",
    "Объем видеопамяти": "12 ГБ",
    "Разъемы дополнительного питания": "16 pin (12V-2x6)",
    "Рекомендуемый блок питания": "650 Вт",
    "Потребляемая мощность": "250 Вт",
    "Количество занимаемых слотов расширения": "2.5",
    "Длина видеокарты": "302 мм",
}
CPU_ROWS = {
    "Модель": "AMD Ryzen 5 7600",
    "Сокет": "AM5",
    "Код производителя": "[100-100001015BOX]",
    "Система охлаждения в комплекте": "есть",
    "Общее количество ядер": "6",
    "Максимальное число потоков": "12",
    "Тип памяти": "DDR5",
    "Тепловыделение (TDP)": "65 Вт",
    "Интегрированное графическое ядро": "есть",
}


def characteristics_page(groups: dict[str, dict[str, str]]) -> str:
    """Markup of a DNS characteristics page: {group title: {row: value}}."""
    html = []
    for title, rows in groups.items():
        items = "".join(
            '<li class="product-characteristics__spec">'
            f'<div class="product-characteristics__spec-title"><span>{name}</span></div>'
            f'<div class="product-characteristics__spec-value">{value}</div></li>'
            for name, value in rows.items()
        )
        html.append(
            '<div class="product-characteristics__group">'
            f'<div class="product-characteristics__group-title">{title}</div>'
            f'<ul class="product-characteristics__specs-list">{items}</ul></div>'
        )
    return f"<html><body>{''.join(html)}</body></html>"


def listing_page(*cards: tuple[str, str, str]) -> str:
    """DNS listing with cards (slug, name, price)."""
    body = "".join(
        f'<div class="catalog-product" data-code="1">'
        f'<a class="catalog-product__name" href="/product/{slug}/">{name}</a>'
        f'<div class="catalog-product__buy"><div class="product-buy__price">{price}</div></div>'
        f'<div class="order-avail-wrap">В наличии</div></div>'
        for slug, name, price in cards
    )
    return f"<html><body>{body}</body></html>"


def test_full_groups_win_over_the_abridged_summary() -> None:
    html = characteristics_page(
        {
            "": {"Сокет": "AM4, AM5, LGA 1700"},
            "Общие параметры": {"Сокет": "AM4, AM5, LGA 1150, LGA 1700, LGA 1851"},
        }
    )
    assert parse_characteristics(html) == {"Сокет": "AM4, AM5, LGA 1150, LGA 1700, LGA 1851"}


def test_gpu_rows_become_catalogue_specs() -> None:
    draft = build_component("gpu", GPU_ROWS, "Видеокарта MSI GeForce RTX 5070 VENTUS 3X OC", {"msi": "MSI"})
    assert (draft.brand, draft.model, draft.mpn) == (
        "MSI",
        "GeForce RTX 5070 VENTUS 3X OC 12GB",
        "RTX 5070 12G VENTUS 3X OC",
    )
    assert draft.specs == {
        "length_mm": 302,
        "tdp": 250,
        "recommended_psu": 650,
        "slots": 2.5,
        "power_connector": "12V-2x6",
        "vram_gb": 12,
    }


@pytest.mark.parametrize(
    ("dns", "catalogue"),
    [
        ("8 pin", "8-pin"),
        ("2 x 8 pin", "2x 8-pin"),
        ("16 pin (12V-2x6)", "12V-2x6"),
        ("16 pin (12VHPWR)", "12VHPWR"),
        ("нет", "none"),
    ],
)
def test_gpu_power_connector_wording(dns, catalogue) -> None:
    assert gpu_power_connector(dns) == catalogue


@pytest.mark.parametrize(
    ("model", "vram", "watts"),
    [
        ("GeForce RTX 5070 Ti WINDFORCE OC SFF", 16, 300),
        ("GeForce RTX 5060 Dual OC Edition", 8, 145),
        ("Radeon RX 9060 XT Reaper", 16, 160),
        ("Radeon RX 9060 XT Reaper", 8, 150),
        ("Radeon 9070 XT GAMING OC", 16, 304),
        ("GeForce RTX 3050 WINDFORCE V2 OC", 6, 70),
        ("GeForce RTX 3050 WINDFORCE V2 OC", 4, None),
        ("GeForce GT 1030", 2, None),
    ],
)
def test_missing_gpu_power_is_the_chip_reference(model, vram, watts) -> None:
    rows = {k: v for k, v in GPU_ROWS.items() if k != "Потребляемая мощность"}
    rows |= {"Модель": f"GIGABYTE {model}", "Объем видеопамяти": f"{vram} ГБ"}
    if watts is None:
        with pytest.raises(NotImportable, match="tdp"):
            build_component("gpu", rows, f"Видеокарта GIGABYTE {model}")
    else:
        assert build_component("gpu", rows, f"Видеокарта GIGABYTE {model}").specs["tdp"] == watts


def test_cpu_keeps_packaging_and_family() -> None:
    draft = build_component("cpu", CPU_ROWS, "Процессор AMD Ryzen 5 7600 BOX", {"amd": "AMD"})
    assert draft.model == "Ryzen 5 7600 BOX"
    assert draft.specs["generation"] == "Ryzen 7000"
    assert draft.specs["cooler_included"] is True
    assert draft.specs["igpu"] is True


def test_missing_required_field_is_not_guessed() -> None:
    rows = {k: v for k, v in GPU_ROWS.items() if k != "Длина видеокарты"}
    with pytest.raises(NotImportable, match="length_mm"):
        build_component("gpu", rows, "Видеокарта MSI GeForce RTX 5070 VENTUS 3X OC")
    rows = {k: v for k, v in CPU_ROWS.items() if k != "Интегрированное графическое ядро"}
    with pytest.raises(NotImportable, match="встроенная графика"):
        build_component("cpu", rows, "Процессор AMD Ryzen 5 7600 BOX")


def test_aio_and_tower_coolers() -> None:
    aio = build_component(
        "cooler",
        {
            "Тип": "система охлаждения",
            "Модель": "ARCTIC Liquid Freezer III Pro 360",
            "Код производителя": "[ACFRE00180A]",
            "Назначение": "для процессора",
            "Сокет": "AM4, AM5, LGA 1700, LGA 1851",
            "Монтажный размер радиатора": "120 мм - три секции",
        },
        "Система охлаждения ARCTIC Liquid Freezer III Pro 360 черная",
    )
    assert aio.specs == {
        "supported_sockets": ["AM4", "AM5", "LGA1700", "LGA1851"],
        "type": "aio",
        "radiator_mm": 360,
    }
    tower = build_component(
        "cooler",
        {
            "Тип": "кулер для процессора",
            "Модель": "DEEPCOOL AK400",
            "Сокет": "AM4, AM5, LGA 1151, LGA 1700",
            "Рассеиваемая мощность": "220 Вт",
            "Основной цвет": "черный",
            "Высота": "155 мм",
        },
        "Кулер для процессора DEEPCOOL AK400 [R-AK400-BKNNMN-G-1] черный",
        {"deepcool": "DeepCool"},
    )
    assert (tower.brand, tower.model) == ("DeepCool", "AK400 Black")
    assert tower.specs["supported_sockets"] == ["AM4", "AM5", "LGA1151", "LGA1700", "LGA115x"]
    assert tower.specs["height_mm"] == 155


def test_ram_and_storage_names_carry_the_kit_and_capacity() -> None:
    ram = build_component(
        "ram",
        {
            "Модель": "Corsair Vengeance LPX",
            "Код производителя": "[CMK32GX4M2E3200C16]",
            "Тип памяти": "DDR4",
            "Суммарный объем памяти всего комплекта": "32 ГБ",
            "Объем одного модуля памяти": "16 ГБ",
            "Количество модулей в комплекте": "2 шт",
            "Тактовая частота": "3200 МГц",
            "CAS Latency (CL)": "16",
        },
        "Оперативная память DDR4 UDIMM Corsair Vengeance LPX [CMK32GX4M2E3200C16] 32 ГБ",
    )
    assert ram.model == "Vengeance LPX DDR4-3200 2x16GB CL16"
    hdd = build_component(
        "storage",
        {"Тип": "жесткий диск", "Модель": "Seagate BarraCuda", "Объем HDD": "2 ТБ"},
        "2 ТБ Жесткий диск Seagate BarraCuda [ST2000DM008]",
    )
    assert hdd.model == "BarraCuda 2TB"
    assert hdd.specs == {"interface": "SATA", "capacity_gb": 2000, "form_factor": '3.5"'}


def test_characteristics_url() -> None:
    assert (
        characteristics_url(f"{BASE_URL}/product/39779619c38e0fd2/samsung-990-pro/")
        == f"{BASE_URL}/product/characteristics/39779619c38e0fd2/samsung-990-pro/"
    )


# ---- the import run ----


class PagesFetcher:
    def __init__(self, pages: dict[str, str | Exception]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def get(self, url, browser=False, wait_selector=None, expand_selector=None) -> FetchResult:
        self.requested.append(url)
        page = self.pages.get(url)
        if page is None:
            return FetchResult(url=url, status=404, html="")
        if isinstance(page, Exception):
            raise page
        return FetchResult(url=url, status=200, html=page)

    def close(self) -> None:
        pass


GPU_SECTION = BASE_URL + next(path for category, path in IMPORT_SECTIONS if category == "gpu")


BLACK_URL = f"{BASE_URL}/product/aaa/msi-rtx-5070/"
WHITE_URL = f"{BASE_URL}/product/ddd/msi-rtx-5070-white/"
BROKEN_URL = f"{BASE_URL}/product/ccc/no-length/"
WHITE_ROWS = GPU_ROWS | {
    "Модель": "MSI GeForce RTX 5070 VENTUS 3X OC WHITE",
    "Код производителя": "[RTX 5070 12G VENTUS 3X OC WHITE]",
    "Основной цвет": "белый",
}


def gpu_pages() -> dict[str, str | Exception]:
    return {
        GPU_SECTION: listing_page(
            (
                "aaa/msi-rtx-5070",
                "Видеокарта MSI GeForce RTX 5070 VENTUS 3X OC [RTX 5070 12G VENTUS 3X OC]",
                "64 999 ₽",
            ),
            ("ccc/no-length", "Видеокарта Palit GeForce RTX 5060 Dual [NE75060019P1]", "33 999 ₽"),
            (
                "ddd/msi-rtx-5070-white",
                "Видеокарта MSI GeForce RTX 5070 VENTUS 3X OC WHITE [RTX 5070 12G VENTUS 3X OC WHITE]",
                "66 999 ₽",
            ),
        ),
        characteristics_url(BLACK_URL): characteristics_page({"Общие параметры": GPU_ROWS}),
        characteristics_url(WHITE_URL): characteristics_page({"Общие параметры": WHITE_ROWS}),
        characteristics_url(BROKEN_URL): characteristics_page(
            {"Общие параметры": {"Модель": "Palit GeForce RTX 5060 Dual", "Объем видеопамяти": "8 ГБ"}}
        ),
    }


def test_collect_writes_the_file_and_a_second_run_opens_nothing(tmp_path) -> None:
    path = tmp_path / "dns_catalog.json"
    fetcher = PagesFetcher(gpu_pages())
    report = CatalogCollector(fetcher, CatalogFile.read(path), pages=2).run(["gpu"])

    assert len(report.added) == 2 and sum(report.skipped.values()) == 1
    assert page_url(GPU_SECTION, 2) in fetcher.requested  # page 2 is empty and ends the section
    file = CatalogFile.read(path)
    black, white = file.components
    assert black["specs"]["length_mm"] == 302
    assert black["offers"] == [{"store": "dns", "price": 64999, "in_stock": True, "url": BLACK_URL}]
    # colour versions are separate products of one variant group
    assert (black["color"], white["color"]) == (None, "White")
    assert black["variant_group"] == white["variant_group"] == "MSI GeForce RTX 5070 VENTUS 3X OC 12GB"
    assert BROKEN_URL in file.skipped

    # Nothing new: no product page is opened, the rejected one included.
    again = PagesFetcher(gpu_pages())
    report = CatalogCollector(again, CatalogFile.read(path), pages=1).run(["gpu"])
    assert report.added == [] and report.in_file == 3
    assert not any("/characteristics/" in url for url in again.requested)


def test_load_adds_what_the_catalogue_lacks(db, make_component, tmp_path) -> None:
    path = tmp_path / "dns_catalog.json"
    CatalogCollector(PagesFetcher(gpu_pages()), CatalogFile.read(path), pages=1).run(["gpu"])
    make_component("gpu", brand="MSI", model="GeForce RTX 5070 VENTUS 3X OC", mpn="RTX 5070 12G VENTUS 3X OC")

    assert load_file(db, CatalogFile.read(path), dry_run=True).created
    assert db.scalar(select(func.count(Component.id))) == 1, "a dry run writes nothing"

    report = load_file(db, CatalogFile.read(path))
    assert report.existing == 1 and len(report.created) == 1
    white = db.scalar(select(Component).where(Component.mpn == "RTX 5070 12G VENTUS 3X OC WHITE"))
    assert white is not None and white.is_demo is False
    [offer] = white.offers
    assert (offer.store, offer.price, offer.url, offer.is_demo) == (
        "dns",
        Decimal("66999.00"),
        WHITE_URL,
        False,
    )
    assert load_file(db, CatalogFile.read(path)).created == [], "loading again adds nothing"


def test_refresh_rewrites_the_entries_and_retries_the_rejected(tmp_path) -> None:
    path = tmp_path / "dns_catalog.json"
    pages = gpu_pages()
    CatalogCollector(PagesFetcher(pages), CatalogFile.read(path), pages=1).run(["gpu"])
    # DNS now publishes the length of the Palit card, and the MSI one is cheaper
    pages[characteristics_url(BROKEN_URL)] = characteristics_page(
        {
            "Общие параметры": GPU_ROWS
            | {"Модель": "Palit GeForce RTX 5060 Dual", "Код производителя": "[NE75060019P1]"}
        }
    )
    pages[GPU_SECTION] = pages[GPU_SECTION].replace("64 999", "59 999")
    report = CatalogCollector(PagesFetcher(pages), CatalogFile.read(path), pages=1, refresh=True).run(["gpu"])

    assert len(report.added) == 3
    file = CatalogFile.read(path)
    assert len(file.components) == 3 and file.skipped == {}
    assert next(c for c in file.components if c["url"] == BLACK_URL)["offers"][0]["price"] == 59999


def test_revisions_of_one_model_are_two_components(db, tmp_path) -> None:
    def entry(mpn: str) -> dict:
        return {
            "category": "storage",
            "brand": "WD",
            "model": "Purple 1TB",
            "mpn": mpn,
            "color": None,
            "variant_group": "WD Purple 1TB",
            "specs": {"interface": "SATA", "capacity_gb": 1000, "form_factor": '3.5"'},
            "title": f"Жесткий диск WD Purple 1 ТБ [{mpn}]",
            "url": f"{BASE_URL}/product/{mpn}/",
            "offers": [
                {"store": "dns", "price": 5000, "in_stock": True, "url": f"{BASE_URL}/product/{mpn}/"}
            ],
        }

    file = CatalogFile(tmp_path / "f.json", [entry("WD10PURZ"), entry("WD11PURZ")])
    assert len(load_file(db, file).created) == 2
    assert load_file(db, file).created == []


def test_memory_named_by_brand_only_and_its_colour() -> None:
    rows = {
        "Модель": "DEXP",
        "Тип памяти": "DDR4",
        "Количество модулей в комплекте": "1 шт",
        "Объем одного модуля памяти": "8 ГБ",
        "Суммарный объем памяти всего комплекта": "8 ГБ",
        "Тактовая частота": "3200 МГц",
        "Цвет радиатора": "белый",  # where DNS puts the colour of memory
    }
    draft = build_component("ram", rows, "Оперативная память DEXP 8 ГБ", {"dexp": "DEXP"})
    assert (draft.brand, draft.model, draft.color) == ("DEXP", "DDR4-3200 1x8GB White", "White")
    assert draft.variant_group == "DEXP DDR4-3200 1x8GB"


def test_collect_stops_when_dns_keeps_refusing(tmp_path) -> None:
    fetcher = PagesFetcher({})
    for number in range(1, 10):
        fetcher.pages[page_url(GPU_SECTION, number)] = FetchError("HTTP 401")
    fetcher.pages[GPU_SECTION] = listing_page(
        *[(f"p{i}/x", f"Видеокарта MSI GeForce RTX 50{i}0 [CODE{i}000]", "1 000 ₽") for i in range(6)]
    )
    for i in range(6):
        fetcher.pages[characteristics_url(f"{BASE_URL}/product/p{i}/x/")] = FetchError("HTTP 401")
    report = CatalogCollector(fetcher, CatalogFile.read(tmp_path / "f.json"), pages=0).run()
    assert report.stopped is not None
    assert report.added == []


def test_import_from_the_admin_panel(client, admin_headers, db, tmp_path, monkeypatch) -> None:
    import parsers.dns.catalog_import as catalog_import
    from app.config import Settings
    from app.models import ParserRun
    from parsers.scheduler import ParserScheduler

    response = client.post("/api/admin/catalog/import", headers=admin_headers)
    assert response.status_code == 202 and response.json()["trigger"] == "catalog"
    assert client.post("/api/admin/catalog/import", headers=admin_headers).status_code == 409

    pages = gpu_pages()
    for _, path in IMPORT_SECTIONS:
        pages.setdefault(BASE_URL + path, listing_page())  # the other sections are empty
    monkeypatch.setattr(catalog_import, "Fetcher", lambda *a, **kw: PagesFetcher(pages))
    monkeypatch.setattr(catalog_import, "DEFAULT_FILE", tmp_path / "dns_catalog.json")
    run = db.get(ParserRun, response.json()["id"])
    run = ParserScheduler(lambda: db, parsers={}, settings=Settings(catalog_import_pages=1)).execute(db, run)

    assert (run.status, run.items_processed) == ("success", 2)
    assert any("не хватает" in e.message for e in run.errors)
    assert db.scalar(select(func.count(Component.id))) == 2
