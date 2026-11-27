"""Locating Orange's bundled content (prompts, locales, venue profiles, model catalog, skills, templates).

Resolution order for :func:`content_root`:

1. ``ORANGE_CONTENT_ROOT`` environment variable (developer / test override);
2. an installed wheel: ``orange_core/_content`` (the build copies ``content/`` there) — checked
   before the walk-up so an installed Orange never picks up some unrelated ``content/`` folder;
3. a repository checkout: walk up from this file to the Orange repository root, recognised by
   ``packages/orange-core/pyproject.toml`` and ``content/locales/``, and return ``<repo>/content``.

The result is cached; call :func:`clear_cache` after changing the environment in tests.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from orange_core.errors import OrangeError

__all__ = [
    "ContentMissing",
    "catalog_root",
    "clear_cache",
    "content_root",
    "find_content_root",
    "locales_root",
    "prompts_root",
    "skills_root",
    "templates_root",
    "venues_root",
]

ENV_CONTENT_ROOT = "ORANGE_CONTENT_ROOT"


class ContentMissing(OrangeError):
    """Orange's bundled ``content/`` directory could not be found (broken install)."""

    code = "resources.content_missing"
    http_status = 500


def find_content_root(module_file: Path) -> Path | None:
    """Content directory for a copy of ``orange_core`` whose ``resources.py`` is ``module_file``.

    The bundled ``orange_core/_content`` wins; otherwise walk up to an Orange repository root, which
    must contain ``packages/orange-core/pyproject.toml`` and ``content/locales/`` (merely having some
    ``content/`` and ``packages/`` folders — e.g. a home or project directory above an installed
    wheel — is not enough).
    """
    bundled = module_file.parent / "_content"
    if bundled.is_dir():
        return bundled
    for parent in module_file.parents:
        if (parent / "packages" / "orange-core" / "pyproject.toml").is_file() and (
            parent / "content" / "locales"
        ).is_dir():
            return parent / "content"
    return None


@lru_cache(maxsize=1)
def _resolve_content_root(env_value: str | None) -> Path:
    if env_value:
        path = Path(env_value).expanduser().resolve()
        if not path.is_dir():
            raise ContentMissing(
                f"{ENV_CONTENT_ROOT}={env_value} is not a directory", details={"path": str(path)}
            )
        return path
    here = Path(__file__).resolve()
    found = find_content_root(here)
    if found is not None:
        return found
    raise ContentMissing(
        "Orange content directory not found (neither a repository checkout nor orange_core/_content)",
        details={"searched_from": str(here)},
    )


def content_root() -> Path:
    """Absolute path of the ``content/`` directory (see module docstring for the lookup order)."""
    return _resolve_content_root(os.environ.get(ENV_CONTENT_ROOT) or None)


def clear_cache() -> None:
    _resolve_content_root.cache_clear()


def prompts_root() -> Path:
    """``content/prompts`` — ``<role>/<name>.md`` prompt templates (see :mod:`orange_core.prompts`)."""
    return content_root() / "prompts"


def locales_root() -> Path:
    """``content/locales`` — ``<locale>/<namespace>.json`` ICU message catalogs."""
    return content_root() / "locales"


def venues_root() -> Path:
    """``content/kb-venues`` — built-in venue and tier profiles (YAML)."""
    return content_root() / "kb-venues"


def catalog_root() -> Path:
    """``content/catalog`` — built-in model catalog snapshot and provider presets."""
    return content_root() / "catalog"


def skills_root() -> Path:
    """``content/skills`` — L0 built-in skills (SKILL.md folders)."""
    return content_root() / "skills"


def templates_root() -> Path:
    """``content/templates`` — workspace / paper / report templates."""
    return content_root() / "templates"
