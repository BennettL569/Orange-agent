"""The retrieval language (plan §5.13 "检索语言：不单独设置，由上面几项推导").

Orange derives the language of its literature queries from the workspace's language settings and
the enabled literature sources — it is **not** a config setting. Every built-in source (OpenAlex,
Crossref, arXiv, dblp, OpenReview, Semantic Scholar, DataCite, Europe PMC, …) indexes mostly English
titles and abstracts, so it is searched in English: ``"en"`` whenever an international source is
enabled. ``"zh-CN"`` is added only when a source that is searched in Chinese is enabled *and* the
workspace works in Chinese (``agent_language`` or ``ui_locale`` is zh). The primary retrieval
language is ``"en"`` when any international source is enabled, else ``"zh-CN"``.

:data:`SOURCE_LANGUAGES` is where each source declares the languages it is searched in; a future
Chinese source (a CNKI-like connector) adds its entry here and works without another setting. With
the built-in sources the rule always yields ``("en",)`` today.

Used by: :attr:`orange_core.explore.services.ExploreServices.retrieval_language` (recorded in a
durable job's settings step), the query-writing LLM calls (``literature_scout.search_terms`` writes
its queries in it; explorer cards get an exception instruction for their ``search_queries``), and
:func:`orange_core.literature.queries.build_queries` (``language="en"`` leaves CJK terms out).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from orange_core.i18n import normalize_locale

__all__ = ["SOURCE_LANGUAGES", "primary_retrieval_language", "retrieval_languages", "source_search_languages"]

#: The languages each literature source is searched in (every built-in source is international).
SOURCE_LANGUAGES: Mapping[str, tuple[str, ...]] = {
    "openalex": ("en",),
    "crossref": ("en",),
    "arxiv": ("en",),
    "dblp": ("en",),
    "openreview": ("en",),
    "semantic_scholar": ("en",),
    "datacite": ("en",),
    "europepmc": ("en",),
    "opencitations": ("en",),
    "unpaywall": ("en",),
}


def source_search_languages(
    name: str, source_languages: Mapping[str, tuple[str, ...]] | None = None
) -> tuple[str, ...]:
    """The languages source ``name`` is searched in; an unknown source is international (``en``)."""
    return (SOURCE_LANGUAGES if source_languages is None else source_languages).get(name, ("en",))


def _works_in_chinese(locale: Any) -> bool:
    for value in (getattr(locale, "agent_language", None), getattr(locale, "ui_locale", None)):
        if isinstance(value, str) and normalize_locale(value).startswith("zh"):
            return True
    return False


def retrieval_languages(
    locale: Any,
    enabled_sources: Iterable[str],
    *,
    source_languages: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    """The retrieval languages of a workspace (module docstring). ``locale`` is the config's
    ``[locale]`` section (``agent_language``, ``ui_locale``); ``enabled_sources`` the names of the
    enabled literature sources. ``source_languages`` overrides :data:`SOURCE_LANGUAGES` (a future
    Chinese source, tests). Never empty: with no source enabled at all the default is ``("en",)``."""
    names = list(enabled_sources)
    international = any("en" in source_search_languages(n, source_languages) for n in names)
    chinese = any(
        any(lang.startswith("zh") for lang in source_search_languages(n, source_languages)) for n in names
    )
    out: list[str] = []
    if international:
        out.append("en")
    if chinese and _works_in_chinese(locale):
        out.append("zh-CN")
    if not out:
        out.append("zh-CN" if chinese else "en")
    return tuple(out)


def primary_retrieval_language(
    locale: Any,
    enabled_sources: Iterable[str],
    *,
    source_languages: Mapping[str, tuple[str, ...]] | None = None,
) -> str:
    """The first retrieval language: the one query-writing calls and keyword extraction use."""
    return retrieval_languages(locale, enabled_sources, source_languages=source_languages)[0]
