"""Search journal (store_searches) and the order of per-product searches."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models import StoreSearch
from parsers.base import NOT_FOUND_RECHECK
from parsers.citilink.parser import CitilinkParser
from parsers.regard.parser import RegardParser
from tests.parsers.test_parsers import FakeFetcher, fixture, page
from tests.parsers.test_snapshots import REGARD_NOTHING_FOUND


def _searched(db, component, store: str, days_ago: float, found: bool) -> None:
    db.add(
        StoreSearch(
            component_id=component.id,
            store=store,
            searched_at=datetime.now(UTC) - timedelta(days=days_ago),
            found=found,
        )
    )
    db.commit()


def _journal(db, store: str) -> dict[int, bool]:
    db.expire_all()
    return {
        s.component_id: s.found for s in db.scalars(select(StoreSearch).where(StoreSearch.store == store))
    }


def test_never_searched_first_then_due_and_misses_wait_a_week(db, make_component) -> None:
    found_old = make_component("cpu", brand="AMD", model="Ryzen 5 7600X", prices={})
    miss_recent = make_component("cpu", brand="Intel", model="Core i5-12400F", prices={})
    miss_old = make_component("gpu", brand="MSI", model="RTX 4060", prices={})
    found_fresh = make_component("ram", brand="Kingston", model="Fury Beast", prices={})
    never = make_component("psu", brand="Corsair", model="RM750e", prices={})
    _searched(db, found_old, "citilink", days_ago=2, found=True)
    _searched(db, miss_recent, "citilink", days_ago=1, found=False)  # due in 6 days
    _searched(db, miss_old, "citilink", days_ago=8, found=False)  # due a day ago
    _searched(db, found_fresh, "citilink", days_ago=0.1, found=True)
    _searched(db, never, "regard", days_ago=1, found=True)  # another store's journal

    order = [c.id for c in CitilinkParser(db, fetcher=FakeFetcher()).stale_components()]
    # due: never searched; found 2 days ago; missed 8 days ago = due 1 day ago; found
    # 2 hours ago; missed yesterday = due in 6 days
    assert order == [never.id, found_old.id, miss_old.id, found_fresh.id, miss_recent.id]
    assert NOT_FOUND_RECHECK == timedelta(days=7)


def test_a_store_that_does_not_sell_a_part_no_longer_blocks_the_queue(db, make_component) -> None:
    """The bug of 2026-11-28: parts Regard does not sell were searched first on every run,
    so the run budget never reached the rest of the catalogue."""
    missing = [
        make_component("psu", brand="Corsair", model=f"SF{n}00 Platinum", prices={}) for n in range(1, 4)
    ]
    fetcher = FakeFetcher(default=page(REGARD_NOTHING_FOUND))
    parser = RegardParser(db, fetcher=fetcher)
    parser.settings = parser.settings.model_copy(update={"parser_max_pages_per_run": 2})
    parser.run()
    assert _journal(db, "regard") == {missing[0].id: False, missing[1].id: False}

    # Next run: the part never searched comes first, the two misses wait for their recheck.
    fetcher.requested.clear()
    RegardParser(db, fetcher=fetcher).run()
    assert "SF300" in fetcher.requested[0]
    assert _journal(db, "regard")[missing[2].id] is False


def test_found_parts_are_journaled_as_found(db, make_component) -> None:
    cpu = make_component("cpu", brand="AMD", model="Ryzen 5 5600", mpn="100-100000927BOX", prices={})
    other = make_component("cpu", brand="Intel", model="Core i9-14900K", mpn="BX8071514900K", prices={})
    fetcher = FakeFetcher(default=page(fixture("regard/search_ryzen_5_5600.html")))
    RegardParser(db, fetcher=fetcher).run()
    journal = _journal(db, "regard")
    assert journal[cpu.id] is True
    assert journal[other.id] is False


def test_rate_limited_and_failed_pages_are_not_journaled(db, make_component) -> None:
    make_component("cpu", brand="AMD", model="Ryzen 5 5600", prices={})
    too_many = page("<title>429 Too Many Requests</title>", status=429)

    class AlwaysLimited(FakeFetcher):
        def slow_down(self, url: str, pause_seconds: float) -> float:
            return 0.0

    RegardParser(db, fetcher=AlwaysLimited(default=too_many)).run()
    RegardParser(db, fetcher=FakeFetcher(default=page("x", status=500))).run()
    assert _journal(db, "regard") == {}


def test_citilink_empty_search_twice_is_a_miss(db, make_component) -> None:
    gpu = make_component("gpu", brand="MSI", model="RTX 4060", prices={})
    empty = page("<html><title>Поиск</title><body>nothing</body></html>")
    fetcher = FakeFetcher(default=empty)
    CitilinkParser(db, fetcher=fetcher).run()
    assert len(fetcher.requested) == 2
    assert _journal(db, "citilink") == {gpu.id: False}
