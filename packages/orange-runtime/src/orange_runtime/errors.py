"""Runtime-specific error codes and provider-error classification.

Domain code only ever needs to catch the ``orange_core.runtime_api`` base classes; the subclasses here
carry a more precise ``code`` for the UI (messages ``errors.<code>`` in
``content/locales/<locale>/errors.runtime.json``).

:func:`is_transient_api_error` / :func:`api_error_summary` classify pydantic-ai provider errors the
same way for chat calls (:mod:`orange_runtime.runtime`) and embeddings
(:mod:`orange_runtime.embeddings`): ``details["transient"]`` is true only for errors worth retrying
later (rate limits, overload, 5xx, connection problems), never for bad keys or bad requests.
"""

from __future__ import annotations

from typing import Any

from orange_core.errors import ConflictError, NotFoundError, ValidationFailed
from orange_core.runtime_api import RuntimeFailure
from pydantic_ai import ModelAPIError, ModelHTTPError

__all__ = [
    "TRANSIENT_HTTP_STATUS",
    "ConversationConflictError",
    "ConversationNotFound",
    "ConversationTitleInvalid",
    "InvalidAnswer",
    "UsageLimitReached",
    "api_error_summary",
    "is_transient_api_error",
]

#: HTTP statuses after which the same request may succeed later.
TRANSIENT_HTTP_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})


class UsageLimitReached(RuntimeFailure):
    """The call needed more model requests (``AgentCall.max_requests``) than it was allowed."""

    code = "runtime.usage_limit"


class InvalidAnswer(RuntimeFailure):
    """An answer to an ``ask_user_question`` call does not fit the question (unknown option, etc.)."""

    code = "runtime.invalid_answer"
    http_status = 422


class ConversationNotFound(NotFoundError):
    """No conversation with this id is stored under the requested scope."""

    code = "chat.conversation_not_found"


class ConversationConflictError(ConflictError):
    """A turn was saved while the conversation was being renamed or deleted; retries were exhausted."""

    code = "chat.conversation_conflict"


class ConversationTitleInvalid(ValidationFailed):
    """A conversation title must be 1..200 characters after stripping whitespace."""

    code = "chat.title_invalid"


def is_transient_api_error(exc: BaseException) -> bool:
    """True for provider errors worth retrying later (429/5xx/timeouts/connection errors), else False."""
    if isinstance(exc, ModelHTTPError):
        return exc.status_code in TRANSIENT_HTTP_STATUS
    return isinstance(exc, ModelAPIError)  # connection errors, timeouts


def api_error_summary(exc: BaseException) -> dict[str, Any]:
    """JSON-safe ``{"type", "status_code"?, "model"?}`` of a provider error (no response body)."""
    summary: dict[str, Any] = {"type": type(exc).__name__}
    if isinstance(exc, ModelHTTPError):
        summary["status_code"] = exc.status_code
    if isinstance(exc, ModelAPIError):
        summary["model"] = exc.model_name
    return summary
