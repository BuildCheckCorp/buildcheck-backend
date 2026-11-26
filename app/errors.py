"""Domain errors raised by services and translated to HTTP responses in app.main."""

from __future__ import annotations


class DomainError(Exception):
    status_code = 400

    def __init__(self, message: str, **extra: object) -> None:
        """`extra` is added to the JSON error body next to `detail` (machine-readable details)."""
        super().__init__(message)
        self.message = message
        self.extra = extra


class NotFoundError(DomainError):
    status_code = 404


class ConflictError(DomainError):
    status_code = 409


class AuthError(DomainError):
    status_code = 401


class ForbiddenError(DomainError):
    status_code = 403


class ValidationFailed(DomainError):
    status_code = 422
