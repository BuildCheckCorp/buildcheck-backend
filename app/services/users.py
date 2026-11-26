from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import AuthError, ConflictError, ValidationFailed
from app.models import RefreshToken, User
from app.schemas.auth import TokenPair
from app.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)

# Verified when the e-mail is unknown, so that response time does not reveal
# whether an account exists.
_DUMMY_HASH = hash_password("buildcheck-dummy-password")


def normalize_email(email: str) -> str:
    return email.strip().lower()


class UserService:
    """Accounts, credentials and token lifecycle."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get(self, user_id: int) -> User | None:
        return self.db.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        return self.db.scalar(select(User).where(User.email == normalize_email(email)))

    def register(self, email: str, password: str, consent: bool, role: str = "user") -> User:
        if not consent:
            raise ValidationFailed("Для регистрации нужно согласие на обработку персональных данных")
        if self.get_by_email(email):
            raise ConflictError("Пользователь с таким адресом уже зарегистрирован")
        user = User(
            email=normalize_email(email),
            password_hash=hash_password(password),
            role=role,
            consent_at=datetime.now(UTC),
        )
        self.db.add(user)
        try:
            self.db.commit()
        except IntegrityError as exc:  # concurrent registration of the same e-mail
            self.db.rollback()
            raise ConflictError("Пользователь с таким адресом уже зарегистрирован") from exc
        return user

    def authenticate(self, email: str, password: str) -> User:
        user = self.get_by_email(email)
        if not user:
            verify_password(password, _DUMMY_HASH)
            raise AuthError("Неверный адрес почты или пароль")
        if not verify_password(password, user.password_hash):
            raise AuthError("Неверный адрес почты или пароль")
        return user

    def issue_tokens(self, user: User) -> TokenPair:
        token, jti, expires_at = create_refresh_token(user.id)
        self.db.add(RefreshToken(user_id=user.id, jti=jti, expires_at=expires_at))
        self.db.commit()
        return TokenPair(
            access_token=create_access_token(user.id, user.role),
            refresh_token=token,
            expires_in=get_settings().access_token_ttl_minutes * 60,
        )

    def refresh(self, refresh_token: str) -> tuple[User, TokenPair]:
        """Rotate a refresh token: the old one is revoked, a new pair is issued."""
        record = self._active_refresh_record(refresh_token)
        user = self.db.get(User, record.user_id)
        if not user:
            raise AuthError("Сессия недействительна, войдите заново")
        record.revoked_at = datetime.now(UTC)
        return user, self.issue_tokens(user)

    def logout(self, refresh_token: str) -> None:
        try:
            record = self._active_refresh_record(refresh_token)
        except AuthError:
            return
        record.revoked_at = datetime.now(UTC)
        self.db.commit()

    def delete_account(self, user: User, password: str) -> None:
        """Remove the user with all builds and tokens (152-FZ: right to erasure)."""
        if not verify_password(password, user.password_hash):
            raise AuthError("Неверный пароль")
        self.db.delete(user)
        self.db.commit()

    def ensure_admin(self, email: str, password: str) -> User:
        """Create the administrator from settings if it does not exist yet."""
        user = self.get_by_email(email)
        if user:
            if user.role != "admin":
                user.role = "admin"
                self.db.commit()
            return user
        return self.register(email, password, consent=True, role="admin")

    def _active_refresh_record(self, refresh_token: str) -> RefreshToken:
        try:
            payload = decode_token(refresh_token, "refresh")
        except TokenError as exc:
            raise AuthError("Сессия истекла, войдите заново") from exc
        record = self.db.scalar(select(RefreshToken).where(RefreshToken.jti == payload.get("jti")))
        if not record or record.revoked_at is not None or record.expires_at < datetime.now(UTC):
            raise AuthError("Сессия истекла, войдите заново")
        return record
