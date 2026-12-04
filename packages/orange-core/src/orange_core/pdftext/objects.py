"""Defensive access to pypdf objects: a malformed PDF gives ``None`` / a default, never an exception
(used by :mod:`orange_core.pdftext.fonts` and :mod:`orange_core.pdftext.visible`)."""

from __future__ import annotations

import math
from typing import Any

__all__ = ["deref", "get", "is_string", "num", "string_bytes"]


def num(value: Any, default: float = 0.0) -> float:
    """``value`` as a finite float (``default`` when it is not one)."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def deref(value: Any) -> Any:
    """The object an indirect reference points to (``value`` itself when it is direct; ``None`` when the
    reference cannot be resolved)."""
    try:
        return value.get_object() if hasattr(value, "get_object") else value
    except Exception:
        return None


def get(obj: Any, key: str, default: Any = None) -> Any:
    """``obj[key]`` resolved (``default`` when ``obj`` is not a dictionary, lacks the key or the value
    cannot be resolved)."""
    try:
        value = obj.get(key, default) if obj is not None else default
        return value.get_object() if hasattr(value, "get_object") else value
    except Exception:
        return default


def is_string(item: Any) -> bool:
    """A string operand (``TextStringObject`` / ``ByteStringObject``), not a name or a number."""
    from pypdf.generic import NameObject

    return isinstance(item, (bytes, str)) and not isinstance(item, NameObject)


def string_bytes(item: Any) -> bytes:
    """The bytes of a string operand (the codes a font shows)."""
    if isinstance(item, bytes):
        return bytes(item)
    original = getattr(item, "original_bytes", None)
    if isinstance(original, bytes):
        return original
    try:
        return str(item).encode("latin-1")
    except UnicodeEncodeError:
        return str(item).encode("utf-16-be")
