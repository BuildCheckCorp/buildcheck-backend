from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import CurrentUser, ServicesDep
from app.api.ratelimit import limit_auth_attempts
from app.schemas.auth import AuthOut, DeleteAccountIn, LoginIn, RefreshIn, RegisterIn, UserOut

router = APIRouter(tags=["auth"])


@router.post(
    "/auth/register",
    response_model=AuthOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_auth_attempts)],
)
def register(data: RegisterIn, services: ServicesDep) -> AuthOut:
    """Create an account. `consent` must be true (personal data policy)."""
    user = services.users.register(data.email, data.password, data.consent)
    tokens = services.users.issue_tokens(user)
    return AuthOut(user=UserOut.model_validate(user), **tokens.model_dump())


@router.post("/auth/login", response_model=AuthOut, dependencies=[Depends(limit_auth_attempts)])
def login(data: LoginIn, services: ServicesDep) -> AuthOut:
    user = services.users.authenticate(data.email, data.password)
    tokens = services.users.issue_tokens(user)
    return AuthOut(user=UserOut.model_validate(user), **tokens.model_dump())


@router.post("/auth/refresh", response_model=AuthOut)
def refresh(data: RefreshIn, services: ServicesDep) -> AuthOut:
    """Exchange a refresh token for a new pair; the old refresh token stops working."""
    user, tokens = services.users.refresh(data.refresh_token)
    return AuthOut(user=UserOut.model_validate(user), **tokens.model_dump())


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(data: RefreshIn, services: ServicesDep) -> Response:
    services.users.logout(data.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/users/me", response_model=UserOut)
def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/users/me/delete", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(data: DeleteAccountIn, user: CurrentUser, services: ServicesDep) -> Response:
    """Permanently delete the account with all its builds (password confirmation required)."""
    services.users.delete_account(user, data.password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
