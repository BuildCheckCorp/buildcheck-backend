"""Collect DNS prices on your own computer, in an ordinary visible browser window.

A fallback: dns-shop.ru answers automated clients with an anti-bot challenge.
parsers/dns/parser.py passes it with Obscura and its stealth evasions; if DNS
starts blocking that browser, this script collects the prices instead. It runs on
a home computer and opens a visible window of its own Chromium (Playwright's
build, downloaded into buildcheck-backend/.browsers - no browser of the user is
used or required). It walks the DNS PC-component categories at human pace and
writes a CSV price list for the regular price import (admin panel -> Управление ->
Обновление цен -> Загрузка цен из файла, store "DNS", or
`python -m parsers.feed dns file.csv`).

If DNS shows a check, pass it yourself in the window (the script waits); if DNS
blocks the browser, the script stops.

Rules it follows: robots.txt of the site (wildcards supported), at least
3 seconds between pages, only the listing pages of the configured categories.

Setup and run (from buildcheck-backend, needs uv), see README "DNS prices":
    uv sync --only-group collector
    uv run --no-sync python -m scripts.dns_collect --install-browser
    uv run --no-sync python -m scripts.dns_collect --pages 2
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from parsers.dns.listing import BASE_URL, CARD_SELECTOR, CATEGORY_PATHS, DnsCard, page_url, parse_cards

BACKEND_DIR = Path(__file__).resolve().parent.parent
BROWSERS_DIR = BACKEND_DIR / ".browsers"
DEFAULT_PROFILE = BACKEND_DIR / ".dns-profile"
DEFAULT_OUT_DIR = BACKEND_DIR / "collected"
MIN_DELAY_SECONDS = 3.0
CSV_COLUMNS = ["title", "price", "in_stock", "url", "dns_code"]


def log(message: str) -> None:
    print(message, flush=True)


def use_project_browsers() -> None:
    """Keep Playwright's Chromium inside the project instead of the user-wide cache."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BROWSERS_DIR))


# ---------- robots.txt (Google/RFC 9309 semantics: '*' and '$', longest match wins) ----------


@dataclass
class Robots:
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)

    @classmethod
    def parse(cls, text: str, agent: str = "*") -> Robots:
        """Rules of the group for `agent`, falling back to the '*' group."""
        groups: dict[str, list[tuple[bool, str]]] = {}
        current: list[str] = []
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (part.strip() for part in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if in_rules:
                    current, in_rules = [], False
                current.append(value.lower())
                for name in current:
                    groups.setdefault(name, [])
            elif key in ("allow", "disallow") and current:
                in_rules = True
                if value:  # an empty Disallow allows everything
                    for name in current:
                        groups[name].append((key == "allow", value))
        return cls(groups.get(agent.lower(), groups.get("*", [])))

    @staticmethod
    def _regex(pattern: str) -> re.Pattern[str]:
        anchored = pattern.endswith("$")
        body = re.escape(pattern.rstrip("$")).replace(r"\*", ".*")
        return re.compile(body + ("$" if anchored else ""))

    def allowed(self, url: str) -> bool:
        path = re.sub(r"^https?://[^/]+", "", url) or "/"
        best: tuple[int, bool] | None = None  # (pattern length, allow)
        for allow, pattern in self.rules:
            if self._regex(pattern).match(path):
                candidate = (len(pattern), allow)
                if best is None or candidate > best:  # longer wins; on a tie True (Allow) > False
                    best = candidate
        return True if best is None else best[1]


# ---------- browser ----------


class Browser:
    """A visible Chromium window (Playwright's own build) with a separate profile."""

    def __init__(self, profile: Path, executable: str | None = None) -> None:
        use_project_browsers()
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            options: dict[str, Any] = {
                "headless": False,
                "locale": "ru-RU",
                "timezone_id": "Europe/Moscow",
                "viewport": {"width": 1366, "height": 900},
            }
            if executable:
                options["executable_path"] = executable
            self.context = self._pw.chromium.launch_persistent_context(str(profile), **options)
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        except BaseException:
            self._pw.stop()
            raise

    def goto(self, url: str) -> int | None:
        response = self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        return response.status if response else None

    def count(self, selector: str) -> int:
        return self.page.locator(selector).count()

    def title(self) -> str:
        return self.page.title()

    def html(self) -> str:
        return self.page.content()

    def text(self) -> str:
        return self.page.evaluate("document.body ? document.body.innerText : ''") or ""

    def screenshot(self, path: Path) -> None:
        self.page.screenshot(path=str(path))

    def close(self) -> None:
        try:
            self.context.close()
        finally:
            self._pw.stop()


# ---------- crawl ----------


class Blocked(Exception):
    pass


_BLOCK_MARKERS = ("http 403", "http 401", "403 error", "доступ к сайту", "forbidden")


def looks_blocked(title: str, text: str) -> bool:
    head = f"{title} {text[:400]}".lower()
    return any(marker in head for marker in _BLOCK_MARKERS)


def wait_for_cards(browser: Browser, timeout: float, poll: float = 1.5) -> int:
    """Seconds pass while the page renders - or while a person passes a check in the window."""
    deadline = time.monotonic() + timeout
    while True:
        time.sleep(poll)
        count = browser.count(CARD_SELECTOR)
        if count:
            time.sleep(1.5)  # let prices fill in
            return count
        if looks_blocked(browser.title(), browser.text()):
            raise Blocked(browser.title() or "страница блокировки")
        if time.monotonic() >= deadline:
            return 0


def write_csv(path: Path, cards: list[DnsCard]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(CSV_COLUMNS)
        for card in cards:
            in_stock = "1" if card.in_stock else "0"
            writer.writerow([card.title, card.price or "", in_stock, card.url, card.code or ""])


def dedupe(cards: list[DnsCard]) -> list[DnsCard]:
    seen: dict[str, DnsCard] = {}
    for card in cards:
        seen.setdefault(card.url, card)
    return list(seen.values())


def collect(args: argparse.Namespace) -> int:
    delay = max(MIN_DELAY_SECONDS, args.delay)
    paths = [p for p in CATEGORY_PATHS if not args.only or any(s in p for s in args.only)]
    if not paths:
        log("Нет категорий под фильтр --only")
        return 2
    out = Path(args.out) if args.out else DEFAULT_OUT_DIR / f"dns-{datetime.now():%Y%m%d-%H%M}.csv"
    html_dir = Path(args.save_html) if args.save_html else None
    if html_dir:
        html_dir.mkdir(parents=True, exist_ok=True)

    browser = Browser(Path(args.profile), args.browser)
    cards: list[DnsCard] = []
    last_request = 0.0

    def polite_goto(url: str) -> int | None:
        nonlocal last_request
        wait = delay - (time.monotonic() - last_request)
        if wait > 0:
            time.sleep(wait)
        last_request = time.monotonic()
        return browser.goto(url)

    status = 0
    try:
        robots_status = polite_goto(f"{BASE_URL}/robots.txt")
        robots_text = browser.text()
        if "user-agent" not in robots_text.lower():
            log(f"Не удалось прочитать robots.txt (HTTP {robots_status}) - останавливаюсь")
            return 1
        robots = Robots.parse(robots_text)
        first = True
        known: set[str] = set()
        for path in paths:
            for number in range(1, args.pages + 1):
                url = page_url(BASE_URL + path, number)
                if not robots.allowed(url):
                    log(f"  robots.txt запрещает {url} - пропускаю")
                    break
                http_status = polite_goto(url)
                if first:
                    log("Если в окне браузера появилась проверка - пройдите её, жду до 2 минут")
                count = wait_for_cards(browser, timeout=120 if first else 30)
                first = False
                if html_dir:
                    name = path.strip("/").split("/")[-1]
                    (html_dir / f"{name}-p{number}.html").write_text(browser.html(), encoding="utf-8")
                page_cards = parse_cards(browser.html()) if count else []
                fresh = [c for c in page_cards if c.url not in known]
                known.update(c.url for c in page_cards)
                log(f"{url}: HTTP {http_status}, карточек {len(page_cards)}, новых {len(fresh)}")
                cards.extend(fresh)
                if not page_cards or not fresh:
                    break  # past the last page, or the site ignored ?page=
    except Blocked as exc:
        log(f"DNS заблокировал браузер ({exc}) - останавливаюсь.")
        status = 1
        if html_dir:
            browser.screenshot(html_dir / "blocked.png")
    except KeyboardInterrupt:
        log("Прервано - сохраняю то, что успел собрать")
        status = 130
    finally:
        browser.close()

    cards = dedupe(cards)
    if not cards:
        log("Не собрано ни одной карточки, файл не записан")
        return status or 1
    write_csv(out, cards)
    priced = sum(1 for c in cards if c.price)
    log(f"Готово: {len(cards)} товаров ({priced} с ценой) -> {out}")
    log("Загрузить: админка -> Парсеры -> Импорт цен -> магазин DNS")
    return status


def install_browser() -> int:
    """Download Playwright's Chromium into .browsers (once, ~150 MB)."""
    use_project_browsers()
    return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Сбор цен DNS в видимом окне браузера -> CSV для импорта цен")
    p.add_argument("--install-browser", action="store_true", help="скачать Chromium в .browsers и выйти")
    p.add_argument("--browser", help="путь к другому Chromium-браузеру (по умолчанию свой Chromium)")
    p.add_argument("--profile", default=str(DEFAULT_PROFILE), help="отдельный профиль браузера")
    p.add_argument("--pages", type=int, default=2, help="страниц на категорию (по 24 товара)")
    p.add_argument("--delay", type=float, default=MIN_DELAY_SECONDS, help="секунд между страницами, >= 3")
    p.add_argument("--only", nargs="*", help="части адресов категорий: processory videokarty ...")
    p.add_argument("--out", help="файл CSV (по умолчанию collected/dns-<дата>.csv)")
    p.add_argument("--save-html", help="папка для сохранения страниц (отладка разметки)")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_arg_parser().parse_args(argv)
    if args.install_browser:
        return install_browser()
    return collect(args)


if __name__ == "__main__":
    raise SystemExit(main())
