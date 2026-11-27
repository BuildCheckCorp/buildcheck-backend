"""Price import from files (CSV / YML)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Offer, ParserError, TrustedSeller
from parsers.feed import FeedError, FeedImporter, parse_feed


@pytest.fixture
def catalogue(make_component):
    return {
        "cpu": make_component(
            "cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF", prices={"dns": 1}
        ),
        "gpu": make_component(
            "gpu", brand="MSI", model="GeForce RTX 4060 VENTUS 2X BLACK 8G OC", mpn="912-V516-012", prices={}
        ),
        "ssd": make_component("storage", brand="Samsung", model="990 PRO 2TB", mpn="MZ-V9P2T0BW", prices={}),
    }


def offers_of(db, store: str) -> dict[int, Offer]:
    db.expire_all()
    return {o.component_id: o for o in db.scalars(select(Offer).where(Offer.store == store))}


def test_csv_semicolon_russian_headers_cp1251(db, catalogue) -> None:
    text = (
        "Артикул;Бренд;Модель;Цена;Наличие;Ссылка\n"
        "100-100000593WOF;AMD;Ryzen 5 7600X;18 999 руб.;да;https://www.dns-shop.ru/product/abc/\n"
        ";MSI;GeForce RTX 4060 VENTUS 2X BLACK 8G OC;32499;нет;\n"
        "MZ-V9P2T0BW;Samsung;990 PRO 2TB;19 990,00;1;\n"
        "XXX-UNKNOWN;Noname;Фонарик;500;да;\n"
        ";;;;;\n"
    )
    run = FeedImporter(db, "dns").import_file(text.encode("cp1251"), "dns.csv")

    assert run.trigger == "import" and run.store == "dns"
    assert run.status == "partial" and run.items_processed == 3 and run.errors_count == 1
    offers = offers_of(db, "dns")
    cpu = offers[catalogue["cpu"].id]
    assert cpu.price == Decimal("18999.00") and cpu.in_stock and not cpu.is_demo
    assert cpu.url == "https://www.dns-shop.ru/product/abc/"
    gpu = offers[catalogue["gpu"].id]
    assert gpu.in_stock is False and gpu.price == Decimal("32499.00")
    # no link in the file: a store search link is used
    assert gpu.url.startswith("https://www.dns-shop.ru/search/?q=")
    assert offers[catalogue["ssd"].id].price == Decimal("19990.00")
    error = db.scalar(select(ParserError.message).where(ParserError.run_id == run.id))
    assert error.startswith("строка 5:") and "нет в каталоге" in error


def test_csv_comma_english_headers_utf8_bom(db, catalogue) -> None:
    text = "﻿title,price,in_stock\nПроцессор AMD Ryzen 5 7600X OEM,17490,true\n"
    run = FeedImporter(db, "citilink").import_file(text.encode("utf-8"), "c.csv")
    assert run.status == "success" and run.items_processed == 1
    assert offers_of(db, "citilink")[catalogue["cpu"].id].price == Decimal("17490.00")


YML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE yml_catalog SYSTEM "shops.dtd">
<yml_catalog date="2026-11-27 10:00">
  <shop>
    <name>Test</name>
    <offers>
      <offer id="1" available="true">
        <url>https://www.ozon.ru/product/ryzen-1/</url>
        <price>18350</price>
        <vendor>AMD</vendor>
        <vendorCode>100-100000593WOF</vendorCode>
        <model>Ryzen 5 7600X</model>
        <seller>OZON</seller>
      </offer>
      <offer id="2" available="true">
        <url>https://www.ozon.ru/product/ryzen-2/</url>
        <price>15000</price>
        <vendorCode>100-100000593WOF</vendorCode>
        <param name="Продавец">Noname Trade</param>
      </offer>
      <offer id="3" available="true">
        <url>https://www.ozon.ru/product/ssd-used/</url>
        <price>9000</price>
        <vendorCode>MZ-V9P2T0BW</vendorCode>
        <seller>OZON</seller>
        <condition type="used"><reason>вскрыта упаковка</reason></condition>
      </offer>
      <offer id="4" available="false">
        <url>https://www.ozon.ru/product/gpu/</url>
        <price>31000</price>
        <typePrefix>Видеокарта</typePrefix>
        <vendor>MSI</vendor>
        <model>GeForce RTX 4060 VENTUS 2X BLACK 8G OC</model>
        <seller>OZON</seller>
      </offer>
    </offers>
  </shop>
</yml_catalog>
"""


def test_yml_feed_for_ozon_applies_marketplace_rules(db, catalogue) -> None:
    run = FeedImporter(db, "ozon").import_file(YML.encode("utf-8"), "ozon.xml")
    offers = offers_of(db, "ozon")
    cpu = offers[catalogue["cpu"].id]
    # the trusted seller's offer, not the cheaper one from an untrusted seller
    assert cpu.price == Decimal("18350.00") and cpu.seller == "OZON" and not cpu.is_demo
    assert catalogue["ssd"].id not in offers  # used item
    assert catalogue["gpu"].id not in offers  # new out-of-stock offer is not collected
    messages = [e.message for e in db.scalars(select(ParserError).where(ParserError.run_id == run.id))]
    assert any(m.startswith("предложение 2:") and "доверенных" in m for m in messages)
    assert any(m.startswith("предложение 3:") and "не новый" in m for m in messages)
    assert run.status == "partial" and run.items_processed == 1


def test_yml_for_regular_store_keeps_out_of_stock(db, catalogue) -> None:
    run = FeedImporter(db, "citilink").import_file(YML.encode("utf-8"), "feed.xml")
    offers = offers_of(db, "citilink")
    assert offers[catalogue["gpu"].id].in_stock is False
    assert offers[catalogue["cpu"].id].price == Decimal("15000.00")  # cheapest of the two (no seller rules)
    assert run.items_processed == 3


def test_xml_entities_are_not_expanded(db, catalogue) -> None:
    evil = b"""<?xml version="1.0"?>
<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<yml_catalog><shop><offers>
<offer id="1"><price>100</price><name>&xxe;</name></offer>
</offers></shop></yml_catalog>"""
    offers = parse_feed(evil)
    assert len(offers) == 1 and "root:" not in offers[0].title


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "пустой"),
        (b"name;brand\nfoo;bar\n", "колонки с ценой"),
        (b"price;brand\n100;bar\n", "артикулом или названием"),
        (b"<not-xml", "корректным XML"),
        (b"<root><item/></root>", "<offer>"),
    ],
)
def test_unreadable_files_fail_with_a_clear_reason(db, content, message) -> None:
    with pytest.raises(FeedError, match=message):
        parse_feed(content)
    run = FeedImporter(db, "dns").import_file(content, "bad.csv")
    assert run.status == "failed"
    assert message in db.scalar(select(ParserError.message).where(ParserError.run_id == run.id))


def test_broken_xml_reason_is_russian() -> None:
    with pytest.raises(FeedError) as caught:
        parse_feed(b"<yml_catalog>\n<shop>\n<offers><offer>")
    assert str(caught.value).startswith("файл не является корректным XML (ошибка в строке")
    assert "Premature" not in str(caught.value)


def test_too_many_bad_rows_are_summarised(db, catalogue) -> None:
    rows = "\n".join(f"UNKNOWN-{i};{100 + i}" for i in range(320))
    run = FeedImporter(db, "dns").import_file(f"mpn;price\n{rows}\n".encode(), "big.csv")
    assert run.errors_count == 320 and run.status == "failed"
    messages = db.scalars(select(ParserError.message).where(ParserError.run_id == run.id)).all()
    assert len(messages) == 301 and messages[-1] == "ещё 20 строк с ошибками не показаны"


def test_import_endpoint(client, admin_headers, register, catalogue, db) -> None:
    db.add(TrustedSeller(name="DNS", name_normalized="dns"))
    db.commit()
    csv_body = b"mpn;price;seller\n100-100000593WOF;18000;DNS\n"
    files = {"file": ("prices.csv", csv_body, "text/csv")}

    user = register()["headers"]
    assert (
        client.post("/api/admin/prices/import", data={"store": "dns"}, files=files, headers=user).status_code
        == 403
    )

    response = client.post(
        "/api/admin/prices/import", data={"store": "dns"}, files=files, headers=admin_headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["trigger"] == "import" and body["status"] == "success" and body["items_processed"] == 1
    assert body["errors"] == []
    journal = client.get("/api/admin/parsers/runs", headers=admin_headers).json()
    assert journal["items"][0]["id"] == body["id"]

    bad_store = client.post(
        "/api/admin/prices/import", data={"store": "wb"}, files=files, headers=admin_headers
    )
    assert bad_store.status_code == 422
    no_file = client.post("/api/admin/prices/import", data={"store": "dns"}, headers=admin_headers)
    assert no_file.status_code == 422
