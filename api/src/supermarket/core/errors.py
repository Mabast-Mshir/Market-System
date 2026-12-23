from typing import Any


class DomainError(Exception):
    code: str = "error"
    status: int = 400

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details = details


class NotFound(DomainError):
    code = "not_found"
    status = 404


class Conflict(DomainError):
    code = "conflict"
    status = 409


class ValidationFailed(DomainError):
    code = "validation_failed"
    status = 422


class PermissionDenied(DomainError):
    code = "forbidden"
    status = 403


class NotAuthenticated(DomainError):
    code = "not_authenticated"
    status = 401


class PayloadTooLarge(DomainError):
    code = "file_too_large"
    status = 413


class TooManyRequests(DomainError):
    code = "too_many_requests"
    status = 429
