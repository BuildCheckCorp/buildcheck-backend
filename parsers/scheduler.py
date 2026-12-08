"""Parser worker: daily scheduled updates + execution of runs queued by the admin.

Started by `docker-entrypoint.sh parser-worker`. The API never runs parsers
itself: it inserts `parser_runs` rows with status "queued", and this process
picks them up. Each store runs in isolation, in its own thread, in parallel with
the other stores, so a failure of one parser does not affect the others.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import SessionLocal
from app.models import ParserError, ParserRun
from parsers.base import BaseParser
from parsers.registry import PARSERS

log = logging.getLogger("parsers.scheduler")

POLL_SECONDS = 5
# parser_runs.trigger of a catalogue import from DNS (app.services.admin queues it).
CATALOG_TRIGGER = "catalog"
# A whole-catalogue update (~900 searches, 3 s apart) takes 1-3.5 hours (DNS and Citilink
# render every page in the browser); Regard, slowed down by its 429 answers, up to about 8.
# Anything "running" this long is dead; still shorter than a day, so a dead run never
# holds its store past the next nightly update.
STALE_AFTER = timedelta(hours=20)


class ParserScheduler:
    def __init__(
        self,
        session_factory: Callable[[], Session] = SessionLocal,
        parsers: dict[str, type[BaseParser]] | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.parsers = parsers if parsers is not None else PARSERS
        self.settings = settings or get_settings()
        self._processing = threading.Lock()

    def enqueue_all(self, trigger: str = "schedule") -> list[int]:
        """Queue an update for every registered store that has no pending run."""
        with self.session_factory() as db:
            busy = set(db.scalars(select(ParserRun.store).where(ParserRun.status.in_(("queued", "running")))))
            runs = [
                ParserRun(store=s, trigger=trigger, status="queued") for s in self.parsers if s not in busy
            ]
            db.add_all(runs)
            db.commit()
            return [r.id for r in runs]

    def recover_interrupted(self) -> int:
        """Mark runs left in "running" by a crashed/restarted worker as failed.

        Called once at start-up; assumes a single worker process (as in the
        compose file). Queue claiming itself is safe for several workers.
        """
        with self.session_factory() as db:
            stuck = db.scalars(select(ParserRun).where(ParserRun.status == "running")).all()
            for run in stuck:
                run.status = "failed"
                run.finished_at = datetime.now(UTC)
                run.errors_count += 1
                db.add(
                    ParserError(run_id=run.id, message="запуск прерван перезапуском обработчика", url=None)
                )
            db.commit()
            return len(stuck)

    def close_stale_runs(self, max_age: timedelta = STALE_AFTER) -> int:
        """Fail runs that have been "running" for longer than any real update takes.

        Without this a run whose final status could not be written (database
        outage) would block its store for the scheduler and the admin forever.
        """
        deadline = datetime.now(UTC) - max_age
        with self.session_factory() as db:
            stuck = db.scalars(
                select(ParserRun).where(ParserRun.status == "running", ParserRun.started_at < deadline)
            ).all()
            for run in stuck:
                run.status = "failed"
                run.finished_at = datetime.now(UTC)
                run.errors_count += 1
                db.add(ParserError(run_id=run.id, message="запуск завис и был закрыт по таймауту", url=None))
            db.commit()
            return len(stuck)

    def process_queue(self) -> int:
        """Execute all queued runs; returns the number of runs executed.

        Stores run in parallel, one thread each (every run has its own session, fetcher
        and browser); the runs of one store go one after another, oldest first. A DNS
        catalogue import counts as a DNS run. Returns when the queue is empty and every
        started run has finished.
        """
        self.close_stale_runs()
        executed = 0
        active: dict[Future[None], str] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(self.parsers)), thread_name_prefix="parser") as pool:
            while True:
                for run_id, store in self._claim(busy=set(active.values())):
                    active[pool.submit(self._execute_claimed, run_id)] = store
                if not active:
                    return executed
                # Wake up now and then: a run queued meanwhile for an idle store starts at once.
                done, _ = wait(active, timeout=POLL_SECONDS, return_when=FIRST_COMPLETED)
                for future in done:
                    store = active.pop(future)
                    if future.exception() is not None:  # database down: close_stale_runs() cleans up
                        log.error("run of %s failed: %r", store, future.exception())
                    executed += 1

    def poll_queue(self) -> int:
        """The periodic job: process the queue unless that is already going on."""
        if not self._processing.acquire(blocking=False):
            return 0  # process_queue() is running and picks up new runs itself
        try:
            return self.process_queue()
        finally:
            self._processing.release()

    def _claim(self, busy: set[str]) -> list[tuple[int, str]]:
        """Mark the oldest queued run of every store not in `busy` as running."""
        with self.session_factory() as db:
            # Lock the rows so that a second worker cannot take the same runs.
            queued = db.scalars(
                select(ParserRun)
                .where(ParserRun.status == "queued")
                .order_by(ParserRun.id)
                .with_for_update(skip_locked=True)
            ).all()
            claimed: list[tuple[int, str]] = []
            for run in queued:
                if run.store in busy:
                    continue
                busy.add(run.store)
                run.status = "running"
                run.started_at = datetime.now(UTC)
                claimed.append((run.id, run.store))
            db.commit()
            return claimed

    def _execute_claimed(self, run_id: int) -> None:
        with self.session_factory() as db:
            run = db.get(ParserRun, run_id)
            if run is not None:
                self.execute(db, run)

    def execute(self, db: Session, run: ParserRun) -> ParserRun:
        """Run one store's parser; any failure ends up in the journal, never propagates."""
        if run.trigger == CATALOG_TRIGGER:
            return self._import_catalog(db, run)
        parser_cls = self.parsers.get(run.store)
        if parser_cls is None:
            run.status = "failed"
            run.started_at = run.finished_at = datetime.now(UTC)
            run.errors_count = 1
            db.add(ParserError(run_id=run.id, message=f"для магазина {run.store} нет парсера", url=None))
            db.commit()
            return run
        try:
            return parser_cls(db, settings=self.settings).run(run)
        except Exception as exc:  # noqa: BLE001 - last line of defence, BaseParser.run should not raise
            store, run_id = run.store, run.id
            log.exception("parser %s failed outside its own error handling", store)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001 - the session may be beyond repair
                log.debug("rollback failed", exc_info=True)
            return self._mark_failed(run_id, f"сбой парсера: {type(exc).__name__}: {exc}") or run

    def _import_catalog(self, db: Session, run: ParserRun) -> ParserRun:
        """New components from DNS into the database (requested in the admin panel)."""
        from parsers.dns.catalog_import import run_catalog_import

        run_id = run.id
        try:
            return run_catalog_import(db, run, self.settings)
        except Exception as exc:  # noqa: BLE001 - the run must end in the journal
            log.exception("catalogue import failed")
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                log.debug("rollback failed", exc_info=True)
            return self._mark_failed(run_id, f"сбой импорта каталога: {type(exc).__name__}: {exc}") or run

    def _mark_failed(self, run_id: int, message: str) -> ParserRun | None:
        """Write the final status in a fresh session (the original one may be broken)."""
        try:
            with self.session_factory() as db:
                run = db.get(ParserRun, run_id)
                if run is None:
                    return None
                run.status = "failed"
                run.finished_at = datetime.now(UTC)
                run.errors_count += 1
                db.add(ParserError(run_id=run.id, message=message[:2000], url=None))
                db.commit()
                return run
        except Exception:  # noqa: BLE001 - database is down; close_stale_runs() will clean up later
            log.exception("could not record the failure of run %s", run_id)
            return None

    def start(self) -> None:
        """Block forever: daily cron job + queue polling."""
        self.recover_interrupted()
        scheduler = BlockingScheduler(timezone=self.settings.parser_timezone)
        scheduler.add_job(
            self.enqueue_all,
            CronTrigger(hour=self.settings.parser_schedule_hour, minute=self.settings.parser_schedule_minute),
            id="daily-update",
            misfire_grace_time=3600,
            coalesce=True,
        )
        scheduler.add_job(
            # max_instances=2: the tick that comes while the queue is being processed returns
            # at once (see poll_queue) instead of APScheduler warning every 5 seconds.
            self.poll_queue,
            "interval",
            seconds=POLL_SECONDS,
            id="queue",
            max_instances=2,
            coalesce=True,
        )
        log.info(
            "parser worker started: stores=%s, daily update at %02d:%02d %s",
            ", ".join(self.parsers),
            self.settings.parser_schedule_hour,
            self.settings.parser_schedule_minute,
            self.settings.parser_timezone,
        )
        scheduler.start()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    ParserScheduler().start()


if __name__ == "__main__":
    main()
