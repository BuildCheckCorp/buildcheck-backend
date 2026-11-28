from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.api.deps import DbDep, require_admin
from app.config import get_settings
from app.schemas.admin import (
    ClearedOut,
    ParserRunDetail,
    ParserRunOut,
    ParserRunPage,
    ParserRunReport,
    RuleOut,
    RuleUpdateIn,
    RunRequestIn,
    RunStatus,
    SnapshotOut,
    StoreStatus,
)
from app.schemas.catalog import StoreCode
from app.services.admin import AdminService
from parsers.feed import MAX_FILE_BYTES, FeedImporter
from parsers.snapshots import KIND_LABELS, Snapshot, SnapshotStore

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def get_admin_service(db: DbDep) -> AdminService:
    return AdminService(db)


AdminDep = Annotated[AdminService, Depends(get_admin_service)]


@router.get("/parsers/status", response_model=list[StoreStatus])
def parser_status(admin: AdminDep) -> list[StoreStatus]:
    """Per store: number of offers, last price update, last and active runs."""
    return admin.store_statuses()


@router.post("/parsers/run", response_model=list[ParserRunOut], status_code=status.HTTP_202_ACCEPTED)
def run_parsers(data: RunRequestIn, admin: AdminDep) -> list[ParserRunOut]:
    """Queue a price update for one store or all stores; the parser worker executes it."""
    return [ParserRunOut.model_validate(r) for r in admin.request_runs(data.store)]


@router.post("/catalog/import", response_model=ParserRunOut, status_code=status.HTTP_202_ACCEPTED)
def import_catalog(admin: AdminDep) -> ParserRunOut:
    """Queue an import of new components from DNS into the catalogue.

    The parser worker walks the DNS listings, adds the products the catalogue does not
    have with their specs and DNS price, and records a run with trigger "catalog" in the
    journal (added count, skipped products with the reason). Takes about an hour or two.
    """
    return ParserRunOut.model_validate(admin.request_catalog_import())


@router.post("/prices/import", response_model=ParserRunDetail)
async def import_prices(
    db: DbDep,
    store: Annotated[StoreCode, Form(description="Store the prices belong to")],
    file: Annotated[UploadFile, File(description="Price list: YML feed or CSV with a header row")],
) -> ParserRunDetail:
    """Load prices of one store from a file (feed from the store, licensed provider, manual table).

    Rows are matched with the catalogue like parser results; the outcome is a run
    with trigger "import" in the journal, returned here with its problems.
    """
    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail=f"Файл больше {MAX_FILE_BYTES // (1024 * 1024)} МБ")
    run = await run_in_threadpool(lambda: FeedImporter(db, store).import_file(content, file.filename or ""))
    return ParserRunDetail.model_validate(AdminService(db).get_run(run.id))


@router.get("/parsers/runs", response_model=ParserRunPage)
def list_parser_runs(
    admin: AdminDep,
    store: StoreCode | None = None,
    status_filter: Annotated[RunStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ParserRunPage:
    rows, total = admin.list_runs(store, status_filter, page, page_size)
    return ParserRunPage(
        items=[ParserRunOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size
    )


@router.get("/parsers/runs/{run_id}", response_model=ParserRunDetail)
def get_parser_run(run_id: int, admin: AdminDep) -> ParserRunDetail:
    """A run with its error log."""
    return ParserRunDetail.model_validate(admin.get_run(run_id))


@router.get("/parsers/runs/{run_id}/report", response_model=ParserRunReport)
def get_parser_run_report(run_id: int, admin: AdminDep) -> ParserRunReport:
    """Parts the run searched for in the store: found (price, product link) or not (search link)."""
    return admin.run_report(run_id)


def get_snapshot_store() -> SnapshotStore | None:
    return SnapshotStore.from_settings(get_settings())


SnapshotsDep = Annotated[SnapshotStore | None, Depends(get_snapshot_store)]


def _snapshot_out(s: Snapshot) -> SnapshotOut:
    return SnapshotOut(**asdict(s), kind_label=KIND_LABELS.get(s.kind, s.kind))


@router.get("/parsers/snapshots", response_model=list[SnapshotOut])
def list_snapshots(snapshots: SnapshotsDep) -> list[SnapshotOut]:
    """Unexpected store responses (429, captcha, anti-bot page, HTTP error, unparsable page),
    the most recently seen first. The same problem is saved once; `count` says how often it
    occurred. Empty when snapshots are turned off (PARSER_SNAPSHOT_DIR)."""
    if snapshots is None:
        return []
    return [_snapshot_out(s) for s in snapshots.list()]


@router.get(
    "/parsers/snapshots/{snapshot_id}/html",
    response_class=FileResponse,
    responses={200: {"content": {"text/html": {}}, "description": "The page as the store sent it"}},
)
def download_snapshot(snapshot_id: str, snapshots: SnapshotsDep) -> FileResponse:
    """The saved page, as a file to download (never rendered on this site)."""
    snapshot = snapshots.get(snapshot_id) if snapshots else None
    if snapshots is None or snapshot is None or not snapshots.html_path(snapshot.id).is_file():
        raise HTTPException(status_code=404, detail="Снимок не найден")
    stamp = snapshot.first_seen[:19].replace(":", "-").replace("T", "_")
    return FileResponse(
        snapshots.html_path(snapshot.id),
        media_type="text/html; charset=utf-8",
        filename=f"{snapshot.store}-{snapshot.kind}-{snapshot.status or 'na'}-{stamp}.html",
        # The page comes from a third-party site: no scripts on our origin even if opened.
        headers={"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/parsers/snapshots/{snapshot_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_snapshot(snapshot_id: str, snapshots: SnapshotsDep) -> None:
    """Delete a snapshot; the next occurrence of the same problem is saved again."""
    if snapshots is None or not snapshots.delete(snapshot_id):
        raise HTTPException(status_code=404, detail="Снимок не найден")


@router.delete("/parsers/snapshots", response_model=ClearedOut)
def clear_snapshots(snapshots: SnapshotsDep) -> ClearedOut:
    """Delete every saved unexpected response."""
    return ClearedOut(deleted=snapshots.clear() if snapshots else 0)


@router.delete("/parsers/searches", response_model=ClearedOut)
def clear_search_journal(admin: AdminDep, store: StoreCode | None = None) -> ClearedOut:
    """Forget when each part was searched for (in one store, or in all of them): the next
    runs search every part again, the ones the store did not have included, instead of
    waiting a week for them. Prices are kept."""
    return ClearedOut(deleted=admin.clear_search_journal(store))


@router.get("/rules", response_model=list[RuleOut])
def list_rules(admin: AdminDep) -> list[RuleOut]:
    return admin.list_rules()


@router.patch("/rules/{code}", response_model=RuleOut)
def update_rule(code: str, data: RuleUpdateIn, admin: AdminDep) -> RuleOut:
    """Enable/disable a rule, change its severity or parameters."""
    return admin.update_rule(code, data.enabled, data.severity, data.params)
