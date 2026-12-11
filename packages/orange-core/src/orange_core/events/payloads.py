"""Event payload models: the Python source of truth for every event's ``data`` (ARCHITECTURE.md §4).

Each domain owns a Pydantic model per event type (``<domain>/event_payloads.py``, registered when the
domain's ``events.py`` is imported by :func:`~orange_core.events.load_all_slices`). The models are the
single source of truth: ``scripts/export_schemas.py`` exports them as JSON Schemas into
``schemas/events/`` and generates the web SDK's TypeScript types from those schema files. Do not
hand-edit the exported files.

* :func:`register_payload` binds an event type to its model (registering a different model for the same
  type twice is a developer error).
* :func:`check_payload` validates the **JSON form** of ``data`` (``pydantic_core.to_jsonable_python``
  then ``model_validate``), because the disk and the wire carry the JSON form, not Python objects.
  Unknown types are not validated. A mismatch raises :class:`EventPayloadError` — a developer error
  (a plain ``ValueError``, not an ``OrangeError``): it needs no locale entry and never reaches a user.

Strict test mode
----------------
With ``ORANGE_STRICT_EVENT_PAYLOADS=1`` (also ``true`` / ``yes``), :meth:`EventStore.append` checks every
event before writing it. The autouse ``_orange_isolation`` fixture sets it, so the whole test suite
verifies that the models accept what the code really writes. It is **off by default**: production
behaviour and performance do not change.
"""

from __future__ import annotations

import os
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic_core import to_jsonable_python

__all__ = [
    "ENV_STRICT_EVENT_PAYLOADS",
    "EventPayloadError",
    "check_payload",
    "payload_model",
    "register_payload",
    "registered_payloads",
    "strict_payloads_enabled",
]

#: Environment variable that turns on payload validation in ``EventStore.append`` (tests only).
ENV_STRICT_EVENT_PAYLOADS = "ORANGE_STRICT_EVENT_PAYLOADS"

_REGISTRY: dict[str, type[BaseModel]] = {}


class EventPayloadError(ValueError):
    """An event's ``data`` does not match its registered payload model (a developer error).

    Not an :class:`~orange_core.errors.OrangeError`: it names a bug in an emitter or a model, carries no
    stable user-facing code and needs no locale entry.
    """

    def __init__(self, event_type: str, errors: Any) -> None:
        self.event_type = event_type
        self.errors = errors
        super().__init__(f"event {event_type!r} payload does not match its model: {errors}")


def register_payload(event_type: str, model: type[BaseModel]) -> None:
    """Bind ``event_type`` to its payload ``model``. Re-registering the same model is a no-op; a
    different model for the same type raises :class:`EventPayloadError`."""
    existing = _REGISTRY.get(event_type)
    if existing is not None and existing is not model:
        raise EventPayloadError(
            event_type,
            f"already registered to {existing.__module__}.{existing.__qualname__}, "
            f"cannot register {model.__module__}.{model.__qualname__}",
        )
    _REGISTRY[event_type] = model


def payload_model(event_type: str) -> type[BaseModel] | None:
    """The payload model registered for ``event_type`` (``None`` for an unknown type)."""
    return _REGISTRY.get(event_type)


def registered_payloads() -> dict[str, type[BaseModel]]:
    """Every registered payload model, keyed by event type, sorted by type."""
    return dict(sorted(_REGISTRY.items()))


def check_payload(event_type: str, data: dict[str, Any]) -> None:
    """Validate the JSON form of ``data`` against the model of ``event_type``.

    Unknown types are not validated. A mismatch raises :class:`EventPayloadError` naming the type and
    the validation errors.
    """
    model = _REGISTRY.get(event_type)
    if model is None:
        return
    try:
        model.model_validate(to_jsonable_python(data))
    except ValidationError as exc:
        raise EventPayloadError(event_type, exc.errors(include_url=False)) from exc


def strict_payloads_enabled() -> bool:
    """Whether ``ORANGE_STRICT_EVENT_PAYLOADS`` asks for payload validation on append."""
    return os.environ.get(ENV_STRICT_EVENT_PAYLOADS, "").lower() in {"1", "true", "yes"}
