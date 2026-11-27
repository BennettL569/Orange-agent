from __future__ import annotations

from orange_core.kb.bm25 import BM25Index, tokenize


def test_tokenize_cjk_bigrams_and_words() -> None:
    assert tokenize("神经网络") == ["神", "经", "网", "络", "神经", "经网", "网络"]
    assert tokenize("图") == ["图"]
    assert tokenize("GNN模型") == ["gnn", "模", "型", "模型"]
    assert tokenize("The networks are running") == ["network", "runn"]
    assert tokenize("Ｆｕｌｌ－ｗｉｄｔｈ") == ["full", "width"]  # NFKC
    assert tokenize("class classes") == ["class", "class"]
    assert tokenize("studies") == ["study"]
    assert tokenize("") == []
    assert tokenize("。，！") == []


def test_bm25_ranking_and_filters() -> None:
    docs = [
        ("a", "Graph neural networks predict molecular properties"),
        ("b", "基于图神经网络的分子性质预测"),
        ("c", "有限元方法与网格自适应"),
        ("d", "Transformers with flash attention"),
    ]
    index = BM25Index(docs)
    assert len(index) == 4
    assert index.search("神经网络", 3)[0][0] == "b"
    assert index.search("network", 3)[0][0] == "a"
    assert index.search("网格", 3)[0][0] == "c"
    assert index.search("network", 3, allowed={"b", "c"}) == []
    assert index.search("unknownterm", 3) == []
    assert index.search("", 3) == []
    assert BM25Index([]).search("x", 3) == []
    scores = index.search("flash attention transformers", 4)
    assert scores[0][0] == "d" and all(s > 0 for _, s in scores)


def test_bm25_prefers_higher_term_frequency_and_is_deterministic() -> None:
    docs = [("x", "mesh"), ("y", "mesh mesh mesh refinement"), ("z", "other words entirely")]
    index = BM25Index(docs)
    ranked = index.search("mesh", 3)
    assert [k for k, _ in ranked] == ["y", "x"]
    tie = BM25Index([("b", "same text"), ("a", "same text")]).search("same", 2)
    assert [k for k, _ in tie] == ["a", "b"]


def test_single_cjk_character_query_matches_inside_longer_runs() -> None:
    """Regression: a one-character query (图, 熵, 树…) never matched a longer CJK run."""
    index = BM25Index(
        [("a", "图神经网络用于分子性质预测。"), ("b", "有限元方法求解偏微分方程。"), ("c", "信息熵")]
    )
    assert [k for k, _ in index.search("网", 5)] == ["a"]
    assert [k for k, _ in index.search("图", 5)] == ["a"]
    assert [k for k, _ in index.search("熵", 5)] == ["c"]
    # a two-character word still ranks the document containing it first
    index2 = BM25Index([("x", "网络结构"), ("y", "网上的络子")])
    assert index2.search("网络", 2)[0][0] == "x"
