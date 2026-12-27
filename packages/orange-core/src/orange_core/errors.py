"""Domain error base class. Every error has a stable ``code`` used for HTTP mapping and i18n
(message key ``errors.<code>`` in content/locales)."""

from __future__ import annotations

from typing import Any


class OrangeError(Exception):
    code: str = "orange.error"
    http_status: int = 400

    def __init__(self, message: str = "", *, details: dict[str, Any] | None = None):
        super().__init__(message or self.code)
        self.message = message or self.code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class NotFoundError(OrangeError):
    code = "not_found"
    http_status = 404


class ConflictError(OrangeError):
    """Optimistic-concurrency failure: the entity's revision changed since the client read it."""

    code = "conflict"
    http_status = 409


class ValidationFailed(OrangeError):
    code = "validation_failed"
    http_status = 422


class ReadOnlyWorkspace(OrangeError):
    """Workspace schema is newer than this program (plan §5.19)."""

    code = "workspace.read_only"
    http_status = 423


class PriceUnknown(ValidationFailed):
    """A configured remote model cannot be charged to a budget."""

    code = "budget.price_unknown"


class BudgetExceeded(OrangeError):
    code = "budget.exceeded"
    http_status = 402


class PermissionDenied(OrangeError):
    code = "permission_denied"
    http_status = 403
