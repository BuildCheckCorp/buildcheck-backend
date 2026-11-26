from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import TokenError, decode_token
from app.services.builds import BuildService
from app.services.catalog import CatalogService
from app.services.compat import CompatService
from app.services.prices import PriceService
from app.services.recommendations import RecommendationService
from app.services.users import UserService

_bearer = HTTPBearer(auto_error=False, description="Access token from /api/auth/login")

DbDep = Annotated[Session, Depends(get_db)]


def get_optional_user(
    db: DbDep, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> User | None:
    if credentials is None:
        return None
    try:
        payload = decode_token(credentials.credentials, "access")
    except TokenError:
        return None
    return db.get(User, int(payload["sub"]))


def get_current_user(user: Annotated[User | None, Depends(get_optional_user)]) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Требуется вход в аккаунт",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ только для администратора")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]


class Services:
    """Per-request service container sharing one session and one set of caches."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.users = UserService(db)
        self.prices = PriceService(db)
        self.compat = CompatService(db)
        self.catalog = CatalogService(db, self.prices)
        self.builds = BuildService(db, self.compat, self.prices, self.catalog)
        self.recommendations = RecommendationService(db, self.compat, self.catalog, self.prices)


def get_services(db: DbDep) -> Services:
    return Services(db)


ServicesDep = Annotated[Services, Depends(get_services)]
