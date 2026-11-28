"""Regression tests for defects found in code review."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal
from app.models import Offer, ParserError, ParserRun, TrustedSeller, User
from app.services.users import UserService
from parsers.base import BaseParser
from parsers.http import FetchResult
from parsers.normalizer import RawOffer
from parsers.ozon.parser import OzonParser
from parsers.scheduler import ParserScheduler

# ---------- builds ----------


def _build(client, headers, items) -> dict:
    response = client.post("/api/builds", json={"name": "Тест", "items": items}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_replace_with_part_already_in_build_merges_quantities(client, register, make_component) -> None:
    headers = register()["headers"]
    kit_a, kit_b = make_component("ram"), make_component("ram")
    build = _build(
        client, headers, [{"component_id": kit_a.id, "qty": 2}, {"component_id": kit_b.id, "qty": 1}]
    )
    body = client.post(
        f"/api/builds/{build['id']}/items/{kit_a.id}/replace",
        json={"new_component_id": kit_b.id},
        headers=headers,
    ).json()
    assert [(i["component"]["id"], i["qty"]) for i in body["items"]] == [(kit_b.id, 3)]


def test_update_merges_duplicate_lines_like_create(client, register, make_component) -> None:
    headers = register()["headers"]
    ram = make_component("ram")
    duplicated = [{"component_id": ram.id, "qty": 2}, {"component_id": ram.id, "qty": 3}]
    created = _build(client, headers, duplicated)
    assert created["items"][0]["qty"] == 5
    updated = client.put(f"/api/builds/{created['id']}", json={"items": duplicated}, headers=headers).json()
    assert updated["items"][0]["qty"] == 5
    too_many = [{"component_id": ram.id, "qty": 5}, {"component_id": ram.id, "qty": 5}]
    assert (
        client.put(f"/api/builds/{created['id']}", json={"items": too_many}, headers=headers).status_code
        == 422
    )


def test_huge_page_number_is_rejected_not_crashing(client, admin_headers) -> None:
    assert client.get("/api/components", params={"page": 10**20}).status_code == 422
    assert (
        client.get("/api/admin/parsers/runs", params={"page": 10**20}, headers=admin_headers).status_code
        == 422
    )


# ---------- accounts ----------


def test_admin_email_of_foreign_account_is_not_promoted(register, db) -> None:
    register("boss@example.com", "attacker-password")
    with pytest.raises(RuntimeError, match="refusing"):
        UserService(db).ensure_admin("boss@example.com", "operator-password")
    db.expire_all()
    assert db.scalar(select(User.role).where(User.email == "boss@example.com")) == "user"
    # the operator's own account (same password) is promoted
    assert UserService(db).ensure_admin("boss@example.com", "attacker-password").role == "admin"


def test_refresh_token_is_single_use_at_database_level(client, register, db) -> None:
    token = register()["tokens"]["refresh_token"]
    with SessionLocal() as first, SessionLocal() as second:
        user, _ = UserService(first).refresh(token)
        assert user.email == "user@example.com"
        from app.errors import AuthError

        with pytest.raises(AuthError):
            UserService(second).refresh(token)


def test_production_refuses_development_secrets() -> None:
    weak = Settings(environment="production", jwt_secret="dev-only-change-me", admin_password="admin12345")
    assert weak.insecure_defaults() == ["JWT_SECRET", "ADMIN_PASSWORD"]
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        weak.assert_production_ready()
    Settings(environment="development", jwt_secret="dev-only-change-me").assert_production_ready()
    Settings(
        environment="production", jwt_secret="k" * 48, admin_password="a-long-unique-password"
    ).assert_production_ready()


def test_login_attempts_are_rate_limited(client, register) -> None:
    from app.api.ratelimit import SlidingWindowLimiter

    register()
    limit = Settings(_env_file=None).auth_rate_limit_per_minute
    wrong = {"email": "user@example.com", "password": "wrong-password"}
    statuses = [client.post("/api/auth/login", json=wrong).status_code for _ in range(limit + 2)]
    assert statuses[:limit] == [401] * limit
    assert statuses[limit:] == [429, 429]
    blocked = client.post("/api/auth/login", json=wrong)
    assert "Слишком много попыток" in blocked.json()["detail"] and int(blocked.headers["Retry-After"]) > 0
    # other endpoints are counted separately
    assert client.get("/api/categories").status_code == 200

    now = [0.0]
    limiter = SlidingWindowLimiter(window=60, clock=lambda: now[0])
    assert [limiter.hit("a", 2) for _ in range(2)] == [0.0, 0.0]
    assert limiter.hit("a", 2) > 0 and limiter.hit("b", 2) == 0.0
    now[0] = 61
    assert limiter.hit("a", 2) == 0.0  # the window has moved on


def test_default_admin_can_log_in(client, db) -> None:
    """The out-of-the-box administrator address must pass e-mail validation."""
    defaults = Settings(_env_file=None)
    UserService(db).ensure_admin(defaults.admin_email, "some-admin-password")
    response = client.post(
        "/api/auth/login", json={"email": defaults.admin_email, "password": "some-admin-password"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["user"]["role"] == "admin"
    with pytest.raises(RuntimeError, match="not a valid e-mail"):
        UserService(db).ensure_admin("admin@buildcheck.local", "some-admin-password")


def test_validation_messages_are_russian(client) -> None:
    def detail(payload: dict) -> str:
        response = client.post("/api/auth/register", json=payload)
        assert response.status_code == 422
        return response.json()["detail"]

    assert (
        detail({"email": "nope", "password": "password123", "consent": True}) == "Адрес почты: указан неверно"
    )
    assert detail({"email": "a@example.com", "password": "123", "consent": True}) == (
        "Пароль: слишком короткое значение (не меньше 8 символов)"
    )
    assert detail({"password": "password123", "consent": True}) == "Адрес почты: обязательное поле"
    many = client.post("/api/compat/check", json={"items": [{"component_id": 1, "qty": 99}]}).json()["detail"]
    assert many == "Количество: значение должно быть не больше 8"
    merged = client.post(
        "/api/compat/check", json={"items": [{"component_id": 1, "qty": 5}, {"component_id": 1, "qty": 5}]}
    ).json()["detail"]
    assert "не может быть больше 8" in merged
    for text in (many, merged):
        assert not any(word in text.lower() for word in ("value", "input", "should", "error"))


def test_missing_components_are_listed_in_error_body(client, make_component) -> None:
    cpu = make_component("cpu")
    response = client.post(
        "/api/configurator/evaluate",
        json={"items": [{"component_id": cpu.id}, {"component_id": 777001}, {"component_id": 777002}]},
    )
    assert response.status_code == 422
    assert response.json()["missing_component_ids"] == [777001, 777002]


# ---------- recommendations for multi-part categories ----------


def _recommend(client, payload: dict) -> dict[int, dict]:
    body = client.post("/api/recommendations", json=payload).json()
    return {i["component"]["id"]: i for i in body["items"]}


def test_memory_recommendations_count_kits_already_in_build(client, make_component) -> None:
    board = make_component("motherboard", mem_slots=4, max_mem=64)
    kit = make_component("ram", modules=2, capacity=32)
    small = make_component("ram", modules=2, capacity=16)
    four = make_component("ram", modules=4, capacity=32)
    items = [{"component_id": board.id}, {"component_id": kit.id}]

    adding = _recommend(client, {"category": "ram", "items": items})
    assert adding[small.id]["compatible"] is True  # 4 sticks, 48 GB
    assert adding[four.id]["compatible"] is False  # 6 sticks in 4 slots
    assert any("слот" in r for r in adding[four.id]["reasons"])
    assert adding[kit.id]["compatible"] is True  # a second identical kit: 4 sticks, 64 GB

    replacing = _recommend(client, {"category": "ram", "items": items, "replace_component_id": kit.id})
    assert replacing[four.id]["compatible"] is True  # the old kit goes away


def test_storage_recommendations_respect_m2_slots(client, make_component) -> None:
    board = make_component("motherboard", m2_slots=1, sata_ports=2)
    nvme = make_component("storage", interface="M.2 NVMe")
    nvme2 = make_component("storage", interface="M.2 NVMe")
    sata = make_component("storage", interface="SATA")
    result = _recommend(
        client, {"category": "storage", "items": [{"component_id": board.id}, {"component_id": nvme.id}]}
    )
    assert result[nvme2.id]["compatible"] is False
    assert result[sata.id]["compatible"] is True


# ---------- parsers ----------


def test_title_of_another_product_kind_is_not_matched(db, make_component) -> None:
    """Seen live: a ready-made PC containing the CPU was saved as the CPU's price."""
    from parsers.normalizer import OTHER_PRODUCT, Normalizer, product_kind

    cpu = make_component("cpu", brand="AMD", model="Ryzen 7 9800X3D", mpn="100-100001084WOF")
    normalizer = Normalizer(db)
    pc = "Компьютер игровой iRU Game 720, AMD Ryzen 7 9800X3D, DDR5 32ГБ, RTX 5080, 2ТБ SSD"
    assert product_kind(pc) == OTHER_PRODUCT
    assert normalizer.find_component(None, None, None, pc) is None
    board = "Материнская плата для AMD Ryzen 7 9800X3D, Socket AM5"
    assert product_kind(board) == "motherboard"
    assert normalizer.find_component(None, None, None, board) is None
    real = "Процессор AMD Ryzen 7 9800X3D, AM5, OEM"
    assert product_kind(real) == "cpu"
    assert normalizer.find_component(None, None, None, real) == (cpu.id, "model")
    assert product_kind("Устройство охлаждения(кулер) DeepCool AK620") == "cooler"
    assert product_kind("SSD накопитель Samsung 990 PRO") == "storage"
    assert product_kind("Samsung 990 PRO 1TB") is None


def test_citilink_search_query_leaves_out_narrowing_words() -> None:
    from parsers.citilink.parser import search_query

    assert search_query("AMD", "Ryzen 5 7600 BOX") == "AMD Ryzen 5 7600"
    assert search_query("Intel", "Core i5-12400F OEM") == "Intel Core i5-12400F"
    assert search_query("NZXT", "H5 Flow (2022) Black") == "NZXT H5 Flow Black"
    assert search_query("Corsair", "RM850x (2024) ATX 3.1") == "Corsair RM850x ATX 3.1"
    assert search_query("Samsung", "990 PRO 2TB") == "Samsung 990 PRO 2TB"


def test_box_and_oem_processors_are_different_products(db, make_component) -> None:
    """Seen live: 'Core i5-12400F BOX' got the price of the cheaper tray (OEM) version."""
    from parsers.normalizer import Normalizer, packaging

    box = make_component("cpu", brand="Intel", model="Core i5-12400F BOX", mpn="BX8071512400F")
    plain = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF")
    normalizer = Normalizer(db)
    oem_title = "Процессор Intel Core i5-12400F, LGA 1700, OEM [cm8071504650609 srl5z]"
    box_title = "Процессор Intel Core i5-12400F, LGA 1700, BOX [bx8071512400f]"
    assert packaging(oem_title) == "oem" and packaging(box_title) == "box"
    assert packaging("Видеокарта MSI GeForce RTX 5070, OC, Ret") == "box"
    assert packaging("Процессор без указания") is None
    assert normalizer.find_component(None, None, None, oem_title) is None
    assert normalizer.find_component(None, None, None, "Процессор Intel Core i5-12400F BOX") == (
        box.id,
        "model",
    )
    # a catalogue entry without packaging accepts either
    assert normalizer.find_component(None, None, None, "Процессор AMD Ryzen 5 7600X, AM5, OEM") == (
        plain.id,
        "model",
    )


def test_two_word_models_match_with_a_model_code_and_known_kind(db, make_component) -> None:
    """Seen live: 'DeepCool PF450' was never matched because two-word models were ignored."""
    from parsers.normalizer import Normalizer

    psu = make_component("psu", brand="DeepCool", model="PF450", mpn="R-PF450D-HA0B-EU")
    normalizer = Normalizer(db)
    title = "Блок питания DeepCool PF450, 450Вт, 80 PLUS WHITE, 120мм, черный, retail"
    assert normalizer.find_component(None, None, None, title) == (psu.id, "model")
    # "80 PLUS" is a certificate, not a "Plus" model variant
    gold = make_component("psu", brand="Corsair", model="RM850x", mpn="CP-9020270-EU")
    gold_title = "Блок питания Corsair RM850x, 850Вт, 80 PLUS GOLD, 135мм, черный, retail"
    assert Normalizer(db).find_component(None, None, None, gold_title) == (gold.id, "model")
    ssd_plus = "SSD накопитель Crucial P3 Plus CT1000P3PSSD8 1ТБ"
    assert "plus" in __import__("parsers.normalizer", fromlist=["x"]).variant_markers(ssd_plus)
    # not when the title does not say what the product is, nor for another kind of product
    assert normalizer.find_component(None, None, None, "DeepCool PF450 450Вт") is None
    assert normalizer.find_component(None, None, None, "Корпус DeepCool PF450 Mesh") is None
    # nor for a different model code
    assert normalizer.find_component(None, None, None, "Блок питания DeepCool PF450D, 450Вт") is None


def test_bracketed_part_number_and_wifi_tell_products_apart(db, make_component) -> None:
    """Seen live on DNS (2026-11-27): model words alone matched three wrong products."""
    from parsers.normalizer import Normalizer

    ak400 = make_component("cooler", brand="DeepCool", model="AK400", mpn="R-AK400-BKNNMN-G-1")
    freezer = make_component("cooler", brand="Arctic", model="Freezer 36 Black", mpn="ACFRE00123A")
    board = make_component("motherboard", brand="MSI", model="MAG B550 TOMAHAWK", mpn="MAG B550 TOMAHAWK")

    def match(title: str):
        return Normalizer(db).find_component(None, None, None, title)

    cooler = "Кулер для процессора"
    assert match(f"{cooler} DeepCool AK400 ZERO DARK [R-AK400-BKNNMN-G-2] черный") is None
    assert match(f"{cooler} DeepCool AK400 [R-AK400-BKNNMN-G-1] черный") == (ak400.id, "mpn")
    assert match(f"{cooler} Arctic Freezer 36 S Black [ACFRE00196A]") is None
    assert match(f"{cooler} Arctic Freezer 36 Black") == (freezer.id, "model")
    assert match("Материнская плата MSI MAG B550 TOMAHAWK WIFI") is None
    assert match("Материнская плата MSI MAG B550 TOMAHAWK") == (board.id, "model")
    # a spec list in brackets is not a part number
    assert match("Материнская плата MSI MAG B550 TOMAHAWK [AM4, AMD B550, 4xDDR4-3200 МГц, ATX]") == (
        board.id,
        "model",
    )


class _ThrottlingFetcher:
    """Answers 429 to the first request of a page, then serves it; records pauses."""

    def __init__(self, pages: dict[str, str], always_429: bool = False) -> None:
        self.pages, self.always_429 = pages, always_429
        self.requested: list[str] = []
        self.pauses: list[float] = []

    def get(self, url, browser=False, wait_selector=None):
        first_time = url not in self.requested
        self.requested.append(url)
        if self.always_429 or first_time:
            return FetchResult(url=url, status=429, html="<html>Too many requests</html>", retry_after=7)
        return FetchResult(url=url, status=200, html=self.pages[url])

    def slow_down(self, url, pause_seconds):
        self.pauses.append(pause_seconds)
        return pause_seconds

    def close(self):
        pass


def test_http_429_is_honoured_with_a_pause_and_one_retry(db, make_component) -> None:
    part = make_component("cpu", mpn="AAA-1", prices={})
    fetcher = _ThrottlingFetcher({"https://shop.test/1": "AAA-1:100:y", "https://shop.test/2": "AAA-1:90:y"})
    run = ListingParser(db, fetcher=fetcher).run()
    assert fetcher.pauses == [7, 7]  # Retry-After from the response
    assert fetcher.requested == [
        "https://shop.test/1",
        "https://shop.test/1",
        "https://shop.test/2",
        "https://shop.test/2",
    ]
    assert run.status == "success" and run.errors_count == 0
    assert offers_price(db, part.id) == Decimal("90.00")

    stubborn = _ThrottlingFetcher({}, always_429=True)
    run = ListingParser(db, fetcher=stubborn).run()
    assert len(stubborn.requested) == 4 and len(stubborn.pauses) == 2  # one retry per page, no more
    assert run.status == "failed"
    assert all(
        "HTTP 429" in m for m in db.scalars(select(ParserError.message).where(ParserError.run_id == run.id))
    )


def test_429_is_not_treated_as_an_anti_bot_block(db) -> None:
    from parsers.citilink.parser import CitilinkParser

    parser = CitilinkParser(db, fetcher=_ThrottlingFetcher({}, always_429=True))
    from parsers.base import RateLimited

    with pytest.raises(RateLimited) as caught:
        parser.fetch("https://www.citilink.ru/search/?text=x")
    assert caught.value.retry_after == 7


def offers_price(db, component_id: int) -> Decimal:
    db.expire_all()
    return db.scalar(select(Offer.price).where(Offer.component_id == component_id))


def test_fetcher_slow_down_raises_the_interval() -> None:
    from parsers.http import MAX_DELAY_SECONDS, Fetcher

    sleeps: list[float] = []
    fetcher = Fetcher(Settings(parser_delay_seconds=3, parser_use_browser=False), sleep=sleeps.append)
    assert fetcher.delay_for("shop.test") == 3
    assert fetcher.slow_down("https://shop.test/x", 500) == 120  # pause is capped
    assert fetcher.delay_for("shop.test") == 6
    for _ in range(5):
        fetcher.slow_down("https://shop.test/x", 1)
    assert fetcher.delay_for("shop.test") == MAX_DELAY_SECONDS
    assert fetcher.delay_for("other.test") == 3


def test_empty_search_page_is_tried_again_once(db, make_component) -> None:
    from parsers.citilink.parser import CitilinkParser

    part = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", mpn="100-100000593WOF", prices={})
    card = (
        '<div data-meta-name="SnippetProductVerticalLayout"><a href="/product/x-1/" '
        'title="Процессор AMD Ryzen 5 7600X, AM5, OEM [100-000000593]"></a>'
        '<div data-meta-name="Snippet__price">16 990 ₽</div><button>В корзину</button></div>'
    )
    calls: list[str] = []

    class FlakyFetcher:
        def get(self, url, browser=False, wait_selector=None):
            calls.append(url)
            body = card if len(calls) > 1 else ""  # throttled page first, real one on retry
            return FetchResult(url=url, status=200, html=f"<html><body>{body}{'x' * 30_000}</body></html>")

        def close(self):
            pass

    run = CitilinkParser(db, fetcher=FlakyFetcher()).run()
    assert len(calls) == 2 and calls[0] == calls[1]
    assert run.status == "success" and run.items_processed == 1
    assert offers_price(db, part.id) == Decimal("16990.00")


def test_empty_search_result_is_not_an_error(db, make_component) -> None:
    from parsers.citilink.parser import CitilinkParser

    make_component("cpu", brand="AMD", model="Ryzen 5 7600X", prices={"citilink": 100})

    class Empty:
        def get(self, url, browser=False, wait_selector=None):
            return FetchResult(url=url, status=200, html="<html><body>" + "x" * 30_000 + "</body></html>")

        def close(self):
            pass

    run = CitilinkParser(db, fetcher=Empty()).run()
    assert run.status == "success" and run.errors_count == 0 and run.items_processed == 0


class ListingParser(BaseParser):
    """Page text: 'MPN:price:stock' tokens separated by spaces."""

    store = "citilink"
    title = "test"

    def start_urls(self) -> list[str]:
        return ["https://shop.test/1", "https://shop.test/2"]

    def parse(self, html: str, url: str) -> list[RawOffer]:
        offers = []
        for token in html.split():
            mpn, price, stock = token.split(":")
            offers.append(
                RawOffer(store=self.store, url=f"{url}#{price}", mpn=mpn, price=price, in_stock=stock == "y")
            )
        return offers


class Pages:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages

    def get(self, url: str, browser: bool = False, wait_selector: str | None = None) -> FetchResult:
        return FetchResult(url=url, status=200, html=self.pages[url])

    def close(self) -> None:
        pass


def test_best_offer_per_component_wins_not_the_last_one(db, make_component) -> None:
    part = make_component("cpu", mpn="AAA-1", prices={})
    other = make_component("cpu", mpn="BBB-2", prices={})
    pages = Pages(
        {
            # cheaper in-stock card first, then a dearer one and an out-of-stock one
            "https://shop.test/1": "AAA-1:18350:y AAA-1:21000:y AAA-1:15000:n BBB-2:500:n",
            # a later page lists the product again at a worse price
            "https://shop.test/2": "AAA-1:19990:y BBB-2:700:y",
        }
    )
    run = ListingParser(db, fetcher=pages).run()
    db.expire_all()
    offers = {o.component_id: o for o in db.scalars(select(Offer))}
    assert offers[part.id].price == Decimal("18350.00") and offers[part.id].in_stock is True
    assert offers[part.id].url.endswith("#18350")
    # in stock beats an earlier out-of-stock card
    assert offers[other.id].price == Decimal("700.00") and offers[other.id].in_stock is True
    assert run.items_processed == 2 and run.status == "success"


def test_ozon_marks_known_offer_out_of_stock(db, make_component) -> None:
    db.add(TrustedSeller(name="DNS", name_normalized="dns"))
    db.commit()
    part = make_component("cpu", mpn="100-100001084WOF", prices={"ozon": 47000})
    fresh = make_component("cpu", mpn="NEW-1", prices={})
    parser = OzonParser(db, fetcher=Pages({}))
    gone = RawOffer(
        store="ozon",
        url="https://www.ozon.ru/product/x/",
        mpn="100-100001084WOF",
        price=47800,
        seller="DNS",
        in_stock=False,
    )
    parser.save(parser.normalize(gone))
    db.commit()
    db.expire_all()
    saved = db.scalar(select(Offer).where(Offer.component_id == part.id))
    assert saved.in_stock is False
    # an out-of-stock product that was never offered is still not collected
    from parsers.normalizer import SkipOffer

    gone.mpn = "NEW-1"
    with pytest.raises(SkipOffer):
        parser.normalize(gone)
    assert fresh.id


def test_stale_running_run_is_closed_and_does_not_block(db, client, admin_headers) -> None:
    stuck = ParserRun(store="dns", status="running", started_at=datetime.now(UTC) - timedelta(hours=5))
    alive = ParserRun(store="ozon", status="running", started_at=datetime.now(UTC) - timedelta(minutes=5))
    db.add_all([stuck, alive])
    db.commit()

    # the admin can queue the store whose run is dead, but not the one really running
    queued = client.post("/api/admin/parsers/run", json={"store": None}, headers=admin_headers).json()
    assert sorted(r["store"] for r in queued) == ["citilink", "dns"]

    scheduler = ParserScheduler(SessionLocal, {})
    assert scheduler.close_stale_runs() == 1
    db.expire_all()
    assert db.get(ParserRun, stuck.id).status == "failed"
    assert db.get(ParserRun, alive.id).status == "running"
    assert "таймаут" in db.scalar(select(ParserError.message).where(ParserError.run_id == stuck.id))


def test_queued_run_is_claimed_before_execution(db) -> None:
    seen: list[str] = []

    class Recording(ListingParser):
        def run(self, run=None, trigger="manual"):
            seen.append(run.status)
            run.status = "success"
            self.db.commit()
            return run

    db.add(ParserRun(store="citilink", status="queued"))
    db.commit()
    assert ParserScheduler(SessionLocal, {"citilink": Recording}).process_queue() == 1
    assert seen == ["running"]
