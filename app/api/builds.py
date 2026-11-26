from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.api.deps import CurrentUser, ServicesDep
from app.schemas.build import (
    BuildCreateIn,
    BuildItemQtyIn,
    BuildOut,
    BuildSummary,
    BuildUpdateIn,
    ReplaceItemIn,
    SharedBuildOut,
    ShareOut,
)

router = APIRouter(tags=["builds"])


@router.get("/builds", response_model=list[BuildSummary])
def list_builds(user: CurrentUser, services: ServicesDep) -> list[BuildSummary]:
    return services.builds.list_for_user(user)


@router.post("/builds", response_model=BuildOut, status_code=status.HTTP_201_CREATED)
def create_build(data: BuildCreateIn, user: CurrentUser, services: ServicesDep) -> BuildOut:
    return services.builds.to_out(services.builds.create(user, data.name, data.items))


@router.get("/builds/{build_id}", response_model=BuildOut)
def get_build(build_id: int, user: CurrentUser, services: ServicesDep) -> BuildOut:
    return services.builds.to_out(services.builds.get_owned(user, build_id))


@router.put("/builds/{build_id}", response_model=BuildOut)
def update_build(build_id: int, data: BuildUpdateIn, user: CurrentUser, services: ServicesDep) -> BuildOut:
    """Rename a build and/or replace its whole item list."""
    return services.builds.to_out(services.builds.update(user, build_id, data.name, data.items))


@router.delete("/builds/{build_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_build(build_id: int, user: CurrentUser, services: ServicesDep) -> Response:
    services.builds.delete(user, build_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/builds/{build_id}/items/{component_id}", response_model=BuildOut)
def set_build_item(
    build_id: int, component_id: int, data: BuildItemQtyIn, user: CurrentUser, services: ServicesDep
) -> BuildOut:
    """Add a part or change its quantity."""
    return services.builds.to_out(services.builds.set_item(user, build_id, component_id, data.qty))


@router.delete("/builds/{build_id}/items/{component_id}", response_model=BuildOut)
def remove_build_item(build_id: int, component_id: int, user: CurrentUser, services: ServicesDep) -> BuildOut:
    return services.builds.to_out(services.builds.remove_item(user, build_id, component_id))


@router.post("/builds/{build_id}/items/{component_id}/replace", response_model=BuildOut)
def replace_build_item(
    build_id: int, component_id: int, data: ReplaceItemIn, user: CurrentUser, services: ServicesDep
) -> BuildOut:
    """Swap a part for another one, keeping the quantity."""
    return services.builds.to_out(
        services.builds.replace_item(user, build_id, component_id, data.new_component_id)
    )


@router.post("/builds/{build_id}/share", response_model=ShareOut)
def share_build(
    build_id: int, user: CurrentUser, services: ServicesDep, regenerate: bool = False
) -> ShareOut:
    """Enable the public link (or issue a new one with `regenerate=true`)."""
    return services.builds.enable_share(user, build_id, regenerate)


@router.delete("/builds/{build_id}/share", status_code=status.HTTP_204_NO_CONTENT)
def unshare_build(build_id: int, user: CurrentUser, services: ServicesDep) -> Response:
    services.builds.disable_share(user, build_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/shared/{share_token}", response_model=SharedBuildOut)
def get_shared_build(share_token: str, services: ServicesDep) -> SharedBuildOut:
    """Public read-only build page (no authentication)."""
    return services.builds.get_shared(share_token)
