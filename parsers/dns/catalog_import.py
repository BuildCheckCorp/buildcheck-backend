"""Catalogue from DNS, two ways:

* into a file (seed/dns_catalog.json, the seed catalogue format plus colour and variant
  group) that is loaded into any database later: `collect`, then `load`;
* straight into the database from the admin panel (POST /api/admin/catalog/import): the
  parser worker runs `run_catalog_import`, the result is a run with trigger "catalog".

    python -m parsers.dns.catalog_import collect                  # 3 listing pages per DNS section
    python -m parsers.dns.catalog_import collect --pages 0        # every page (thousands of products, hours)
    python -m parsers.dns.catalog_import collect --category gpu --pages 5
    python -m parsers.dns.catalog_import load                     # file -> database
    python -m parsers.dns.catalog_import load --dry-run           # what would be added, write nothing

`collect` needs no database: it walks the DNS listings of every category (popular first),
opens the full characteristics page of each product ("Все характеристики"), maps it onto
the catalogue specs (parsers/dns/specs.py) and appends it to the file (default
seed/dns_catalog.json) with its DNS price and link. The file is saved after every
product, so an interrupted run loses nothing; a repeated run skips every product the file
already holds (and those already rejected), so after new hardware comes out it only opens
the new products. A product whose page lacks what the compatibility rules need is
rejected with the reason (the "skipped" part of the file), never filled with guesses.

Colour versions of one product are separate entries sharing `variant_group`.

`load` adds to the database the entries it does not know yet (same part code or same
brand + model; a colourless entry is also matched like the price parser matches a store
title, so "Ryzen 7 5700X OEM" finds the demo "Ryzen 7 5700X"). Added components are real
(is_demo=false) and get the DNS price from the file.

Pages are rendered in Obscura like the DNS price parser (parsers/http.py).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Component, Offer, ParserError, ParserRun
from parsers.dns.listing import (
    BASE_URL,
    CARD_SELECTOR,
    DnsCard,
    characteristics_url,
    page_url,
    parse_cards,
)
from parsers.dns.specs import (
    EXPAND_SELECTOR,
    SPEC_SELECTOR,
    NotImportable,
    build_component,
    parse_characteristics,
)
from parsers.http import Fetcher, FetchError
from parsers.normalizer import Normalizer, model_key, normalize_mpn, parse_price
from parsers.snapshots import SnapshotStore

log = logging.getLogger("parsers.dns.catalog_import")

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "seed" / "dns_catalog.json"

# (catalogue category, DNS listing). Coolers and storage come from several DNS sections.
IMPORT_SECTIONS: list[tuple[str, str]] = [
    ("cpu", "/catalog/17a899cd16404e77/processory/"),
    ("motherboard", "/catalog/17a89a0416404e77/materinskie-platy/"),
    ("ram", "/catalog/17a89a3916404e77/operativnaa-pamat-dimm/"),
    ("gpu", "/catalog/17a89aab16404e77/videokarty/"),
    ("psu", "/catalog/17a89c2216404e77/bloki-pitania/"),
    ("case", "/catalog/17a89c5616404e77/korpusa/"),
    ("cooler", "/catalog/17a9cc2d16404e77/kulery-dla-processorov/"),
    ("cooler", "/catalog/17a9cc9816404e77/sistemy-zidkostnogo-ohlazdenia/"),
    ("storage", "/catalog/dd58148920724e77/ssd-m2-nakopiteli/"),
    ("storage", "/catalog/8a9ddfba20724e77/ssd-nakopiteli/"),
    ("storage", "/catalog/17a8914916404e77/zestkie-diski-35/"),
]
CATEGORIES = tuple(dict.fromkeys(category for category, _ in IMPORT_SECTIONS))

LISTING_WAIT = f"{CARD_SELECTOR} .product-buy__price"
# A run stops when DNS refuses this many pages in a row: it is blocking, not a bad page.
MAX_FAILURES_IN_A_ROW = 5


class ImportBlocked(RuntimeError):
    """DNS stopped giving pages; what was collected before stays in the file."""


# ---- the file ----


@dataclass
class CatalogFile:
    """seed/dns_catalog.json: {"updated_at", "components": [...], "skipped": {url: reason}}."""

    path: Path
    components: list[dict[str, Any]] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path) -> CatalogFile:
        if not path.exists():
            return cls(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(path, data.get("components", []), data.get("skipped", {}))

    def save(self) -> None:
        data = {
            "source": "dns-shop.ru",
            "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "components": self.components,
            "skipped": self.skipped,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)  # a crash mid-write never leaves half a file

    def urls(self) -> set[str]:
        return {c["url"] for c in self.components} | set(self.skipped)


# ---- collect: DNS -> file ----


@dataclass
class CollectReport:
    added: list[str] = field(default_factory=list)
    in_file: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    failed: list[str] = field(default_factory=list)
    stopped: str | None = None


class CatalogCollector:
    def __init__(
        self,
        fetcher: Fetcher,
        file: CatalogFile,
        pages: int = 3,
        limit: int = 0,
        known_urls: set[str] | frozenset[str] = frozenset(),
        refresh: bool = False,
        snapshots: SnapshotStore | None = None,
        run_id: int | None = None,
    ) -> None:
        self.fetcher = fetcher
        self.snapshots = snapshots
        self.run_id = run_id
        self.file = file
        self.pages = pages  # 0 = until the listing ends
        self.limit = limit  # 0 = no limit on new products
        self.report = CollectReport()
        self._failures_in_a_row = 0
        # known_urls: DNS links the database already has an offer for (import to the database).
        # refresh: products of the file are opened again and their entries replaced, the
        # rejected ones retried (after the mapping in specs.py has been improved).
        self._seen_urls = set(known_urls) if refresh else file.urls() | set(known_urls)
        self._mpn_urls = {normalize_mpn(c["mpn"]): c["url"] for c in file.components}
        self._brands = _known_brands(file)

    def run(self, categories: list[str] | None = None) -> CollectReport:
        wanted = set(categories or CATEGORIES)
        try:
            for category, path in IMPORT_SECTIONS:
                if category in wanted:
                    self._collect_section(category, BASE_URL + path)
                    if self._limit_reached():
                        break
        except ImportBlocked as exc:
            self.report.stopped = str(exc)
        return self.report

    def _collect_section(self, category: str, url: str) -> None:
        number = 1
        while not self.pages or number <= self.pages:
            listing = page_url(url, number)
            html = self._get(listing, LISTING_WAIT)
            if html is None:
                # One broken page is not the end of the section; DNS refusing every page
                # stops the run in _get (MAX_FAILURES_IN_A_ROW).
                self.report.failed.append(listing)
                number += 1
                continue
            cards = parse_cards(html)
            if not cards:
                log.info("%s: no cards on %s, section done", category, listing)
                return
            log.info("%s: page %d, %d cards", category, number, len(cards))
            for card in cards:
                self._collect_card(category, card)
                if self._limit_reached():
                    return
            number += 1

    def _collect_card(self, category: str, card: DnsCard) -> None:
        if card.url in self._seen_urls:
            self.report.in_file += 1
            return
        self._seen_urls.add(card.url)
        price = parse_price(card.price)
        if card.sold_out or price is None:
            # not remembered: it is looked at again once it is on sale
            self.report.skipped["нет цены (нет в продаже)"] += 1
            return
        html = self._get(characteristics_url(card.url), SPEC_SELECTOR, EXPAND_SELECTOR)
        if html is None:
            self.report.failed.append(card.url)
            return
        try:
            draft = build_component(category, parse_characteristics(html), card.title, self._brands)
        except NotImportable as exc:
            self.report.skipped[str(exc)] += 1
            log.info("skip %s: %s", card.title, exc)
            self._drop(card.url)
            self.file.skipped[card.url] = str(exc)
            self.file.save()
            return
        mpn = normalize_mpn(draft.mpn)
        if self._mpn_urls.get(mpn, card.url) != card.url:
            # the same part under a second DNS card
            self.report.in_file += 1
            return
        self._drop(card.url)
        self._mpn_urls[mpn] = card.url
        self._brands.setdefault(draft.brand.lower(), draft.brand)
        entry = asdict(draft) | {
            "title": card.title,
            "url": card.url,
            "offers": [{"store": "dns", "price": int(price), "in_stock": card.in_stock, "url": card.url}],
        }
        self.file.components.append(entry)
        self.file.save()
        name = f"{draft.category} | {draft.brand} {draft.model} [{draft.mpn}] {price} ₽"
        self.report.added.append(name)
        log.info("add %s", name)

    def _drop(self, url: str) -> None:
        """Forget what the file holds for this product (it is being written again)."""
        self.file.skipped.pop(url, None)
        old = [c for c in self.file.components if c["url"] == url]
        if old:
            self.file.components = [c for c in self.file.components if c["url"] != url]
            for c in old:
                self._mpn_urls.pop(normalize_mpn(c["mpn"]), None)

    def _get(self, url: str, wait_selector: str, expand_selector: str | None = None) -> str | None:
        """Page HTML, or None for a page that failed twice; ImportBlocked when DNS keeps refusing.

        The first page of a fresh browser is often the DNS challenge (HTTP 401) that
        does not get to render in time; the cookie it sets lets the second try through.
        """
        for attempt in (1, 2):
            try:
                result = self.fetcher.get(
                    url, browser=True, wait_selector=wait_selector, expand_selector=expand_selector
                )
                if result.status >= 400:
                    if self.snapshots is not None:
                        self.snapshots.record(
                            store="dns",
                            kind="rate_limit" if result.status == 429 else "http_error",
                            url=url,
                            html=result.html,
                            status=result.status,
                            final_url=result.url or url,
                            message=f"импорт каталога: HTTP {result.status} (попытка {attempt})",
                            run_id=self.run_id,
                        )
                    raise FetchError(f"HTTP {result.status}")
            except FetchError as exc:
                log.warning("%s: %s (attempt %d)", url, exc, attempt)
                if attempt == 1:
                    continue
                self._failures_in_a_row += 1
                if self._failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
                    raise ImportBlocked(f"DNS не отдаёт страницы ({exc}), сбор остановлен") from exc
                return None
            self._failures_in_a_row = 0
            return result.html
        return None

    def _limit_reached(self) -> bool:
        return bool(self.limit) and len(self.report.added) >= self.limit


def _known_brands(file: CatalogFile) -> dict[str, str]:
    """Brand spellings of the seed catalogue and of the file, by lower-cased name."""
    from seed.load import load_catalog_files

    brands = {e["brand"].lower(): e["brand"] for entries in load_catalog_files().values() for e in entries}
    brands.update({c["brand"].lower(): c["brand"] for c in file.components})
    return brands


# ---- load: file -> database ----


@dataclass
class LoadReport:
    created: list[str] = field(default_factory=list)
    existing: int = 0


def load_file(db: Session, file: CatalogFile, dry_run: bool = False) -> LoadReport:
    report = LoadReport()
    normalizer = Normalizer(db)
    rows = db.execute(
        select(Component.id, Component.brand, Component.model, Component.mpn_normalized, Component.is_demo)
    ).all()
    mpns = {r.mpn_normalized for r in rows}
    # By name only against the demo catalogue, whose part codes are not the DNS ones. Real
    # entries are told apart by their part code: two revisions of one model ("WD10PURZ",
    # "WD11PURZ") are two components, as are the colour versions.
    demo = {r.id for r in rows if r.is_demo}
    demo_keys = {model_key(r.brand, r.model) for r in rows if r.is_demo}
    for entry in file.components:
        mpn, key = normalize_mpn(entry["mpn"]), model_key(entry["brand"], entry["model"])
        # A title match would take the white version for the black one already there.
        found = entry.get("color") is None and normalizer.find_component(None, None, None, entry["title"])
        if mpn in mpns or key in demo_keys or (found and found[0] in demo):
            report.existing += 1
            continue
        mpns.add(mpn)
        report.created.append(f"{entry['category']} | {entry['brand']} {entry['model']} [{entry['mpn']}]")
        component = Component(
            category=entry["category"],
            brand=entry["brand"][:64],
            model=entry["model"][:200],
            mpn=entry["mpn"][:100],
            mpn_normalized=mpn[:100],
            specs=entry["specs"],
            is_demo=False,
        )
        for offer in entry["offers"]:
            component.offers.append(
                Offer(
                    store=offer["store"],
                    price=Decimal(offer["price"]),
                    in_stock=offer["in_stock"],
                    url=offer["url"][:1000],
                    is_demo=False,
                )
            )
        db.add(component)
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return report


# ---- import to the database, requested in the admin panel ----


def run_catalog_import(
    db: Session, run: ParserRun, settings: Settings, file_path: Path | None = None
) -> ParserRun:
    """Execute a queued run with trigger "catalog": DNS -> file -> database, result in the journal.

    The file keeps what was collected, so a run that DNS interrupted continues where it
    stopped; products the database already has a DNS offer for are not opened at all.
    """
    file = CatalogFile.read(file_path or DEFAULT_FILE)
    known_urls = set(db.scalars(select(Offer.url).where(Offer.store == "dns")))
    fetcher = Fetcher(settings, cdp_url=settings.parser_cdp_url or None)
    try:
        collected = CatalogCollector(
            fetcher,
            file,
            settings.catalog_import_pages,
            known_urls=known_urls,
            snapshots=SnapshotStore.from_settings(settings),
            run_id=run.id,
        ).run()
    finally:
        fetcher.close()
    loaded = load_file(db, file)

    problems = [("не удалось открыть страницу", url) for url in collected.failed]
    problems += [(f"пропущено x{count}: {reason}", None) for reason, count in collected.skipped.most_common()]
    if collected.stopped:
        problems.append((collected.stopped, None))
    for message, url in problems:
        db.add(ParserError(run_id=run.id, message=message[:2000], url=url[:1000] if url else None))
    run.items_processed = len(loaded.created)
    run.errors_count = len(collected.failed) + (1 if collected.stopped else 0)
    if collected.stopped and not loaded.created:
        run.status = "failed"
    elif collected.stopped or collected.failed:
        run.status = "partial"
    else:
        run.status = "success"
    run.finished_at = datetime.now(UTC)
    db.commit()
    log.info(
        "catalogue import: %d added to the database, %d collected from DNS, %s",
        len(loaded.created),
        len(collected.added),
        run.status,
    )
    return run


# ---- CLI ----


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m parsers.dns.catalog_import", description=__doc__.split("\n")[0]
    )
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="DNS -> file")
    collect.add_argument("--category", action="append", choices=CATEGORIES, help="only these categories")
    collect.add_argument(
        "--pages", type=int, default=3, help="listing pages per DNS section, 0 = all (default 3)"
    )
    collect.add_argument("--limit", type=int, default=0, help="stop after this many new products")
    collect.add_argument("--file", type=Path, default=DEFAULT_FILE)
    collect.add_argument(
        "--refresh",
        action="store_true",
        help="open the products already in the file again and replace their entries, retry the rejected",
    )
    load = commands.add_parser("load", help="file -> database")
    load.add_argument("--file", type=Path, default=DEFAULT_FILE)
    load.add_argument("--dry-run", action="store_true", help="show what would be added, write nothing")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")

    file = CatalogFile.read(args.file)
    return _collect(args, file) if args.command == "collect" else _load(args, file)


def _collect(args: argparse.Namespace, file: CatalogFile) -> int:
    from app.config import get_settings

    settings = get_settings()
    fetcher = Fetcher(settings, cdp_url=settings.parser_cdp_url or None)
    try:
        report = CatalogCollector(fetcher, file, args.pages, args.limit, refresh=args.refresh).run(
            args.category
        )
    finally:
        fetcher.close()
    print(
        f"RESULT added={len(report.added)} already_in_file={report.in_file} "
        f"skipped={sum(report.skipped.values())} failed={len(report.failed)} "
        f"file={args.file} total_in_file={len(file.components)}"
    )
    for line in report.added:
        print(f"  + {line}")
    for reason, count in report.skipped.most_common():
        print(f"  skip x{count}: {reason}")
    for url in report.failed[:20]:
        print(f"  FAILED {url}")
    if report.stopped:
        print(f"  STOPPED {report.stopped}")
        return 1
    return 0


def _load(args: argparse.Namespace, file: CatalogFile) -> int:
    from app.db import SessionLocal

    if not file.components:
        print(f"nothing to load: {args.file} has no components")
        return 1
    with SessionLocal() as db:
        report = load_file(db, file, args.dry_run)
    verb = "would_add" if args.dry_run else "created"
    print(f"RESULT {verb}={len(report.created)} already_in_catalogue={report.existing}")
    for line in report.created:
        print(f"  + {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
