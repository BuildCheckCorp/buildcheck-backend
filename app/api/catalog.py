from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import ServicesDep
from app.schemas.catalog import (
    CategoryCode,
    CategoryOut,
    ComponentOut,
    ComponentPage,
    FacetsOut,
    SortOrder,
)

router = APIRouter(tags=["catalog"])


def parse_spec_filters(raw: list[str]) -> dict[str, list[str]]:
    """`spec=socket:AM5&spec=socket:AM4&spec=form_factor:ATX` -> {socket: [AM5, AM4], form_factor: [ATX]}"""
    result: dict[str, list[str]] = {}
    for entry in raw:
        key, sep, value = entry.partition(":")
        if not sep or not key.replace("_", "").isalnum() or not value:
            raise HTTPException(status_code=422, detail=f"Некорректный фильтр характеристики: {entry}")
        result.setdefault(key, []).append(value)
    return result


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(services: ServicesDep) -> list[CategoryOut]:
    return services.catalog.list_categories()


@router.get("/components", response_model=ComponentPage)
def list_components(
    services: ServicesDep,
    category: CategoryCode | None = None,
    q: Annotated[
        str | None, Query(max_length=100, description="Search in brand, model and part number")
    ] = None,
    brand: Annotated[list[str] | None, Query(description="Repeatable")] = None,
    price_min: Annotated[float | None, Query(ge=0)] = None,
    price_max: Annotated[float | None, Query(ge=0)] = None,
    in_stock: bool = False,
    spec: Annotated[
        list[str] | None,
        Query(
            description="Characteristic filter `key:value`, repeatable (same key = OR, different keys = AND)"
        ),
    ] = None,
    sort: SortOrder = "price_asc",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 24,
) -> ComponentPage:
    items, total = services.catalog.search(
        category=category,
        q=q,
        brands=brand,
        price_min=price_min,
        price_max=price_max,
        in_stock=in_stock,
        spec_filters=parse_spec_filters(spec or []),
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return ComponentPage(
        items=[services.catalog.to_out(c) for c in items], total=total, page=page, page_size=page_size
    )


@router.get("/components/facets", response_model=FacetsOut)
def component_facets(
    services: ServicesDep,
    category: CategoryCode | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    brand: Annotated[list[str] | None, Query(description="Repeatable")] = None,
    price_min: Annotated[float | None, Query(ge=0)] = None,
    price_max: Annotated[float | None, Query(ge=0)] = None,
    in_stock: bool = False,
    spec: Annotated[list[str] | None, Query(description="Same format as in /components")] = None,
) -> FacetsOut:
    """Values available for the catalogue filters.

    Takes the same filters as `/components`; the counts reflect them (each group ignores its own
    selection), the values and the price range do not.
    """
    return services.catalog.facets(
        category,
        q=q,
        brands=brand,
        price_min=price_min,
        price_max=price_max,
        in_stock=in_stock,
        spec_filters=parse_spec_filters(spec or []),
    )


@router.get("/components/{component_id}", response_model=ComponentOut)
def get_component(component_id: int, services: ServicesDep) -> ComponentOut:
    return services.catalog.to_out(services.catalog.get(component_id))
