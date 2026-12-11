"""Catalog consistency check: ``uv run python -m orange_core.i18n.check [--root DIR] [--error-codes]``.

Compares every locale against the source locale ``en``:

* the same catalog files exist and contain identical key sets;
* every message is valid ICU (supported subset) and non-empty;
* each translation uses exactly the same placeholder names as the source;
* a translation identical to its source message that still contains a Latin word of >= 3 letters
  (placeholders removed) is reported as **untranslated** — unless the key is in
  :data:`UNTRANSLATED_ALLOWED` (names that read the same in Chinese: literature sources, providers,
  protocols, venue systems, tools, formats, the product itself; command / config / path examples;
  language names in their own language);
* placeholder ``locale`` is reserved (it is the keyword argument of ``t()``);
* no ``#`` inside a ``select`` nested in a ``plural`` case: ICU and FormatJS print it literally
  there, so the author almost certainly meant the number (nest the plural inside the select);
* keys start with their namespace (enforced when loading).

``--error-codes`` additionally imports every ``orange_core`` module and verifies that each
``OrangeError`` subclass has an ``errors.<code>`` message.

Exit status 0 when clean, 1 with a readable report otherwise.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from orange_core.i18n import SOURCE_LOCALE, CatalogError, load_catalog_dir
from orange_core.i18n.icu import ICUSyntaxError, Node, PluralArg, SelectArg, argument_names, parse

__all__ = [
    "UNTRANSLATED_ALLOWED",
    "Problem",
    "check_catalogs",
    "check_error_codes",
    "has_literal_pound_under_plural",
    "looks_untranslated",
    "main",
]

RESERVED_PLACEHOLDERS = frozenset({"locale"})

#: Keys whose translation is legitimately identical to the English source: names that read the same
#: in Chinese. A pattern ending in ``.*`` covers the whole group (every member is such a name).
#: Keep this list small: a new entry needs a reason, not convenience.
UNTRANSLATED_ALLOWED: tuple[str, ...] = (
    # the product itself
    "common.app_name",
    "common.actor.system",
    "cli.chat.role_assistant",
    # language names in their own language (English / 简体中文)
    "common.locale.*",
    # literature sources and identifier schemes
    "literature.source.*",
    "cli.ref.method.*",
    "web.references.method.*",
    "cli.ref.origin.arxiv_pdf",
    "web.references.origin.arxiv_pdf",
    # model providers, API protocols, model family names
    "models.provider.*",
    "models.protocol.*",
    "models.kind.gemini",
    # venue evaluation systems and the ISSN standard
    "cli.venue.system.*",
    "venues.system.*",
    "cli.venue.facts.issn",
    # tools and services (doctor checks, components, engines, mirrors)
    "cli.doctor.check.matlab",
    "cli.doctor.check.tex_biber",
    "cli.doctor.check.tex_tectonic",
    "cli.doctor.mirror.hf_endpoint",
    "cli.doctor.mirror.modelscope_endpoint",
    "cli.doctor.mirror.pypi_index",
    "server.doctor.matlab",
    "server.doctor.tex_biber",
    "server.doctor.tex_tectonic",
    "components.grobid.title",
    "components.provides.tex",
    "components.source.huggingface",
    "papers.engine.tectonic",
    "cli.compute.field.python",
    # formats and algorithms
    "web.results.data.col.sha",
    "web.results.table.csv",
    "web.results.table.tex",
    # command, config and path examples (shown verbatim in every language)
    "cli.migrate.skill_cmd_diff",
    "cli.migrate.skill_cmd_keep",
    "cli.migrate.skill_cmd_override",
    "web.models_override.placeholder",
    "web.paper.external.path_placeholder",
    "web.runs.import.path_placeholder",
)

_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")


def _untranslated_allowed(key: str) -> bool:
    return any(
        key == pattern or (pattern.endswith(".*") and key.startswith(pattern[:-1]))
        for pattern in UNTRANSLATED_ALLOWED
    )


def _without_placeholders(pattern: str) -> str:
    text = pattern
    while True:
        reduced = _PLACEHOLDER_RE.sub(" ", text)
        if reduced == text:
            return text
        text = reduced


def looks_untranslated(source_pattern: str, pattern: str, key: str) -> bool:
    """``pattern`` is identical to the English source and still contains a Latin word of >= 3
    letters (placeholders removed) — an untranslated message, unless the key is an allowed name."""
    if pattern != source_pattern or _untranslated_allowed(key):
        return False
    return bool(_LATIN_WORD_RE.search(_without_placeholders(pattern)))


@dataclass(frozen=True)
class Problem:
    locale: str
    file: str
    key: str | None
    message: str

    def __str__(self) -> str:
        where = f"{self.locale}/{self.file}" + (f"  {self.key}" if self.key else "")
        return f"{where}: {self.message}"


def _names(pattern: str) -> set[str] | ICUSyntaxError:
    try:
        return argument_names(pattern)
    except ICUSyntaxError as exc:
        return exc


def _literal_pound(nodes: tuple[Node, ...], *, in_plural: bool, direct: bool) -> bool:
    """``#`` text below a plural but not directly in its case (directly there, ``#`` text was quoted)."""
    for node in nodes:
        if isinstance(node, str):
            if in_plural and not direct and "#" in node:
                return True
        elif isinstance(node, PluralArg):
            if any(_literal_pound(sub, in_plural=True, direct=True) for _, sub in node.options):
                return True
        elif isinstance(node, SelectArg):
            if any(_literal_pound(sub, in_plural=in_plural, direct=False) for _, sub in node.options):
                return True
    return False


def has_literal_pound_under_plural(pattern: str) -> bool:
    """True if ``#`` occurs as text inside a ``select`` nested in a ``plural`` case (likely a mistake)."""
    return _literal_pound(parse(pattern), in_plural=False, direct=False)


def _pound_problem(locale: str, fname: str, key: str, pattern: str) -> Problem | None:
    if has_literal_pound_under_plural(pattern):
        return Problem(
            locale,
            fname,
            key,
            "'#' inside a select nested in a plural is printed literally (ICU / FormatJS); "
            "nest the plural inside the select to show the number",
        )
    return None


def check_catalogs(root: Path, source: str = SOURCE_LOCALE) -> tuple[list[Problem], dict[str, int]]:
    """Return ``(problems, stats)``; ``stats`` maps locale → number of keys."""
    problems: list[Problem] = []
    stats: dict[str, int] = {}
    locales = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    if source not in locales:
        return [Problem(source, "-", None, f"source locale directory missing under {root}")], stats

    loaded: dict[str, dict[str, dict[str, str]]] = {}
    for loc in locales:
        try:
            loaded[loc] = load_catalog_dir(root / loc)
        except CatalogError as exc:
            problems.append(Problem(loc, exc.details.get("path", "-"), exc.details.get("key"), exc.message))
            loaded[loc] = {}
        stats[loc] = sum(len(d) for d in loaded[loc].values())

    src = loaded[source]
    src_names: dict[tuple[str, str], set[str]] = {}
    for fname, data in src.items():
        for key, pattern in data.items():
            if not pattern.strip():
                problems.append(Problem(source, fname, key, "empty message"))
            names = _names(pattern)
            if isinstance(names, ICUSyntaxError):
                problems.append(
                    Problem(source, fname, key, f"invalid ICU: {names.reason} (pos {names.position})")
                )
                continue
            reserved = names & RESERVED_PLACEHOLDERS
            if reserved:
                problems.append(
                    Problem(source, fname, key, f"reserved placeholder name(s): {sorted(reserved)}")
                )
            pound = _pound_problem(source, fname, key, pattern)
            if pound is not None:
                problems.append(pound)
            src_names[(fname, key)] = names

    for loc in locales:
        if loc == source:
            continue
        target = loaded[loc]
        for fname in sorted(src.keys() - target.keys()):
            problems.append(Problem(loc, fname, None, f"file missing (present in {source})"))
        for fname in sorted(target.keys() - src.keys()):
            problems.append(Problem(loc, fname, None, f"file not present in {source}"))
        for fname in sorted(src.keys() & target.keys()):
            s_keys, t_keys = set(src[fname]), set(target[fname])
            for key in sorted(s_keys - t_keys):
                problems.append(Problem(loc, fname, key, "missing translation"))
            for key in sorted(t_keys - s_keys):
                problems.append(Problem(loc, fname, key, f"key not present in {source}"))
            for key in sorted(s_keys & t_keys):
                pattern = target[fname][key]
                if not pattern.strip():
                    problems.append(Problem(loc, fname, key, "empty message"))
                if looks_untranslated(src[fname][key], pattern, key):
                    problems.append(
                        Problem(
                            loc,
                            fname,
                            key,
                            f"untranslated: identical to the {source} message; translate it, or add the "
                            "key to UNTRANSLATED_ALLOWED if the name reads the same in this language",
                        )
                    )
                names = _names(pattern)
                if isinstance(names, ICUSyntaxError):
                    problems.append(
                        Problem(loc, fname, key, f"invalid ICU: {names.reason} (pos {names.position})")
                    )
                    continue
                pound = _pound_problem(loc, fname, key, pattern)
                if pound is not None:
                    problems.append(pound)
                expected = src_names.get((fname, key))
                if expected is not None and names != expected:
                    missing = sorted(expected - names)
                    extra = sorted(names - expected)
                    detail = ", ".join(
                        part
                        for part in (
                            f"missing {missing}" if missing else "",
                            f"extra {extra}" if extra else "",
                        )
                        if part
                    )
                    problems.append(Problem(loc, fname, key, f"placeholders differ from {source}: {detail}"))
    return problems, stats


def check_error_codes(root: Path, source: str = SOURCE_LOCALE) -> list[Problem]:
    """Every ``OrangeError`` subclass defined in importable ``orange_core`` modules has ``errors.<code>``."""
    import importlib
    import pkgutil

    import orange_core
    from orange_core.errors import OrangeError

    problems: list[Problem] = []
    for info in pkgutil.walk_packages(orange_core.__path__, "orange_core."):
        if info.name.endswith(("__main__", ".check")) or ".testing" in info.name:
            continue
        try:
            importlib.import_module(info.name)
        except Exception as exc:  # a broken module is reported, not fatal for the check
            problems.append(Problem(source, "-", None, f"cannot import {info.name}: {exc}"))

    keys: set[str] = set()
    for data in load_catalog_dir(root / source).values():
        keys.update(data)

    seen: set[type] = set()
    stack = [OrangeError]
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        stack.extend(cls.__subclasses__())
        if not cls.__module__.startswith("orange_core"):
            continue
        key = f"errors.{cls.code}"
        if key not in keys:
            problems.append(
                Problem(source, "errors*.json", key, f"no message for {cls.__module__}.{cls.__qualname__}")
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m orange_core.i18n.check", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--root", type=Path, default=None, help="locales directory (default: content/locales)"
    )
    parser.add_argument(
        "--error-codes", action="store_true", help="also require errors.<code> for every OrangeError"
    )
    ns = parser.parse_args(argv)
    if ns.root is None:
        from orange_core.resources import locales_root

        root = locales_root()
    else:
        root = ns.root
    problems, stats = check_catalogs(root)
    if ns.error_codes:
        problems.extend(check_error_codes(root))
    if problems:
        print(f"i18n check FAILED ({len(problems)} problem(s)) in {root}:")
        for p in sorted(problems, key=lambda p: (p.locale, p.file, p.key or "")):
            print(f"  - {p}")
        return 1
    summary = ", ".join(f"{loc}: {n} keys" for loc, n in sorted(stats.items()))
    print(f"i18n check OK ({summary})")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
