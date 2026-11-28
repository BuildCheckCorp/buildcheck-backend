"""Polite page fetching shared by all parsers: robots.txt, rate limiting, optional browser."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from app.config import Settings, get_settings

log = logging.getLogger("parsers.http")

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


MAX_DELAY_SECONDS = 30.0
MAX_PAUSE_SECONDS = 120.0
DEFAULT_RATE_LIMIT_PAUSE = 30.0
# How long a rendered page may take to complete its content (see Fetcher.get, ready_condition).
READY_TIMEOUT_MS = 10_000


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After in seconds (only the delta-seconds form is used; dates are rare)."""
    try:
        seconds = float((value or "").strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


class FetchError(Exception):
    """The page could not be retrieved (network error, timeout, robots.txt)."""


class PageTimeout(FetchError):
    """The page did not even start loading in time (the site was slow at that moment)."""


class RobotsDisallowed(FetchError):
    """robots.txt of the site forbids this URL."""


@dataclass
class FetchResult:
    url: str
    status: int
    html: str
    # Seconds from a Retry-After header, when the site sent one.
    retry_after: float | None = None


class Fetcher:
    """Downloads pages for one parser run.

    - at most one request per `parser_delay_seconds` to the same host;
    - consults robots.txt when `parser_respect_robots` is on;
    - `browser=True` renders the page in Obscura (for JS-driven sites): the fetcher starts
      it for the run (parsers/obscura.py) or connects to `cdp_url`, and installs the
      playwright-stealth evasions (parsers/stealth.py) in the context;
    - a block is returned to the parser as-is and ends up in the error journal.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        sleep: Any = time.sleep,
        cdp_url: str | None = None,
    ) -> None:
        """`cdp_url`: an already running Obscura to use instead of starting one."""
        self.settings = settings or get_settings()
        self.cdp_url = cdp_url or None
        self.user_agent = self.settings.parser_user_agent or DEFAULT_USER_AGENT
        self._sleep = sleep
        self._last_request: dict[str, float] = {}
        # Interval raised after the site answered 429 (see slow_down()).
        self._extra_delay: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": self.user_agent, "Accept-Language": "ru-RU,ru;q=0.9"})
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        # False when the context is the CDP server's default one: it is not ours to close.
        self._own_context = True
        # Obscura started by this fetcher (no cdp_url); stopped in close().
        self._obscura: Any = None
        # Why Obscura could not be started: later pages fail at once instead of retrying.
        self._obscura_error: str | None = None

    # ---- politeness ----

    def slow_down(self, url: str, pause_seconds: float) -> float:
        """The site asked us to slow down (HTTP 429): wait, then keep a longer interval.

        The per-host interval doubles each time, up to MAX_DELAY_SECONDS, and
        stays raised for the rest of the run. Returns the seconds actually waited.
        """
        host = urlsplit(url).netloc
        current = self._extra_delay.get(host, float(self.settings.parser_delay_seconds))
        self._extra_delay[host] = min(MAX_DELAY_SECONDS, current * 2)
        pause = max(1.0, min(MAX_PAUSE_SECONDS, pause_seconds))
        self._sleep(pause)
        self._last_request[host] = time.monotonic()
        return pause

    def delay_for(self, host: str) -> float:
        return self._extra_delay.get(host, float(self.settings.parser_delay_seconds))

    def _throttle(self, host: str) -> None:
        delay = self.delay_for(host)
        last = self._last_request.get(host)
        if last is not None:
            wait = delay - (time.monotonic() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = time.monotonic()

    def allowed_by_robots(self, url: str) -> bool:
        if not self.settings.parser_respect_robots:
            return True
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._robots:
            self._robots[host] = self._load_robots(host)
        robots = self._robots[host]
        return True if robots is None else robots.can_fetch(self.user_agent, url)

    def _load_robots(self, host: str) -> RobotFileParser | None:
        """Parsed robots.txt, or None when the site has none (everything allowed)."""
        self._throttle(urlsplit(host).netloc)
        parser = RobotFileParser()
        try:
            response = self._session.get(f"{host}/robots.txt", timeout=self.settings.parser_timeout_seconds)
        except requests.RequestException as exc:
            log.warning("robots.txt of %s is unreachable (%s): treating the site as closed", host, exc)
            parser.disallow_all = True
            return parser
        if response.status_code in (401, 403):
            parser.disallow_all = True
        elif response.status_code >= 400:
            return None
        else:
            parser.parse(response.text.splitlines())
        return parser

    # ---- fetching ----

    def get(
        self,
        url: str,
        browser: bool = False,
        wait_selector: str | None = None,
        expand_selector: str | None = None,
        ready_condition: str | None = None,
    ) -> FetchResult:
        """Download a page.

        `ready_condition` (browser mode): a JavaScript expression that becomes true when
        the rendered content is complete (every product card shows its price); the page
        is given up to READY_TIMEOUT_MS more for it after rendering and scrolling.

        `wait_selector` (browser mode): CSS selector of the content the caller
        is after; the page is given time to render it before the HTML is taken.
        `expand_selector` (browser mode): a button that loads the rest of that content
        ("Все характеристики"); it is clicked and the page is given time to add more
        `wait_selector` elements.
        """
        if not self.allowed_by_robots(url):
            raise RobotsDisallowed(f"robots.txt запрещает адрес {url}")
        self._throttle(urlsplit(url).netloc)
        if browser and self.settings.parser_use_browser:
            return self._get_with_browser(url, wait_selector, expand_selector, ready_condition)
        try:
            response = self._session.get(url, timeout=self.settings.parser_timeout_seconds)
        except requests.RequestException as exc:
            raise FetchError(f"ошибка сети: {type(exc).__name__}: {exc}") from exc
        if "charset" not in response.headers.get("content-type", "").lower():
            # requests assumes ISO-8859-1 for text/html without a charset, which garbles Cyrillic
            response.encoding = response.apparent_encoding or "utf-8"
        return FetchResult(
            url=response.url,
            status=response.status_code,
            html=response.text,
            retry_after=parse_retry_after(response.headers.get("retry-after")),
        )

    def _get_with_browser(
        self,
        url: str,
        wait_selector: str | None = None,
        expand_selector: str | None = None,
        ready_condition: str | None = None,
    ) -> FetchResult:
        try:
            context = self._browser_context()
            page = context.new_page()
            try:
                timeout_ms = int(self.settings.parser_timeout_seconds * 1000)
                response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                status = response.status if response else 0
                if status == 429:
                    # Do not wait for content that the site has refused to give.
                    headers = response.headers if response else {}
                    return FetchResult(
                        url=page.url,
                        status=status,
                        html=page.content(),
                        retry_after=parse_retry_after(headers.get("retry-after")),
                    )
                rendered = self._let_page_render(page, wait_selector)
                if rendered and status in (401, 403):
                    # The first answer was an anti-bot challenge (DNS: 401), its script passed
                    # and the page went on to render the wanted content: that is a success.
                    log.info("%s: HTTP %d challenge passed, content rendered", url, status)
                    status = 200
                if rendered and expand_selector and wait_selector:
                    self._expand(page, expand_selector, wait_selector)
                if rendered and ready_condition:
                    self._wait_until_ready(page, ready_condition)
                html = self._settled_content(page, wait_selector)
                return FetchResult(url=page.url, status=status, html=html)
            finally:
                page.close()
        except FetchError:
            raise
        except Exception as exc:  # noqa: BLE001 - Playwright raises many error types
            if type(exc).__name__ == "TimeoutError" and "Page.goto" in str(exc):
                seconds = self.settings.parser_timeout_seconds
                raise PageTimeout(
                    f"страница не открылась за {seconds:.0f} с (сайт отвечал медленно)"
                ) from exc
            raise FetchError(
                f"браузер не смог открыть страницу: {type(exc).__name__}: {str(exc)[:200]}"
            ) from exc

    @staticmethod
    def _settled_content(page: Any, wait_selector: str | None, attempts: int = 3) -> str:
        """page.content(), waiting out a navigation that is still going on: after its
        challenge DNS sometimes reloads the page once more, and the HTML cannot be read
        until the new document has loaded (and rendered the wanted content again)."""
        for attempt in range(1, attempts + 1):
            try:
                return page.content()
            except Exception as exc:  # noqa: BLE001 - Playwright raises many error types
                if "navigating" not in str(exc) or attempt == attempts:
                    raise
                log.info("%s: page is still navigating, waiting (%d)", page.url, attempt)
                page.wait_for_load_state("domcontentloaded", timeout=15_000)
                if wait_selector:
                    try:
                        page.wait_for_selector(wait_selector, timeout=12_000, state="attached")
                    except Exception:  # noqa: BLE001 - the caller judges an empty page
                        pass
        raise AssertionError("unreachable")

    @staticmethod
    def _expand(page: Any, expand_selector: str, wait_selector: str) -> bool:
        """Click `expand_selector` and wait until more `wait_selector` elements appear.
        False when there was no such button or nothing was added: the caller gets the
        page as it is and decides whether the collapsed content is enough."""
        try:
            before = page.locator(wait_selector).count()
            page.click(expand_selector, timeout=5000)
            page.wait_for_function(
                "([selector, count]) => document.querySelectorAll(selector).length > count",
                arg=[wait_selector, before],
                timeout=10_000,
            )
            page.wait_for_timeout(500)  # the rest of the batch
            return True
        except Exception as exc:  # noqa: BLE001 - Playwright raises many error types
            log.warning("%s: content not expanded: %s", page.url, str(exc)[:200])
            return False

    @staticmethod
    def _wait_until_ready(page: Any, ready_condition: str) -> bool:
        """Give the page time to finish its content (prices of cards added by scrolling).
        False on timeout: the caller gets the page as it is and judges each card."""
        try:
            page.wait_for_function(ready_condition, timeout=READY_TIMEOUT_MS, polling=250)
            return True
        except Exception as exc:  # noqa: BLE001 - Playwright raises many error types
            log.info(
                "%s: content still incomplete after %d ms: %s", page.url, READY_TIMEOUT_MS, str(exc)[:120]
            )
            return False

    @staticmethod
    def _let_page_render(page: Any, wait_selector: str | None) -> bool:
        """Wait for client-side rendering: the wanted content, then lazy-loaded rows.
        True when `wait_selector` was given and appeared."""
        found = False
        if wait_selector:
            try:
                page.wait_for_selector(wait_selector, timeout=12_000, state="attached")
                found = True
            except Exception:  # noqa: BLE001 - absent content is the parser's call (empty / blocked page)
                page.wait_for_timeout(1000)
                return False
        else:
            page.wait_for_timeout(4000)
        # Listings render further rows only when scrolled into view.
        for _ in range(6):
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(350)
        return found

    def _browser_context(self) -> Any:
        if self._context is None:
            from playwright.sync_api import sync_playwright

            cdp_url = self.cdp_url or self._start_obscura()
            self._playwright = sync_playwright().start()
            try:
                # Obscura speaks CDP, so Playwright talks to it as to a Chromium.
                self._browser = self._playwright.chromium.connect_over_cdp(cdp_url, timeout=30_000)
            except Exception:
                # A started Playwright left behind would break every later page of the run.
                self._playwright.stop()
                self._playwright = None
                raise
            options: dict[str, Any] = {
                "locale": "ru-RU",
                "timezone_id": "Europe/Moscow",
                "viewport": {"width": 1366, "height": 900},
            }
            # The browser keeps its own User-Agent unless one is configured explicitly:
            # a string that contradicts the real engine version makes sites serve
            # degraded pages (observed on Citilink with Chromium).
            if self.settings.parser_user_agent:
                options["user_agent"] = self.settings.parser_user_agent
            try:
                self._context = self._browser.new_context(**options)
            except Exception:
                # Some CDP servers expose only their default context.
                if not self._browser.contexts:
                    raise
                log.info("CDP server %s: new context refused, using the default one", cdp_url)
                self._context = self._browser.contexts[0]
                self._own_context = False
            from parsers.stealth import apply_stealth, build_stealth

            apply_stealth(self._context, build_stealth(user_agent=self.settings.parser_user_agent or None))
        return self._context

    def _start_obscura(self) -> str:
        """CDP URL of the Obscura started for this run; FetchError if it cannot run."""
        if self._obscura_error:
            raise FetchError(self._obscura_error)
        if self._obscura is None:
            from parsers.obscura import ObscuraError, ObscuraServer

            server = ObscuraServer(
                self.settings.parser_obscura_path, user_agent=self.settings.parser_user_agent or None
            )
            try:
                server.start()
            except ObscuraError as exc:
                self._obscura_error = f"браузер Obscura не запущен: {exc}"
                raise FetchError(self._obscura_error) from exc
            self._obscura = server
        return self._obscura.url

    def close(self) -> None:
        for resource, method in (
            (self._context if self._own_context else None, "close"),
            # For connect_over_cdp this only disconnects: the external browser keeps running.
            (self._browser, "close"),
            (self._playwright, "stop"),
        ):
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception:  # noqa: BLE001
                    log.debug("failed to close %r", resource, exc_info=True)
        self._context = self._browser = self._playwright = None
        self._own_context = True
        if self._obscura is not None:
            self._obscura.stop()
            self._obscura = None
        self._obscura_error = None
        self._session.close()
