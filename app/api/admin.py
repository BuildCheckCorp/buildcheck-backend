from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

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
