"""Common parser pipeline: fetch -> parse -> normalize -> save.

A store parser subclasses `BaseParser`, sets `store`, and implements
`start_urls()` and `parse()`. Everything else (politeness, journal, error
isolation, saving offers) is inherited. See parsers/registry.py for how a new
store is plugged in.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import Component, Offer, ParserError, ParserRun, StoreSearch
from parsers.http import DEFAULT_RATE_LIMIT_PAUSE, Fetcher, FetchError, FetchResult, PageTimeout
from parsers.normalizer import NormalizationError, NormalizedOffer, Normalizer, RawOffer, SkipOffer
from parsers.snapshots import SnapshotKind, SnapshotStore

log = logging.getLogger("parsers")

# 429 is not here: "too many requests" is a request to slow down, handled by RateLimited.
BLOCK_STATUSES = {401, 403, 451, 503}
# How many times one page is tried again (after a 429, or a search page that came back empty).
MAX_RETRIES_PER_PAGE = 1
BLOCK_MARKERS = (
    "captcha",
    "http 403",
    "доступ ограничен",
    "доступ запрещен",
    "доступ запрещён",
    "похоже, нет соединения",
    "подтвердите, что вы не робот",
    "проверка браузера",
    "antibot",
    "qrator",
)
# "Too many requests" served as a page: paused and retried like HTTP 429, not a block.
RATE_LIMIT_URL_MARKERS = ("/waf/captcha",)
RATE_LIMIT_MARKERS = ("допустимое количество запросов",)
# A part the store did not have is searched for again this long after the last try.
NOT_FOUND_RECHECK = timedelta(days=7)


class ParserBlocked(Exception):
    """The store refused to serve the page (anti-bot page, captcha, 403...)."""


class RateLimited(FetchError):
    """HTTP 429: the store asks to send requests less often."""

    def __init__(self, retry_after: float | None) -> None:
        super().__init__("магазин просит реже отправлять запросы (HTTP 429)")
        self.retry_after = retry_after


class BaseParser(ABC):
    store: ClassVar[str]
    title: ClassVar[str]
    # Render pages in Obscura (with stealth evasions) instead of plain HTTP.
    needs_browser: ClassVar[bool] = False
    # CSS selector of a product card: in browser mode the page is given time to render it.
    wait_selector: ClassVar[str | None] = None
    # JavaScript expression, true when the rendered page is complete (browser mode).
    ready_condition: ClassVar[str | None] = None
    # Stop the whole run after the first block instead of hammering the site.
    stop_on_block: ClassVar[bool] = True

    def __init__(
        self,
        db: Session,
        fetcher: Fetcher | None = None,
        normalizer: Normalizer | None = None,
        settings: Settings | None = None,
        snapshots: SnapshotStore | None = None,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self.fetcher = fetcher or Fetcher(self.settings, cdp_url=self.settings.parser_cdp_url or None)
        self.normalizer = normalizer or Normalizer(db)
        self.snapshots = snapshots if snapshots is not None else SnapshotStore.from_settings(self.settings)
        self._run_id: int | None = None
        # The last page fetched (for a snapshot when it then fails to parse).
        self._last_result: FetchResult | None = None
        # Search URL -> catalogue components it looks for (see search_urls()).
        self._search_targets: dict[str, list[int]] = {}
        self._best: dict[int, tuple[bool, Decimal]] = {}

    # ---- store-specific part ----

    @abstractmethod
    def start_urls(self) -> list[str]:
        """Pages to visit during a run (listing pages, most useful first)."""

    @abstractmethod
    def parse(self, html: str, url: str) -> list[RawOffer]:
        """Extract raw offers from a page. Must not touch the network or the database."""

    def stale_components(self) -> list[Component]:
        """Catalogue components in search order (for parsers that search per product).

        1. never searched in this store (among them: no price, then a demo price, then the
           oldest real price);
        2. then by when the search is due: a part found is due when it was last searched,
           a part the store did not have only NOT_FOUND_RECHECK later.
        """
        due = case(
            (StoreSearch.found.is_(True), StoreSearch.searched_at),
            else_=StoreSearch.searched_at + NOT_FOUND_RECHECK,
        )
        return list(
            self.db.scalars(
                select(Component)
                .outerjoin(Offer, (Offer.component_id == Component.id) & (Offer.store == self.store))
                .outerjoin(
                    StoreSearch,
                    (StoreSearch.component_id == Component.id) & (StoreSearch.store == self.store),
                )
                .order_by(
                    StoreSearch.searched_at.is_(None).desc(),
                    due.asc().nulls_last(),
                    Offer.is_demo.desc().nulls_first(),
                    Offer.updated_at.asc(),
                    Component.id,
                )
            )
        )

    def search_urls(self, url_for: Callable[[Component], str]) -> list[str]:
        """Search URLs of `stale_components()`, remembering which component each one is for
        (the journal in store_searches is written when the page has been looked at)."""
        urls: list[str] = []
        self._search_targets = {}
        for component in self.stale_components():
            url = url_for(component)
            if url not in self._search_targets:
                urls.append(url)
            self._search_targets.setdefault(url, []).append(component.id)
        return urls

    def _mark_searched(self, component_ids: list[int], found: set[int] | None = None) -> None:
        """Record the search: `found` holds the ids the store had (all of them when None)."""
        if not component_ids:
            return
        now = datetime.now(UTC)
        rows = [
            {
                "component_id": cid,
                "store": self.store,
                "searched_at": now,
                "found": found is None or cid in found,
            }
            for cid in dict.fromkeys(component_ids)
        ]
        stmt = pg_insert(StoreSearch).values(rows)
        self.db.execute(
            stmt.on_conflict_do_update(
                index_elements=[StoreSearch.component_id, StoreSearch.store],
                set_={"searched_at": stmt.excluded.searched_at, "found": stmt.excluded.found},
            )
        )
        self.db.commit()

    def _page_searched(self, url: str, also_found: set[int] | None = None) -> None:
        """The search page `url` was read: its components were found or not."""
        ids = self._search_targets.get(url, []) + sorted(also_found or ())
        self._mark_searched(ids, found=set(self._best))

    def next_page_url(self, html: str, url: str) -> str | None:
        """URL of the next listing page, if the parser wants to follow pagination."""
        return None

    def found_nothing(self, html: str, url: str) -> bool:
        """The store says outright that the search has no results ("Ничего не найдено"):
        a definite answer, not a throttled page, so it is neither retried nor saved."""
        return False

    def empty_page_is_error(self, url: str) -> bool:
        """Is a page without products a problem? Listings: yes (layout changed).
        Search pages: no - the store simply does not sell that model."""
        return "/search" not in url

    def looks_blocked(self, status: int, html: str) -> bool:
        """True when the response is an anti-bot / error page rather than content."""
        if status in BLOCK_STATUSES and len(html) < 20_000:
            return True
        head = html[:3000].lower()
        return len(html) < 20_000 and any(marker in head for marker in BLOCK_MARKERS)

    # ---- pipeline steps ----

    def looks_rate_limited(self, status: int, html: str, final_url: str) -> bool:
        """True for "too many requests", also when it comes as a captcha page with any status
        (Citilink redirects to /waf/captcha/show/, a page over 100 KB with fonts inlined)."""
        if status == 429 or any(marker in final_url for marker in RATE_LIMIT_URL_MARKERS):
            return True
        # The whole page: the text comes after the inlined fonts.
        return any(marker in html for marker in RATE_LIMIT_MARKERS)

    def fetch(self, url: str) -> str:
        """Download a page; raises FetchError or ParserBlocked."""
        self._last_result = None
        extra = {"ready_condition": self.ready_condition} if self.ready_condition else {}
        result = self.fetcher.get(url, browser=self.needs_browser, wait_selector=self.wait_selector, **extra)
        if self.looks_rate_limited(result.status, result.html, result.url or ""):
            exc: FetchError = RateLimited(result.retry_after)
            self.snapshot("rate_limit", url, str(exc), result)
            raise exc
        if self.looks_blocked(result.status, result.html):
            message = f"магазин не отдал страницу (HTTP {result.status}, защита от ботов)"
            self.snapshot("blocked", url, message, result)
            raise ParserBlocked(message)
        if result.status >= 400:
            self.snapshot("http_error", url, f"HTTP {result.status}", result)
            raise FetchError(f"HTTP {result.status}")
        self._last_result = result
        return result.html

    def snapshot(self, kind: SnapshotKind, url: str, message: str, result: FetchResult | None = None) -> None:
        """Save an unexpected response for the admin panel (once per kind of problem)."""
        if self.snapshots is None:
            return
        result = result or self._last_result
        if result is None:
            return
        self.snapshots.record(
            store=self.store,
            kind=kind,
            url=url,
            html=result.html,
            status=result.status,
            final_url=result.url or url,
            message=message,
            run_id=self._run_id,
        )

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        """Match a raw offer with a catalogue component; raises NormalizationError / SkipOffer."""
        return self.normalizer.normalize(raw)

    def save(self, offer: NormalizedOffer) -> Offer:
        """Insert or update the store's offer for the component. Marks the price as real."""
        row = self.db.scalar(
            select(Offer).where(Offer.component_id == offer.component_id, Offer.store == offer.store)
        )
        if row is None:
            row = Offer(component_id=offer.component_id, store=offer.store)
            self.db.add(row)
        row.price = offer.price
        row.in_stock = offer.in_stock
        row.url = offer.url
        row.is_demo = False
        row.updated_at = datetime.now(UTC)
        self.db.flush()
        return row

    # ---- orchestration ----

    def run(self, run: ParserRun | None = None, trigger: str = "manual") -> ParserRun:
        """Execute a full update for the store and record it in the journal.

        Never raises: any failure is written to `parser_errors`, and the offers
        saved before the failure stay in place (the site keeps showing the last
        known prices).
        """
        if run is None:
            run = ParserRun(store=self.store, trigger=trigger)
            self.db.add(run)
        run.status = "running"
        run.started_at = datetime.now(UTC)
        run.items_processed = 0
        run.errors_count = 0
        self.db.commit()
        self._run_id = run.id

        # Best offer saved per component in this run: several cards (OEM/BOX
        # variants, repeated listings) may match one component; the last one must not win.
        self._best: dict[int, tuple[bool, Decimal]] = {}
        pages_ok = 0
        blocked = False
        retries: dict[str, int] = {}

        def retry_later(url: str, front: bool) -> bool:
            """Give a page one more chance (not counted against the page budget)."""
            if retries.get(url, 0) >= MAX_RETRIES_PER_PAGE:
                return False
            retries[url] = retries.get(url, 0) + 1
            visited.discard(url)
            if front:
                queue.insert(0, url)
            else:
                queue.append(url)
            return True

        try:
            queue = list(self.start_urls())
            visited: set[str] = set()
            # 0 or less = no limit: the whole queue is gone through.
            max_pages = int(self.settings.parser_max_pages_per_run)
            while queue and (max_pages <= 0 or len(visited) < max_pages):
                url = queue.pop(0)
                if url in visited:
                    continue
                visited.add(url)
                try:
                    html = self.fetch(url)
                except RateLimited as exc:
                    # Honour the request: pause, keep a longer interval, try the page again once.
                    if retry_later(url, front=True):
                        waited = self.fetcher.slow_down(url, exc.retry_after or DEFAULT_RATE_LIMIT_PAUSE)
                        log.info("%s: HTTP 429, paused %.0f s, slowing down", self.store, waited)
                    else:
                        self._error(run, str(exc), url)
                    continue
                except ParserBlocked as exc:
                    self._error(run, str(exc), url)
                    blocked = True
                    if self.stop_on_block:
                        break
                    continue
                except PageTimeout as exc:
                    # The site was slow for a moment: try the page once more at the end of the run.
                    if not retry_later(url, front=False):
                        self._error(run, str(exc), url)
                    continue
                except FetchError as exc:
                    self._error(run, str(exc), url)
                    continue
                pages_ok += 1
                try:
                    raw_offers = self.parse(html, url)
                except Exception as exc:  # noqa: BLE001 - a layout change must not kill the run
                    message = f"не удалось разобрать страницу: {type(exc).__name__}: {exc}"
                    self.snapshot("parse_error", url, message)
                    self._error(run, message, url)
                    continue
                if not raw_offers:
                    if self.empty_page_is_error(url):
                        message = "на странице не найдено ни одного товара (изменилась вёрстка?)"
                        self.snapshot("empty", url, message)
                        self._error(run, message, url)
                    elif self.found_nothing(html, url):
                        self._page_searched(url)  # the store does not sell this model
                    else:
                        # A search that shows nothing at all (not even unrelated items) is
                        # usually a page served while the site is throttling: try it again
                        # at the end of the run; empty twice = not sold.
                        self.snapshot("empty", url, "поиск не показал ни одного товара, повтор в конце")
                        if not retry_later(url, front=False):
                            self._page_searched(url)
                    continue
                saved_before = set(self._best)
                self._process(run, raw_offers)
                # The searched parts, plus any other catalogue part the page had a price for.
                self._page_searched(url, also_found=set(self._best) - saved_before)
                follow = self.next_page_url(html, url)
                if follow:
                    queue.append(follow)
        except Exception as exc:  # noqa: BLE001
            log.exception("parser %s crashed", self.store)
            self.db.rollback()
            self._error(run, f"внутренняя ошибка парсера: {type(exc).__name__}: {exc}", None)
        finally:
            self.fetcher.close()

        if run.items_processed == 0 and (blocked or pages_ok == 0 or run.errors_count > 0):
            run.status = "failed"
        elif run.errors_count > 0:
            run.status = "partial"
        else:
            run.status = "success"
        run.finished_at = datetime.now(UTC)
        self.db.commit()
        log.info(
            "%s: %s, offers saved: %d, errors: %d",
            self.store,
            run.status,
            run.items_processed,
            run.errors_count,
        )
        return run

    def _process(self, run: ParserRun, raw_offers: list[RawOffer]) -> None:
        for raw in raw_offers:
            try:
                offer = self.normalize(raw)
            except SkipOffer:
                continue
            except NormalizationError as exc:
                self._error(run, str(exc), raw.url or None)
                continue
            # In stock beats out of stock, then the lower price wins.
            rank = (offer.in_stock, -offer.price)
            previous = self._best.get(offer.component_id)
            if previous is not None and previous >= rank:
                continue
            try:
                self.save(offer)
                if previous is None:
                    run.items_processed += 1
                self._best[offer.component_id] = rank
                self.db.commit()
            except Exception as exc:  # noqa: BLE001
                self.db.rollback()
                self._error(run, f"не удалось сохранить предложение: {type(exc).__name__}: {exc}", raw.url)

    def _error(self, run: ParserRun, message: str, url: str | None) -> None:
        log.warning("%s: %s (%s)", self.store, message, url)
        self.db.add(ParserError(run_id=run.id, message=message[:2000], url=url[:1000] if url else None))
        run.errors_count += 1
        self.db.commit()
