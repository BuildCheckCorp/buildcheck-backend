"""Unexpected store responses saved as HTML files for the administrator.

When a store answers with something the parser did not expect (HTTP 429, a captcha,
an anti-bot page, an HTTP error, a page that could not be parsed, a listing without
products), the page is written to PARSER_SNAPSHOT_DIR so the administrator can
download it from the admin panel and see what the store actually sent.

The same problem is saved once: a snapshot is identified by the store, the kind of
problem, the HTTP status, the address without its query (one search page per
product would otherwise give one file per product) and, for error pages, the page
title. A repeat only updates the counter and the "last seen" time of the existing
snapshot. Deleting a snapshot lets the next occurrence be saved again.

Each snapshot is two files: ``<id>.html`` (the page as received) and ``<id>.json``
(what happened). Writing never raises: a full disk must not stop a parser run.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

log = logging.getLogger("parsers.snapshots")

SnapshotKind = Literal["rate_limit", "blocked", "http_error", "parse_error", "empty"]

KIND_LABELS: dict[str, str] = {
    "rate_limit": "магазин просит реже отправлять запросы",
    "blocked": "защита от ботов",
    "http_error": "ошибка HTTP",
    "parse_error": "страницу не удалось разобрать",
    "empty": "на странице нет товаров",
}

# Error pages have generic titles ("429 Too Many Requests", a captcha): a different title
# is a different problem. Product and search pages carry the product name in the title.
_TITLE_KINDS = {"rate_limit", "blocked", "http_error"}
_ID = re.compile(r"^[0-9a-f]{16}$")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

MAX_SNAPSHOTS = 200
MAX_HTML_BYTES = 5 * 1024 * 1024


@dataclass
class Snapshot:
    id: str
    store: str
    kind: str
    status: int | None
    url: str
    final_url: str
    message: str
    title: str
    first_seen: str
    last_seen: str
    count: int
    run_id: int | None
    last_run_id: int | None
    size: int
    truncated: bool


def page_title(html: str) -> str:
    match = _TITLE.search(html[:200_000])
    return " ".join(match.group(1).split())[:200] if match else ""


def snapshot_id(store: str, kind: str, status: int | None, url: str, title: str) -> str:
    parts = urlsplit(url)
    key = "|".join([store, kind, str(status or ""), parts.netloc.lower()])
    # An error page is the same whatever page it replaced (Regard's 429 comes on every
    # category); other problems belong to a kind of page, told apart by its path.
    key += "|" + (title if kind in _TITLE_KINDS else parts.path)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


class SnapshotStore:
    def __init__(self, root: Path | str, max_snapshots: int = MAX_SNAPSHOTS) -> None:
        self.root = Path(root)
        self.max_snapshots = max_snapshots

    @classmethod
    def from_settings(cls, settings: object) -> SnapshotStore | None:
        """The store of PARSER_SNAPSHOT_DIR, or None when snapshots are turned off."""
        root = getattr(settings, "parser_snapshot_dir", "") or ""
        return cls(root) if root.strip() else None

    # ---- writing (parser worker) ----

    def record(
        self,
        *,
        store: str,
        kind: SnapshotKind,
        url: str,
        html: str,
        status: int | None = None,
        final_url: str | None = None,
        message: str = "",
        run_id: int | None = None,
    ) -> Snapshot | None:
        """Save the page unless the same problem is already saved. Never raises."""
        try:
            return self._record(store, kind, url, html, status, final_url or url, message, run_id)
        except Exception:  # noqa: BLE001 - a snapshot must never break a parser run
            log.warning("could not save a snapshot of %s", url, exc_info=True)
            return None

    def _record(
        self,
        store: str,
        kind: str,
        url: str,
        html: str,
        status: int | None,
        final_url: str,
        message: str,
        run_id: int | None,
    ) -> Snapshot:
        title = page_title(html)
        sid = snapshot_id(store, kind, status, final_url, title)
        now = datetime.now(UTC).isoformat()
        existing = self.get(sid)
        if existing is not None and self.html_path(sid).exists():
            existing.count += 1
            existing.last_seen = now
            existing.last_run_id = run_id
            self._write_meta(existing)
            return existing

        self.root.mkdir(parents=True, exist_ok=True)
        data = html.encode("utf-8", errors="replace")
        truncated = len(data) > MAX_HTML_BYTES
        if truncated:
            data = data[:MAX_HTML_BYTES]
        self._atomic_write(self.html_path(sid), data)
        snapshot = Snapshot(
            id=sid,
            store=store,
            kind=kind,
            status=status,
            url=url[:2000],
            final_url=final_url[:2000],
            message=message[:2000],
            title=title,
            first_seen=now,
            last_seen=now,
            count=1,
            run_id=run_id,
            last_run_id=run_id,
            size=len(data),
            truncated=truncated,
        )
        self._write_meta(snapshot)
        log.info("%s: unexpected response saved as snapshot %s (%s, %s)", store, sid, kind, final_url)
        self._prune()
        return snapshot

    def _write_meta(self, snapshot: Snapshot) -> None:
        payload = json.dumps(asdict(snapshot), ensure_ascii=False, indent=1).encode("utf-8")
        self._atomic_write(self.meta_path(snapshot.id), payload)

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def _prune(self) -> None:
        """Keep the newest `max_snapshots` (by last occurrence)."""
        snapshots = self.list()
        for old in snapshots[self.max_snapshots :]:
            self.delete(old.id)

    # ---- reading (admin API) ----

    def html_path(self, sid: str) -> Path:
        return self.root / f"{sid}.html"

    def meta_path(self, sid: str) -> Path:
        return self.root / f"{sid}.json"

    def get(self, sid: str) -> Snapshot | None:
        if not _ID.match(sid):
            return None
        try:
            raw = json.loads(self.meta_path(sid).read_text(encoding="utf-8"))
            return Snapshot(**raw)
        except (OSError, ValueError, TypeError):
            return None

    def list(self) -> list[Snapshot]:
        """All snapshots, the most recently seen first."""
        if not self.root.is_dir():
            return []
        found = [s for p in self.root.glob("*.json") if (s := self.get(p.stem)) is not None]
        return sorted(found, key=lambda s: s.last_seen, reverse=True)

    def delete(self, sid: str) -> bool:
        if not _ID.match(sid):
            return False
        removed = False
        for path in (self.html_path(sid), self.meta_path(sid)):
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
        return removed

    def clear(self) -> int:
        """Delete every snapshot; returns how many there were."""
        return sum(1 for s in self.list() if self.delete(s.id))
