from __future__ import annotations

import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.literature.keywords import (
    ACADEMIC_FILLER,
    ENGLISH_STOP_WORDS,
    _cjk_terms,
    extract_keywords,
    keywords_only,
    normalize_query,
)


def test_english_stop_words_and_filler_removed() -> None:
    text = "We propose a novel retrieval-augmented generation method to reduce citation hallucination in LLMs, e.g. GPT-4."
    assert keywords_only(text) == "retrieval-augmented generation method reduce citation hallucination llms gpt-4"


def test_order_dedupe_and_max_terms() -> None:
    text = "graph graph neural networks for graph classification of molecules and proteins with attention"
    assert extract_keywords(text) == ["graph", "neural", "networks", "classification", "molecules", "proteins", "attention"]
    assert extract_keywords(text, max_terms=3) == ["graph", "neural", "networks"]
    assert extract_keywords(text, max_terms=0) == []


def test_short_tokens_and_small_numbers_dropped() -> None:
    assert extract_keywords("a b 3 42 2017 x86 BERT's") == ["2017", "x86", "bert"]


def test_cjk_runs_become_short_terms() -> None:
    assert keywords_only("我们提出一种用于图神经网络的对比学习框架") == "图神经网络 对比学习"
    assert keywords_only("基于检索增强生成的引用幻觉检测") == "检索增强生成 引用幻觉检测"


def test_long_cjk_runs_are_chunked() -> None:
    terms = extract_keywords("大语言模型引用幻觉检测与修复")
    assert all(2 <= len(t) <= 6 for t in terms)
    assert "".join(terms) in "大语言模型引用幻觉检测与修复".replace("与", "")
    # a lone trailing character joins the previous chunk (9 characters -> 4 + 5)
    assert extract_keywords("并结合检索增强生成技术") == ["并结合检", "索增强生成"]


@given(st.text(alphabet="图神经网络检索增强生成模型预测交通流量", min_size=2, max_size=40))
def test_cjk_chunks_cover_the_run(run: str) -> None:
    """A run without function words is split into 2..8-character terms that rebuild it in order."""
    chunks = _cjk_terms(run)  # before de-duplication
    assert all(2 <= len(chunk) <= 8 for chunk in chunks)
    assert "".join(chunks) == run
    assert extract_keywords(run, max_terms=100) == list(dict.fromkeys(chunks))


def test_mixed_language() -> None:
    assert keywords_only("用 Transformer 做时间序列预测 for energy forecasting") == "transformer 做时间序列预测 energy forecasting"


def test_empty_and_only_stopwords() -> None:
    assert keywords_only("") == ""
    assert keywords_only("the of and we propose a novel approach") == ""
    assert keywords_only("的 了 和") == ""


def test_normalize_query() -> None:
    assert normalize_query('  "Attention\tis all\nyou need."  ') == "Attention is all you need"
    assert normalize_query("ｆｕｌｌ-width") == "full-width"
    long = "word " * 200
    out = normalize_query(long, max_chars=50)
    assert len(out) <= 50 and not out.endswith(" ")
    assert normalize_query("") == ""


@pytest.mark.parametrize("word", sorted(ENGLISH_STOP_WORDS | ACADEMIC_FILLER)[:60])
def test_stop_words_never_leave(word: str) -> None:
    assert word not in extract_keywords(f"{word} transformer {word}")


@given(st.text(max_size=300))
def test_keywords_are_substrings_of_the_input(text: str) -> None:
    """Privacy property: nothing that was not in the input is ever sent."""
    source = unicodedata.normalize("NFKC", text).lower()
    terms = extract_keywords(text)
    assert len(terms) <= 12
    assert len(set(terms)) == len(terms)
    for term in terms:
        assert term in source
        assert term not in ENGLISH_STOP_WORDS
        assert " " not in term


@given(st.lists(st.sampled_from(["model", "graph", "learning", "the", "of", "检索", "生成", "的", "GPT-4"]), max_size=40))
def test_keywords_only_is_idempotent(words: list[str]) -> None:
    once = keywords_only(" ".join(words))
    assert keywords_only(once) == once
