"""Price import from a file: the legitimate route for stores that block automated clients.

The administrator uploads a price list for one store - a feed received under an
agreement with the store, an export from a licensed data provider, or a table
filled in by hand. Two formats are accepted:

* **YML** (Yandex Market Language), the standard Russian retail feed:
  ``<yml_catalog><shop><offers><offer available="true"> <url/> <price/>
  <vendor/> <vendorCode/> <model/> <name/> </offer>...``
  ``vendorCode`` is the manufacturer part number. Optional ``<condition type="used"/>``
  marks used items; an Ozon seller may be given as ``<seller>`` or
  ``<param name="Продавец">``.
* **CSV** with a header row; delimiter ``;``, ``,`` or tab; UTF-8 or Windows-1251.
  Recognised columns (Russian or English names, any order):
  ``mpn`` / ``артикул``, ``brand`` / ``бренд``, ``model`` / ``модель``,
  ``title`` / ``название``, ``price`` / ``цена`` (required), ``in_stock`` / ``наличие``,
  ``url`` / ``ссылка``, ``seller`` / ``продавец``, ``condition`` / ``состояние``.

Every row goes through the same normalizer as the parsers (match by MPN, then by
brand + model) and, for Ozon, through the same rules (new, from a trusted seller).
Rows that cannot be used are listed in the run journal with their row number.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import sys
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import quote

from lxml import etree
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import ParserError, ParserRun
from parsers.base import BaseParser
from parsers.normalizer import NormalizationError, NormalizedOffer, RawOffer, SkipOffer

log = logging.getLogger("parsers.feed")

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ROWS = 100_000
# Unusable rows written to the journal individually; the rest are summarised.
MAX_LOGGED_ROWS = 300

SEARCH_URLS = {
    "dns": "https://www.dns-shop.ru/search/?q={}",
    "citilink": "https://www.citilink.ru/search/?text={}",
    "ozon": "https://www.ozon.ru/search/?text={}",
}

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "mpn": (
        "mpn",
        "артикул",
        "артикул производителя",
        "код производителя",
        "vendorcode",
        "vendor_code",
        "part number",
        "partnumber",
        "партномер",
        "парт номер",
    ),
    "brand": ("brand", "бренд", "производитель", "vendor", "марка"),
    "model": ("model", "модель"),
    "title": ("title", "name", "название", "наименование", "товар"),
    "price": ("price", "цена", "цена руб", "стоимость"),
    "in_stock": ("in_stock", "instock", "available", "наличие", "в наличии", "доступен"),
    "url": ("url", "link", "ссылка", "адрес"),
    "seller": ("seller", "продавец"),
    "condition": ("condition", "состояние"),
}
_FALSE = {"0", "false", "нет", "no", "n", "отсутствует", "нет в наличии", "под заказ", "закончился"}
_USED = ("used", "б/у", "бу", "уцен", "preowned", "likenew", "refurb", "восстановлен")


class FeedError(ValueError):
    """The file as a whole cannot be read."""


def _header_key(name: str) -> str | None:
    cleaned = " ".join(re.sub(r"[^\w/ ]", " ", name.strip().lower().replace("ё", "е")).split())
    for key, aliases in COLUMN_ALIASES.items():
        if cleaned in aliases:
            return key
    return None


def _is_true(value: str | None) -> bool:
    return (value or "").strip().lower() not in _FALSE


def _is_new(value: str | None) -> bool:
    text = (value or "").strip().lower()
    return not any(marker in text for marker in _USED)


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise FeedError("не удалось определить кодировку файла (ожидается UTF-8 или Windows-1251)")


def parse_csv(text: str) -> list[RawOffer]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = next(reader)
    except StopIteration:
        raise FeedError("файл пустой") from None
    columns = {index: key for index, name in enumerate(header) if (key := _header_key(name))}
    present = set(columns.values())
    if "price" not in present:
        raise FeedError("в файле нет колонки с ценой (price / цена)")
    if not present & {"mpn", "title", "model"}:
        raise FeedError("в файле нет колонки с артикулом или названием товара (mpn / артикул / название)")
    offers: list[RawOffer] = []
    for row_number, row in enumerate(reader, start=2):
        if not any(cell.strip() for cell in row):
            continue
        if len(offers) >= MAX_ROWS:
            raise FeedError(f"в файле больше {MAX_ROWS} строк")
        values = {key: row[index].strip() for index, key in columns.items() if index < len(row)}
        offers.append(
            RawOffer(
                store="",
                url=values.get("url", ""),
                title=values.get("title", ""),
                brand=values.get("brand") or None,
                model=values.get("model") or None,
                mpn=values.get("mpn") or None,
                price=values.get("price"),
                in_stock=_is_true(values.get("in_stock")),
                seller=values.get("seller") or None,
                condition_new=_is_new(values.get("condition")),
                source_ref=f"строка {row_number}",
            )
        )
    return offers


def _text(element, tag: str) -> str:
    child = element.find(tag)
    return (child.text or "").strip() if child is not None and child.text else ""


def parse_yml(content: bytes) -> list[RawOffer]:
    # No DTDs, no entities, no network: a feed is untrusted input.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(content, parser)
    except etree.XMLSyntaxError as exc:
        # lxml messages are English; keep only the position for the administrator.
        line = getattr(exc, "lineno", None)
        where = f" (ошибка в строке {line})" if line else ""
        raise FeedError(f"файл не является корректным XML{where}") from exc
    offers: list[RawOffer] = []
    for index, offer in enumerate(root.iter("offer"), start=1):
        if len(offers) >= MAX_ROWS:
            raise FeedError(f"в файле больше {MAX_ROWS} предложений")
        vendor, model = _text(offer, "vendor"), _text(offer, "model")
        name = _text(offer, "name") or " ".join(p for p in (_text(offer, "typePrefix"), vendor, model) if p)
        seller = _text(offer, "seller")
        condition = ""
        for param in offer.findall("param"):
            label = (param.get("name") or "").strip().lower()
            if label == "продавец" and not seller:
                seller = (param.text or "").strip()
            if label in ("состояние", "condition"):
                condition = (param.text or "").strip()
        condition_node = offer.find("condition")
        if condition_node is not None:
            condition = condition_node.get("type") or condition_node.text or condition
        offers.append(
            RawOffer(
                store="",
                url=_text(offer, "url"),
                title=name,
                brand=vendor or None,
                model=model or None,
                mpn=_text(offer, "vendorCode") or None,
                price=_text(offer, "price") or None,
                in_stock=_is_true(offer.get("available", "true")),
                seller=seller or None,
                condition_new=_is_new(condition),
                source_ref=f"предложение {offer.get('id') or index}",
            )
        )
    if not offers and root.tag != "yml_catalog":
        raise FeedError("в XML нет элементов <offer> (ожидается формат YML)")
    return offers


def parse_feed(content: bytes) -> list[RawOffer]:
    """CSV or YML -> raw offers (store not set yet)."""
    if len(content) > MAX_FILE_BYTES:
        raise FeedError(f"файл больше {MAX_FILE_BYTES // (1024 * 1024)} МБ")
    head = content.lstrip(b"\xef\xbb\xbf \t\r\n")[:5]
    if head.startswith(b"<"):
        return parse_yml(content)
    return parse_csv(_decode(content))


class FeedImporter(BaseParser):
    """Imports a price file for one store through the regular normalize/save pipeline."""

    title = "Импорт файла"

    def __init__(self, db: Session, store: str, settings: Settings | None = None) -> None:
        if store not in SEARCH_URLS:
            raise ValueError(f"unknown store {store!r}")
        super().__init__(db, settings=settings)
        self.store = store
        self._logged = 0
        self._ozon: BaseParser | None = None
        if store == "ozon":
            from parsers.ozon.parser import OzonParser

            self._ozon = OzonParser(db, normalizer=self.normalizer, settings=self.settings)

    def start_urls(self) -> list[str]:
        return []

    def parse(self, html: str, url: str) -> list[RawOffer]:
        return parse_feed(html.encode("utf-8"))

    def normalize(self, raw: RawOffer) -> NormalizedOffer:
        raw.store = self.store
        if not raw.url:
            query = raw.mpn or raw.title or f"{raw.brand or ''} {raw.model or ''}".strip()
            raw.url = SEARCH_URLS[self.store].format(quote(query))
        try:
            return self._ozon.normalize(raw) if self._ozon else super().normalize(raw)
        except (SkipOffer, NormalizationError) as exc:
            # In a file every unusable row is worth reporting (in a crawl it is just noise).
            prefix = f"{raw.source_ref}: " if raw.source_ref else ""
            raise NormalizationError(f"{prefix}{exc}") from exc

    def _error(self, run: ParserRun, message: str, url: str | None) -> None:
        self._logged += 1
        if self._logged <= MAX_LOGGED_ROWS:
            super()._error(run, message, url)
        else:
            run.errors_count += 1

    def import_file(self, content: bytes, filename: str = "") -> ParserRun:
        """Read the file, save matching offers, journal everything. Never raises for bad input."""
        run = ParserRun(store=self.store, trigger="import", status="running", started_at=datetime.now(UTC))
        self.db.add(run)
        self.db.commit()
        self._best: dict[int, tuple[bool, Decimal]] = {}
        self._logged = 0
        source = filename or "файл"
        try:
            offers = parse_feed(content)
        except FeedError as exc:
            self._error(run, f"{source}: {exc}", None)
            offers = []
        else:
            if not offers:
                self._error(run, f"{source}: в файле нет ни одной строки с товаром", None)
            self._process(run, offers)
        if self._logged > MAX_LOGGED_ROWS:
            self.db.add(
                ParserError(
                    run_id=run.id,
                    message=f"ещё {self._logged - MAX_LOGGED_ROWS} строк с ошибками не показаны",
                    url=None,
                )
            )
        if run.items_processed == 0:
            run.status = "failed"
        elif run.errors_count > 0:
            run.status = "partial"
        else:
            run.status = "success"
        run.finished_at = datetime.now(UTC)
        self.db.commit()
        log.info(
            "import %s (%s): %s, saved %d, problems %d",
            self.store,
            source,
            run.status,
            run.items_processed,
            run.errors_count,
        )
        return run


def main(argv: list[str]) -> int:
    """python -m parsers.feed <dns|citilink|ozon> <file>"""
    from app.db import SessionLocal

    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
    if len(argv) != 3 or argv[1] not in SEARCH_URLS:
        print("usage: python -m parsers.feed <dns|citilink|ozon> <file.csv|file.xml>", file=sys.stderr)
        return 2
    with open(argv[2], "rb") as f:
        content = f.read()
    with SessionLocal() as db:
        run = FeedImporter(db, argv[1]).import_file(content, argv[2])
        print(
            f"RESULT store={run.store} status={run.status} "
            f"saved={run.items_processed} problems={run.errors_count}"
        )
        for error in run.errors[:10]:
            print(f"  {error.message}")
    return 0 if run.status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
