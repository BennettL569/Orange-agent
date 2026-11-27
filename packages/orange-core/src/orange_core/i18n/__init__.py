"""Localization (plan §5.13, ARCHITECTURE.md §8).

Catalogs live in ``content/locales/<locale>/<namespace>.json``: a flat JSON object of dotted keys to
ICU MessageFormat strings (subset, see :mod:`orange_core.i18n.icu`). Every key in ``<ns>.json`` must
start with ``<ns>.``. A namespace may be split across several files named ``<ns>.<part>.json``
(e.g. ``errors.points.json``) so each area can own its own error messages; keys still start with
``<ns>.``. ``en`` is the source locale; ``zh-CN`` must have identical keys and placeholders
(``python -m orange_core.i18n.check``).

Lookup: ``t(key, locale=None, **args)`` tries the requested locale, then ``zh-CN`` for other Chinese
variants, then ``en``, and finally returns the key itself. The current locale is a context variable
(:func:`set_locale` / :func:`use_locale`) defaulting to :func:`get_default_locale`.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from orange_core.errors import OrangeError
from orange_core.i18n.icu import ICUSyntaxError, format_message

__all__ = [
    "SOURCE_LOCALE",
    "SUPPORTED_LOCALES",
    "CatalogError",
    "Translator",
    "available_locales",
    "error_message",
    "get_default_locale",
    "get_locale",
    "normalize_locale",
    "reload_catalogs",
    "set_default_locale",
    "set_locale",
    "t",
    "use_locale",
]

log = logging.getLogger(__name__)

SOURCE_LOCALE = "en"
SUPPORTED_LOCALES = ("en", "zh-CN")
_FILE_RE = re.compile(r"^(?P<ns>[a-z][a-z0-9_-]*)(?:\.(?P<part>[a-z0-9_-]+))?\.json$")


class CatalogError(OrangeError):
    """A message catalog file is malformed (bad JSON, non-string value, key outside its namespace)."""

    code = "i18n.catalog_invalid"
    http_status = 500


def normalize_locale(value: str | None) -> str:
    """Canonical locale tag: ``zh``, ``zh_CN``, ``zh-Hans``, ``zh-hans-cn`` → ``zh-CN``; ``en_US`` → ``en``."""
    if not value:
        return SOURCE_LOCALE
    tag = value.strip().replace("_", "-")
    tag = tag.split(".")[0]  # POSIX "zh_CN.UTF-8"
    parts = [p for p in tag.split("-") if p]
    if not parts:
        return SOURCE_LOCALE
    lang = parts[0].lower()
    rest = [p.lower() for p in parts[1:]]
    if lang == "zh":
        if any(p in ("hant", "tw", "hk", "mo") for p in rest):
            return "zh-TW"
        return "zh-CN"
    if lang == "en":
        return "en"
    if not rest:
        return lang
    region = rest[-1].upper() if len(rest[-1]) == 2 else rest[-1].title()
    return f"{lang}-{region}"


def fallback_chain(locale: str) -> list[str]:
    """Lookup order for ``locale`` (always ends with ``en``)."""
    loc = normalize_locale(locale)
    chain = [loc]
    if loc.startswith("zh") and loc != "zh-CN":
        chain.append("zh-CN")
    if SOURCE_LOCALE not in chain:
        chain.append(SOURCE_LOCALE)
    return chain


def load_catalog_dir(directory: Path) -> dict[str, dict[str, str]]:
    """Load one locale directory: ``{file_name: {key: message}}``; validates key prefixes."""
    files: dict[str, dict[str, str]] = {}
    if not directory.is_dir():
        return files
    for path in sorted(directory.glob("*.json")):
        m = _FILE_RE.match(path.name)
        if m is None:
            raise CatalogError(f"unexpected catalog file name {path.name}", details={"path": str(path)})
        namespace = m.group("ns")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise CatalogError(f"{path}: {exc}", details={"path": str(path)}) from exc
        if not isinstance(data, dict):
            raise CatalogError(f"{path}: top level must be a JSON object", details={"path": str(path)})
        for key, value in data.items():
            if not key.startswith(namespace + "."):
                raise CatalogError(
                    f"{path}: key {key!r} must start with '{namespace}.'",
                    details={"path": str(path), "key": key},
                )
            if not isinstance(value, str):
                raise CatalogError(
                    f"{path}: value of {key!r} must be a string", details={"path": str(path), "key": key}
                )
        files[path.name] = data
    return files


class Translator:
    """Message lookup over one ``locales`` root (catalogs cached per locale)."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._cache: dict[str, dict[str, str]] = {}

    @property
    def root(self) -> Path:
        if self._root is None:
            from orange_core.resources import locales_root

            return locales_root()
        return self._root

    def reload(self) -> None:
        self._cache.clear()

    def catalog(self, locale: str) -> dict[str, str]:
        """All messages of ``locale`` merged over its namespace files (no fallback)."""
        loc = normalize_locale(locale)
        cached = self._cache.get(loc)
        if cached is None:
            merged: dict[str, str] = {}
            for name, data in load_catalog_dir(self.root / loc).items():
                dupes = merged.keys() & data.keys()
                if dupes:
                    raise CatalogError(
                        f"duplicate keys in {loc}/{name}: {sorted(dupes)[:5]}", details={"file": name}
                    )
                merged.update(data)
            cached = self._cache[loc] = merged
        return cached

    def available_locales(self) -> list[str]:
        root = self.root
        if not root.is_dir():
            return []
        return sorted(p.name for p in root.iterdir() if p.is_dir() and any(p.glob("*.json")))

    def has(self, key: str, locale: str | None = None) -> bool:
        return any(key in self.catalog(loc) for loc in fallback_chain(locale or get_locale()))

    def t(self, key: str, /, locale: str | None = None, **args: Any) -> str:
        """Translate ``key``; falls back along :func:`fallback_chain`, then returns ``key``.

        Missing arguments are left as ``{name}``; malformed messages and broken catalog files are
        logged and skipped (next locale) — the UI never crashes because of a catalog problem.
        """
        loc = locale or get_locale()
        for candidate in fallback_chain(loc):
            try:
                pattern = self.catalog(candidate).get(key)
            except CatalogError as exc:
                log.error("message catalog %s is broken: %s", candidate, exc.message)
                continue
            if pattern is None:
                continue
            try:
                return format_message(pattern, args, candidate, on_missing="keep")
            except (ICUSyntaxError, TypeError) as exc:
                log.warning("cannot format %s [%s]: %s", key, candidate, exc)
        return key


_current_locale: ContextVar[str | None] = ContextVar("orange_locale", default=None)
_default_locale = SOURCE_LOCALE
_translator = Translator()


def set_default_locale(locale: str) -> None:
    """Process-wide default (e.g. from ``AppConfig.locale.ui_locale``)."""
    global _default_locale
    _default_locale = normalize_locale(locale)


def get_default_locale() -> str:
    return _default_locale


def set_locale(locale: str | None) -> Token[str | None]:
    """Set the locale of the current context (``None`` → default). Returns a token for ``reset``."""
    return _current_locale.set(normalize_locale(locale) if locale else None)


def get_locale() -> str:
    return _current_locale.get() or _default_locale


@contextmanager
def use_locale(locale: str | None) -> Iterator[str]:
    token = set_locale(locale)
    try:
        yield get_locale()
    finally:
        _current_locale.reset(token)


def t(key: str, /, locale: str | None = None, **args: Any) -> str:
    """Translate ``key`` with the bundled catalogs (see :class:`Translator.t`)."""
    return _translator.t(key, locale, **args)


def error_message(code: str, /, locale: str | None = None, **args: Any) -> str:
    """Localized message for an :class:`~orange_core.errors.OrangeError` code (key ``errors.<code>``)."""
    return _translator.t(f"errors.{code}", locale, **args)


def available_locales() -> list[str]:
    """Locales that have at least one catalog file."""
    return _translator.available_locales()


def reload_catalogs() -> None:
    """Drop cached catalogs (after editing files or changing ``ORANGE_CONTENT_ROOT``)."""
    _translator.reload()
