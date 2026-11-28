from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from app.api.deps import DbDep, require_admin
from app.schemas.admin import (
    ParserRunDetail,
    ParserRunOut,
    ParserRunPage,
    RuleOut,
    RuleUpdateIn,
    RunRequestIn,
    RunStatus,
    StoreStatus,
    TrustedSellerIn,
    TrustedSellerOut,
)
from app.schemas.catalog import StoreCode
from app.services.admin import AdminService
from parsers.feed import MAX_FILE_BYTES, FeedImporter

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


@router.get("/rules", response_model=list[RuleOut])
def list_rules(admin: AdminDep) -> list[RuleOut]:
    return admin.list_rules()


@router.patch("/rules/{code}", response_model=RuleOut)
def update_rule(code: str, data: RuleUpdateIn, admin: AdminDep) -> RuleOut:
    """Enable/disable a rule, change its severity or parameters."""
    return admin.update_rule(code, data.enabled, data.severity, data.params)


@router.get("/trusted-sellers", response_model=list[TrustedSellerOut])
def list_trusted_sellers(admin: AdminDep) -> list[TrustedSellerOut]:
    return [TrustedSellerOut.model_validate(s) for s in admin.list_sellers()]


@router.post("/trusted-sellers", response_model=TrustedSellerOut, status_code=status.HTTP_201_CREATED)
def add_trusted_seller(data: TrustedSellerIn, admin: AdminDep) -> TrustedSellerOut:
    return TrustedSellerOut.model_validate(admin.add_seller(data.name))


@router.delete("/trusted-sellers/{seller_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_trusted_seller(seller_id: int, admin: AdminDep) -> Response:
    admin.remove_seller(seller_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
