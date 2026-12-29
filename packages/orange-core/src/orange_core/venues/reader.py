"""Reading profile files nobody reviewed (the ``user`` and ``workspace`` layers and imports), and the
field-level errors shown for them.

The reader is strict: a size limit, no anchors or aliases (a small file cannot expand), bounded nesting,
no duplicate keys, and every parser error is caught, so a broken file never stops other profiles from
loading. Errors name the field and a stable code; **they never carry file content** (no YAML snippet, no
input value).
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from orange_core.i18n import t

__all__ = [
    "MAX_DEPTH",
    "MAX_PROFILE_BYTES",
    "FieldError",
    "ProfileReadError",
    "field_error",
    "field_error_text",
    "field_errors",
    "number_errors",
    "read_bytes",
    "strict_load",
]

MAX_PROFILE_BYTES = 256 * 1024
MAX_DEPTH = 20
#: the largest integer of an own profile (a longer one cannot even be written out again)
MAX_INTEGER = 10**9

#: pydantic context values that are limits of the schema, never input
_SAFE_PARAMS = ("ge", "gt", "le", "lt", "min_length", "max_length", "expected", "kind", "prefix")
_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
#: field name → code of a plain ``value_error``
_VALUE_CODES = {
    "id": "invalid_id",
    "issn": "invalid_issn",
    "eissn": "invalid_issn",
    "url": "invalid_url",
    "source_url": "invalid_url",
    "languages": "invalid_language",
    "article_types": "invalid_article_type",
    "exemplars": "invalid_doi",
    "openalex_id": "invalid_source_id",
    "schema_version": "invalid_schema_version",
    "weights": "invalid_weights",
}


class FieldError(BaseModel):
    """One problem of one field (``field`` dotted, ``""`` = the whole file)."""

    field: str = ""
    code: str
    params: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    """English."""


class ProfileReadError(Exception):
    """A profile file or text cannot be used."""

    def __init__(self, errors: Sequence[FieldError]) -> None:
        super().__init__("; ".join(describe(e) for e in errors))
        self.errors = list(errors)


def describe(error: FieldError) -> str:
    return f"{error.field or '<file>'}: {error.message}"


def field_error_text(error: FieldError, locale: str | None = None) -> str:
    """The localized sentence of an error (``venues.profile.error.<code>``; unknown codes: ``other``)."""
    params: dict[str, Any] = {
        "limit": "",
        "line": "",
        "expected": "",
        "kind": "",
        "prefix": "",
        "code": error.code,
        **error.params,
    }
    key = f"venues.profile.error.{error.code}"
    text = t(key, locale, **params)
    return t("venues.profile.error.other", locale, **params) if text == key else text


def field_error(field: str, code: str, **params: Any) -> FieldError:
    error = FieldError(field=field, code=code, params=params)
    error.message = field_error_text(error, "en")
    return error


def _loc(parts: Sequence[Any]) -> list[str]:
    """``loc`` as safe path segments (a key from the file that is not a plain name becomes ``?``)."""
    out = []
    for part in parts:
        text = str(part)
        out.append(text if isinstance(part, int) or _SAFE_NAME.match(text) else "?")
    return out


#: rules that look at the whole profile → the field the user has to change
_RULE_FIELDS = {
    "id_kind_mismatch": "id",
    "system_twice": "systems",
    "invalid_tier": "systems",
    "invalid_system_id": "systems",
    "disclaimer_missing": "disclaimer",
    "low_confidence_required": "default_confidence",
    "criteria_ids_twice": "review_criteria",
    "provenance_unknown_field": "field_provenance",
}


def field_errors(exc: ValidationError) -> list[FieldError]:
    out: list[FieldError] = []
    for item in exc.errors(include_url=False, include_input=False):
        loc = [p for p in item["loc"] if p not in ("[key]",)]
        code = item["type"]
        if code == "value_error":
            name = next((str(p) for p in reversed(loc) if isinstance(p, str)), "")
            code = _VALUE_CODES.get(name, "invalid_value")
        params: dict[str, Any] = {}
        for key, value in (item.get("ctx") or {}).items():
            if key in _SAFE_PARAMS:
                params[key] = value if isinstance(value, int | float | str) else str(value)
        limit = next((params[k] for k in ("ge", "gt", "le", "lt", "max_length", "min_length") if k in params), None)
        if limit is not None:
            params["limit"] = limit
        where = ".".join(_loc(loc)) or _RULE_FIELDS.get(code, "")
        system = str((item.get("ctx") or {}).get("system", ""))
        if code == "invalid_tier" and _SAFE_NAME.match(system):
            where = f"systems.{system}.tier"
        out.append(field_error(where, code, **params))
    return out


def number_errors(value: Any, path: tuple[Any, ...] = ()) -> list[FieldError]:
    """Infinite and huge numbers anywhere in a profile dumped in Python mode (JSON mode would turn an
    infinite number into nothing)."""
    if isinstance(value, dict):
        items: Any = ((getattr(k, "value", k), v) for k, v in value.items())
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        where = ".".join(_loc(path))
        if isinstance(value, float) and not math.isfinite(value):
            return [field_error(where, "finite_number")]
        if isinstance(value, int) and abs(value) > MAX_INTEGER:
            return [field_error(where, "less_than_equal", limit=MAX_INTEGER)]
        return []
    return [error for key, item in items for error in number_errors(item, (*path, key))]


class _Refused(Exception):
    def __init__(self, code: str, line: int) -> None:
        super().__init__(code)
        self.code = code
        self.line = line


class _StrictLoader(yaml.SafeLoader):
    _depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        event = self.peek_event()
        line = event.start_mark.line + 1
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise _Refused("yaml_alias", line)
        self._depth += 1
        if self._depth > MAX_DEPTH:
            raise _Refused("yaml_too_deep", line)
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def compose_mapping_node(self, anchor: Any) -> Any:
        node = super().compose_mapping_node(anchor)
        seen: set[tuple[str, str]] = set()
        for key, _value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                raise _Refused("yaml_value", key.start_mark.line + 1)
            if (key.tag, key.value) in seen:
                raise _Refused("yaml_duplicate_key", key.start_mark.line + 1)
            seen.add((key.tag, key.value))
        return node


def read_bytes(path: Any) -> bytes:
    """The file's bytes, refused when larger than the limit."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_PROFILE_BYTES + 1)
    except FileNotFoundError as exc:
        raise ProfileReadError([field_error("", "file_not_found")]) from exc
    except OSError as exc:
        raise ProfileReadError([field_error("", "file_unreadable")]) from exc
    if len(data) > MAX_PROFILE_BYTES:
        raise ProfileReadError([field_error("", "file_too_large", limit=MAX_PROFILE_BYTES)])
    return data


def strict_load(data: bytes | str) -> Any:
    """The YAML document of ``data``; raises :class:`ProfileReadError`."""
    try:
        if isinstance(data, bytes):
            if len(data) > MAX_PROFILE_BYTES:
                raise ProfileReadError([field_error("", "file_too_large", limit=MAX_PROFILE_BYTES)])
            text = data.decode("utf-8")
        else:
            if len(data.encode("utf-8")) > MAX_PROFILE_BYTES:
                raise ProfileReadError([field_error("", "file_too_large", limit=MAX_PROFILE_BYTES)])
            text = data
        return yaml.load(text, Loader=_StrictLoader)
    except ProfileReadError:
        raise
    except _Refused as exc:
        raise ProfileReadError([field_error("", exc.code, line=exc.line)]) from None
    except UnicodeError:
        raise ProfileReadError([field_error("", "file_unreadable")]) from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else 0
        raise ProfileReadError([field_error("", "yaml_syntax", line=line)]) from None
    except RecursionError:
        raise ProfileReadError([field_error("", "yaml_too_deep", line=0)]) from None
    except Exception:  # the constructors raise plain errors for impossible dates, numbers, …
        raise ProfileReadError([field_error("", "yaml_value", line=0)]) from None
