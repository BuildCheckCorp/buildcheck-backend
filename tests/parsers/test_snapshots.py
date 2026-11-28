"""Unexpected store responses saved as HTML files (parsers/snapshots.py) and the admin API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.api.admin import get_snapshot_store
from app.main import app
from parsers.citilink.parser import CitilinkParser
from parsers.http import FetchResult
from parsers.regard.parser import RegardParser
from parsers.snapshots import SnapshotStore, snapshot_id
from tests.parsers.test_parsers import FakeFetcher, fixture, page

TOO_MANY = "<html><head><title>429 Too Many Requests</title></head><body>slow down</body></html>"
# Live Regard answer of 2026-11-28 to a model it does not sell, reduced to its state.
REGARD_NOTHING_FOUND = (
    "<html><head><title>Corsair SF850 Platinum ATX 3.1: купить</title></head><body>"
    '<script id="__NEXT_DATA__" type="application/json">'
    + json.dumps(
        {
            "props": {
                "initialState": {
                    "listing": {
                        "data": {
                            "bySearch": {
                                "recordsFiltered": 0,
                                "searchStep": 8,
                                "pages": {"0": {"data": []}},
                            }
                        }
                    }
                }
            }
        }
    )
    + "</script></body></html>"
)


def test_regard_nothing_found_is_neither_retried_nor_saved(db, make_component, tmp_path: Path) -> None:
    make_component("psu", brand="Corsair", model="SF850 Platinum ATX 3.1", mpn="CP-9020256-EU", prices={})
    store = SnapshotStore(tmp_path)
    fetcher = FakeFetcher(default=page(REGARD_NOTHING_FOUND))
    run = RegardParser(db, fetcher=fetcher, snapshots=store).run()
    assert len(fetcher.requested) == 1, "a definite 'nothing found' is not asked again"
    assert store.list() == [] and run.status == "success"


def test_429_on_different_pages_is_one_snapshot(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    for path in ("/catalog/1001/processory", "/catalog/1000/materinskie-platy"):
        store.record(
            store="regard",
            kind="rate_limit",
            url=f"https://www.regard.ru{path}?search=x",
            html=TOO_MANY,
            status=429,
        )
    [snap] = store.list()
    assert snap.count == 2


class RateLimitedOnce(FakeFetcher):
    """Answers 429 to the first request of every page, then the real page."""

    def __init__(self, good: FetchResult, bad: FetchResult) -> None:
        super().__init__()
        self.good, self.bad = good, bad
        self.pauses: list[float] = []

    def get(self, url: str, browser: bool = False, wait_selector: str | None = None) -> FetchResult:
        self.requested.append(url)
        return self.bad if self.requested.count(url) == 1 else self.good

    def slow_down(self, url: str, pause_seconds: float) -> float:
        self.pauses.append(pause_seconds)
        return 0.0


def test_same_problem_is_saved_once(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    for n in range(3):
        store.record(
            store="regard",
            kind="rate_limit",
            url=f"https://www.regard.ru/catalog?search=part{n}",
            html=TOO_MANY,
            status=429,
            run_id=7 + n,
        )
    [snap] = store.list()
    assert snap.count == 3 and snap.run_id == 7 and snap.last_run_id == 9
    assert snap.title == "429 Too Many Requests"
    assert snap.url.endswith("search=part0"), "the first page is kept, repeats only counted"
    assert store.html_path(snap.id).read_text(encoding="utf-8") == TOO_MANY
    assert len(list(tmp_path.iterdir())) == 2  # <id>.html + <id>.json, no temp files left


def test_different_problems_are_saved_separately(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    store.record(
        store="regard",
        kind="rate_limit",
        url="https://www.regard.ru/catalog?search=a",
        html=TOO_MANY,
        status=429,
    )
    store.record(
        store="citilink",
        kind="rate_limit",
        url="https://www.citilink.ru/search/?text=a",
        html=TOO_MANY,
        status=429,
    )
    store.record(
        store="regard", kind="http_error", url="https://www.regard.ru/catalog?search=a", html="x", status=500
    )
    other_page = TOO_MANY.replace("429 Too Many Requests", "Подтвердите, что вы не робот")
    store.record(
        store="regard",
        kind="rate_limit",
        url="https://www.regard.ru/catalog?search=b",
        html=other_page,
        status=429,
    )
    assert len(store.list()) == 4


def test_deleted_snapshot_is_saved_again_and_old_ones_are_pruned(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path, max_snapshots=3)
    first = store.record(
        store="dns", kind="http_error", url="https://www.dns-shop.ru/a/", html="1", status=500
    )
    assert store.delete(first.id) and store.get(first.id) is None
    again = store.record(
        store="dns", kind="http_error", url="https://www.dns-shop.ru/a/", html="2", status=500
    )
    assert again.id == first.id and again.count == 1
    for n in range(4):
        store.record(
            store="dns",
            kind="http_error",
            url=f"https://www.dns-shop.ru/p{n}/",
            html=f"<title>error {n}</title>",
            status=502,
        )
    assert len(store.list()) == 3


def test_ids_cannot_reach_outside_the_directory(tmp_path: Path) -> None:
    store = SnapshotStore(tmp_path)
    assert store.get("../../etc/passwd") is None and not store.delete("..")
    assert len(snapshot_id("dns", "empty", None, "https://x/", "")) == 16


def test_snapshot_failure_never_breaks_a_run(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    store = SnapshotStore(blocker / "sub")
    assert store.record(store="dns", kind="blocked", url="u", html="x", status=403) is None


def test_regard_429_is_saved_once_per_run(db, make_component, tmp_path: Path) -> None:
    make_component("cpu", brand="AMD", model="Ryzen 5 5600", mpn="100-100000927BOX", prices={})
    make_component("cpu", brand="AMD", model="Ryzen 7 7700", mpn="100-100000592BOX", prices={})
    store = SnapshotStore(tmp_path)
    fetcher = RateLimitedOnce(
        good=page(fixture("regard/search_ryzen_5_5600.html")),
        bad=page(TOO_MANY, status=429, url="https://www.regard.ru/catalog?search=x"),
    )
    run = RegardParser(db, fetcher=fetcher, snapshots=store).run()
    [snap] = store.list()
    assert snap.store == "regard" and snap.kind == "rate_limit" and snap.status == 429
    assert snap.count == 2 and snap.run_id == run.id
    assert run.errors_count == 0, "a 429 that passed on retry is not an error, but it is on file"


def test_blocked_and_unparsable_pages_are_saved(db, make_component, tmp_path: Path) -> None:
    make_component("cpu", prices={})
    store = SnapshotStore(tmp_path)
    blocked = page(fixture("dns/blocked_403.html"), status=403, url="https://www.regard.ru/catalog?search=x")
    RegardParser(db, fetcher=FakeFetcher(default=blocked), snapshots=store).run()
    no_state = page("<html><title>Регард</title><body>new layout</body></html>")
    RegardParser(db, fetcher=FakeFetcher(default=no_state), snapshots=store).run()
    kinds = sorted(s.kind for s in store.list())
    assert kinds == ["blocked", "parse_error"]
    parse_error = next(s for s in store.list() if s.kind == "parse_error")
    assert "__NEXT_DATA__" in parse_error.message


def test_good_pages_are_not_saved(db, make_component, tmp_path: Path) -> None:
    make_component("cpu", brand="AMD", model="Ryzen 5 5600", mpn="100-100000927BOX", prices={})
    store = SnapshotStore(tmp_path)
    CitilinkParser(
        db, fetcher=FakeFetcher(default=page(fixture("citilink/category_processory.html"))), snapshots=store
    ).run()
    assert store.list() == []


@pytest.fixture
def snapshot_store(tmp_path: Path):
    store = SnapshotStore(tmp_path)
    app.dependency_overrides[get_snapshot_store] = lambda: store
    yield store
    app.dependency_overrides.pop(get_snapshot_store, None)


def test_admin_lists_downloads_and_deletes_snapshots(client, admin_headers, register, snapshot_store) -> None:
    snap = snapshot_store.record(
        store="regard",
        kind="rate_limit",
        url="https://www.regard.ru/catalog?search=a",
        html=TOO_MANY,
        status=429,
    )
    listed = client.get("/api/admin/parsers/snapshots", headers=admin_headers)
    assert listed.status_code == 200
    [item] = listed.json()
    assert item["id"] == snap.id and item["kind_label"] == "магазин просит реже отправлять запросы"

    user = register()["headers"]
    assert client.get("/api/admin/parsers/snapshots", headers=user).status_code == 403
    assert client.get(f"/api/admin/parsers/snapshots/{snap.id}/html").status_code == 401

    html = client.get(f"/api/admin/parsers/snapshots/{snap.id}/html", headers=admin_headers)
    assert html.status_code == 200 and html.text == TOO_MANY
    assert html.headers["content-security-policy"] == "sandbox"
    assert "attachment" in html.headers["content-disposition"]
    assert "regard-rate_limit-429" in html.headers["content-disposition"]

    assert client.delete(f"/api/admin/parsers/snapshots/{snap.id}", headers=admin_headers).status_code == 204
    assert (
        client.get(f"/api/admin/parsers/snapshots/{snap.id}/html", headers=admin_headers).status_code == 404
    )
    assert client.delete(f"/api/admin/parsers/snapshots/{snap.id}", headers=admin_headers).status_code == 404
    assert (
        client.get("/api/admin/parsers/snapshots/..%2F..%2Fx/html", headers=admin_headers).status_code == 404
    )


def test_admin_clears_all_snapshots(client, admin_headers, register, snapshot_store) -> None:
    for n, kind in enumerate(("rate_limit", "empty", "blocked")):
        snapshot_store.record(
            store="dns", kind=kind, url=f"https://www.dns-shop.ru/search/?q={n}", html=TOO_MANY, status=200
        )
    assert len(snapshot_store.list()) == 3
    assert client.delete("/api/admin/parsers/snapshots", headers=register()["headers"]).status_code == 403
    response = client.delete("/api/admin/parsers/snapshots", headers=admin_headers)
    assert response.status_code == 200 and response.json() == {"deleted": 3}
    assert snapshot_store.list() == []
    assert list(snapshot_store.root.iterdir()) == []  # the HTML files are gone too
    assert client.delete("/api/admin/parsers/snapshots", headers=admin_headers).json() == {"deleted": 0}


def test_snapshots_turned_off(client, admin_headers) -> None:
    app.dependency_overrides[get_snapshot_store] = lambda: None
    try:
        assert client.get("/api/admin/parsers/snapshots", headers=admin_headers).json() == []
        assert client.delete("/api/admin/parsers/snapshots", headers=admin_headers).json() == {"deleted": 0}
    finally:
        app.dependency_overrides.pop(get_snapshot_store, None)
