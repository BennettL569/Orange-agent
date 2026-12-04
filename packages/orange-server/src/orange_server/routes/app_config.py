"""``GET/PATCH /config`` — app-level settings (``<ORANGE_HOME>/config.toml``, :class:`AppConfig`).

* ``GET /config`` → the app config as JSON. It never carries secrets: API keys live in the secret
  store (``key_ref`` is only the id of a stored key) and hand-written keys that look like secrets
  (``api_key``, ``token``, ``password`` …) are left out.
* ``PATCH /config`` with a deep-merge patch (objects merge, lists and scalars replace, ``null``
  resets a key to its default) → the updated config. The server re-reads the file first
  (:meth:`AppState.edit_app_config`), saves it with :func:`orange_core.config.save_app_config`, and
  its in-memory state follows: provider resolver, routing, cached exploration services.

Refused patches (422): ``schema_version`` (``validation_failed``), any ``key_ref`` (keys are set with
``PUT /providers/{id}/key`` / ``POST /apis``; ``config.read_only_key``), any key that looks like a
secret (``config.secret_not_allowed``: it would be written to ``config.toml`` in clear text) and any
key that is not an ``AppConfig`` setting (``config.unknown_key``: ``config.toml`` keeps unknown keys
it was written with, but the API never adds one - ``{"server": {"host": …}}`` would look like a
setting that does something).
The CLI's ``orange config set --app`` and the web Settings page use these endpoints.
"""

from __future__ import annotations

import re
import types
import typing
from typing import Annotated, Any

from fastapi import APIRouter, Body
from orange_core.config import AppConfig, patch_config
from orange_core.errors import ValidationFailed
from pydantic import BaseModel

from orange_server.approvals import check_permission_patch
from orange_server.routes import StateDep

__all__ = ["ReadOnlyConfigKey", "SecretNotAllowed", "UnknownConfigKey", "app_config_json", "router"]

router = APIRouter(tags=["config"])

#: Keys that hold (or look like they hold) a secret value.
_SECRET_KEY = re.compile(
    r"(?:^|[_\-.])(?:api[_\-]?key|apikey|secret|secret[_\-]?key|password|passwd|passphrase|token|"
    r"access[_\-]?token|refresh[_\-]?token|private[_\-]?key|credentials?)$",
    re.IGNORECASE,
)
_READ_ONLY_KEYS = frozenset({"key_ref"})


class SecretNotAllowed(ValidationFailed):
    """A config patch tried to store a secret value in ``config.toml``."""

    code = "config.secret_not_allowed"


class ReadOnlyConfigKey(ValidationFailed):
    """A config patch tried to change a key that is managed through another endpoint."""

    code = "config.read_only_key"


def _is_secret_key(name: str) -> bool:
    return bool(_SECRET_KEY.search(name))


def _without_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_secrets(v) for k, v in value.items() if not _is_secret_key(str(k))}
    if isinstance(value, list):
        return [_without_secrets(v) for v in value]
    return value


def app_config_json(config: AppConfig) -> dict[str, Any]:
    """JSON of the app config without secret-looking keys (see the module docstring)."""
    data = _without_secrets(config.model_dump(mode="json"))
    assert isinstance(data, dict)
    return data


def _check_patch(value: Any, path: str = "") -> None:
    if not isinstance(value, dict):
        return
    for key, item in value.items():
        name = str(key)
        dotted = f"{path}.{name}" if path else name
        if name in _READ_ONLY_KEYS:
            raise ReadOnlyConfigKey(
                f"{dotted} cannot be changed here: store API keys with the provider / API endpoints",
                details={"key": dotted},
            )
        if _is_secret_key(name):
            raise SecretNotAllowed(
                f"{dotted} looks like a secret; secrets are kept in the secret store, never in config.toml",
                details={"key": dotted},
            )
        _check_patch(item, dotted)


class UnknownConfigKey(ValidationFailed):
    """A config patch named a key that is not an app setting."""

    code = "config.unknown_key"


def _model_of(annotation: Any) -> tuple[type[BaseModel] | None, bool]:
    """``(model, keyed)``: the settings model a value of ``annotation`` is checked against, and
    whether the value is a ``dict[str, model]`` (free keys, model values)."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        for arg in typing.get_args(annotation):
            if arg is not type(None):
                return _model_of(arg)
        return None, False
    if origin is dict:
        args = typing.get_args(annotation)
        inner = args[1] if len(args) == 2 else None
        model, _ = _model_of(inner)
        return model, True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, False
    return None, False


def _check_known(model: type[BaseModel], value: Any, path: str = "") -> None:
    """Refuse patch keys that ``model`` does not define (recursing into nested settings)."""
    if not isinstance(value, dict):
        return
    for key, item in value.items():
        name = str(key)
        dotted = f"{path}.{name}" if path else name
        field = model.model_fields.get(name)
        if field is None:
            raise UnknownConfigKey(f"{dotted} is not an app setting", details={"key": dotted, "field": dotted})
        sub, keyed = _model_of(field.annotation)
        if sub is None or not isinstance(item, dict):
            continue
        if keyed:
            for sub_key, sub_item in item.items():
                _check_known(sub, sub_item, f"{dotted}.{sub_key}")
        else:
            _check_known(sub, item, dotted)


@router.get("/config")
def get_app_config(state: StateDep) -> dict[str, Any]:
    """App-level settings (``config.toml``) as JSON; never contains secrets."""
    return app_config_json(state.app_config)


@router.patch("/config")
def patch_app_config(state: StateDep, patch: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    """Deep-merge ``patch`` into ``config.toml``, save it and apply it to the running server."""
    if not isinstance(patch, dict):
        raise ValidationFailed("the config patch must be a JSON object")
    if "schema_version" in patch:
        raise ValidationFailed(
            "schema_version cannot be changed through the API", details={"key": "schema_version"}
        )
    _check_patch(patch)
    _check_known(AppConfig, patch)
    def edit(current: AppConfig) -> AppConfig:
        updated = patch_config(current, patch)
        check_permission_patch(patch, updated)  # 422 permissions.unknown_tool
        return updated

    updated = state.edit_app_config(edit)
    return app_config_json(updated)
