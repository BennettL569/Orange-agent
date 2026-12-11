"""The derived retrieval language (plan §5.13) and its effect on keyword queries."""

from __future__ import annotations

from types import SimpleNamespace

from orange_core.literature.language import (
    primary_retrieval_language,
    retrieval_languages,
    source_search_languages,
)
from orange_core.literature.queries import build_queries, contains_cjk

EN = SimpleNamespace(agent_language="en", ui_locale="en")
ZH = SimpleNamespace(agent_language="zh-CN", ui_locale="zh-CN")
ZH_UI_ONLY = SimpleNamespace(agent_language="en", ui_locale="zh-CN")
# a future Chinese source (a CNKI-like connector) alongside an international one
WITH_CNKI = {"openalex": ("en",), "cnki": ("zh-CN",)}


def test_default_sources_are_searched_in_english() -> None:
    assert retrieval_languages(EN, ["openalex", "crossref", "arxiv", "dblp"]) == ("en",)
    assert retrieval_languages(ZH, ["openalex", "crossref", "arxiv", "dblp"]) == ("en",)
    assert primary_retrieval_language(ZH, ["openalex"]) == "en"


def test_a_chinese_source_adds_zh_only_for_a_chinese_workspace() -> None:
    assert retrieval_languages(ZH, ["openalex", "cnki"], source_languages=WITH_CNKI) == ("en", "zh-CN")
    assert retrieval_languages(ZH_UI_ONLY, ["openalex", "cnki"], source_languages=WITH_CNKI) == ("en", "zh-CN")
    assert retrieval_languages(EN, ["openalex", "cnki"], source_languages=WITH_CNKI) == ("en",)


def test_only_a_chinese_source() -> None:
    assert retrieval_languages(ZH, ["cnki"], source_languages=WITH_CNKI) == ("zh-CN",)
    assert primary_retrieval_language(ZH, ["cnki"], source_languages=WITH_CNKI) == "zh-CN"
    # an English workspace with only a Chinese source still searches that source in its language
    assert retrieval_languages(EN, ["cnki"], source_languages=WITH_CNKI) == ("zh-CN",)


def test_no_source_defaults_to_english() -> None:
    assert retrieval_languages(ZH, []) == ("en",)
    assert source_search_languages("openalex") == ("en",)
    assert source_search_languages("unknown-source") == ("en",)


def test_build_queries_drops_cjk_terms_for_english() -> None:
    card = {
        "title": "基于 Transformer 的检索增强生成",
        "problem": "多跳问答中的检索质量问题",
        "method": "用 contrastive learning 微调 dense encoder",
        "claimed_delta": "提升 exact match",
    }
    queries = build_queries(**card, language="en").queries
    assert queries
    assert not any(contains_cjk(q) for q in queries)
    # the English technical terms inside the Chinese text are kept
    joined = " ".join(queries)
    assert "transformer" in joined
    assert "contrastive" in joined and "learning" in joined


def test_build_queries_keeps_every_term_without_a_language() -> None:
    card = {"title": "基于 Transformer 的检索增强生成", "method": "用 contrastive learning 微调"}
    queries = build_queries(**card).queries
    assert any(contains_cjk(q) for q in queries)  # today's behaviour: CJK terms are sent


def test_build_queries_drops_cjk_explicit_keywords() -> None:
    queries = build_queries(keywords=["检索增强", "retrieval augmentation"], language="en").queries
    assert queries
    assert not any(contains_cjk(q) for q in queries)
    assert any("retrieval" in q for q in queries)


def test_build_queries_falls_back_when_nothing_is_left() -> None:
    # an all-Chinese card: no English term survives, so all terms are used (never search with nothing)
    card = {"title": "检索增强生成", "problem": "多跳问答", "method": "对比学习微调"}
    queries = build_queries(**card, language="en").queries
    assert queries
    assert any(contains_cjk(q) for q in queries)


def test_contains_cjk() -> None:
    assert contains_cjk("检索增强")
    assert contains_cjk("Transformer 检索")
    assert not contains_cjk("retrieval augmented generation")
    assert not contains_cjk("rank=8")
