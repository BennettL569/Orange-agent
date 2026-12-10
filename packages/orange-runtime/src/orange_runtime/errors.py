"""Runtime-specific error codes and provider-error classification.

Domain code only ever needs to catch the ``orange_core.runtime_api`` base classes; the subclasses here
carry a more precise ``code`` for the UI (messages ``errors.<code>`` in
``content/locales/<locale>/errors.runtime.json``).

:func:`is_transient_api_error` / :func:`api_error_summary` classify pydantic-ai provider errors the
same way for structured calls (:mod:`orange_runtime.runtime`) and embeddings
(:mod:`orange_runtime.embeddings`): ``details["transient"]`` is true only for errors worth retrying
later (rate limits, overload, 5xx, connection problems, empty responses), never for bad keys or bad
requests. Job steps retry on it (``orange_server.jobs.context``). pydantic-ai's error categories decide
where they say waiting won't help: a request rejected before or after sending
(``ModelRequestRejectedError`` and its subclasses, incl. ``ModelFeatureUnsupportedError`` since 2.78), a
response that does not match the provider's API (``ModelInvalidResponseError``, 2.75) and exhausted
credits (``ModelQuotaExceededError``, even when the provider sends it as an HTTP 429) are permanent.
"""

from __future__ import annotations

from typing import Any

from orange_core.errors import ConflictError, NotFoundError, ValidationFailed
from orange_core.runtime_api import RuntimeFailure
from pydantic_ai import (
    ModelAPIError,
    ModelHTTPError,
    ModelInvalidResponseError,
    ModelQuotaExceededError,
    ModelRequestRejectedError,
)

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


# A non-HTTP rejection, exhausted credits or an invalid API response is likely to recur on retry.
_PERMANENT_API_ERRORS = (ModelRequestRejectedError, ModelQuotaExceededError, ModelInvalidResponseError)


def is_transient_api_error(exc: BaseException) -> bool:
    """True for provider errors worth retrying later (429/5xx/timeouts/connection errors), else False."""
    if isinstance(exc, ModelQuotaExceededError):  # providers can report exhausted credits as HTTP 429
        return False
    if isinstance(exc, ModelHTTPError):
        return exc.status_code in TRANSIENT_HTTP_STATUS
    if isinstance(exc, _PERMANENT_API_ERRORS):
        return False
    return isinstance(exc, ModelAPIError)  # connection errors, timeouts, empty responses


def api_error_summary(exc: BaseException) -> dict[str, Any]:
    """JSON-safe ``{"type", "status_code"?, "model"?}`` of a provider error (no response body)."""
    summary: dict[str, Any] = {"type": type(exc).__name__}
    if isinstance(exc, ModelHTTPError):
        summary["status_code"] = exc.status_code
    if isinstance(exc, ModelAPIError):
        summary["model"] = exc.model_name
    return summary
