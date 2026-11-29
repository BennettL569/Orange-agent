"""Local re-ranking of retrieved works against the idea card (``orange_core.literature.rerank``).

The cards and works here are invented for the tests (not gold-set items)."""

from __future__ import annotations

from orange_core.literature.model import Work, WorkIds
from orange_core.literature.rerank import (
    MIN_ABSTRACT_WORDS,
    has_abstract,
    idea_terms,
    permute_by_text,
    rerank,
    score_works,
    title_covers,
)

CARD = {
    "title": "Kelp canopy mapping from synthetic aperture radar backscatter",
    "problem": "Optical satellites miss kelp canopies under cloud cover, so coastal managers lack monthly maps.",
    "hypothesis": "Radar backscatter separates floating kelp canopies from open water at 10 m resolution.",
    "method": "Train a segmentation network on Sentinel-1 backscatter with labels from cloud-free Landsat scenes.",
    "claimed_delta": "Cloud-independent kelp canopy maps.",
}


def _work(n: int, title: str, abstract: str = "") -> Work:
    return Work(ids=WorkIds(doi=f"10.1000/w{n}"), title=title, abstract=abstract or None, year=2020)


FILLER = " ".join(["The study reports measurements across several regions and seasons."] * 3)
ON_TOPIC = _work(
    1,
    "Mapping floating kelp with Sentinel-1",
    "We map kelp canopy extent from synthetic aperture radar backscatter of Sentinel-1 and train a "
    "segmentation network with Landsat labels; the radar maps are independent of cloud cover. " + FILLER,
)
SAME_WORDS_OTHER_TOPIC = _work(
    2,
    "Radar networks for weather",
    "A network of weather radar stations measures precipitation; we train a model on radar data. " + FILLER,
)
OFF_TOPIC = _work(3, "Protein folding at scale", "We predict protein structures with deep networks. " + FILLER)
TITLE_ONLY = _work(4, "Kelp canopy radar backscatter Sentinel-1 segmentation")


def test_the_closest_work_by_the_whole_card_comes_first() -> None:
    works = [OFF_TOPIC, SAME_WORDS_OTHER_TOPIC, ON_TOPIC]
    order = rerank(works, CARD)
    assert works[order[0]] is ON_TOPIC
    scores = score_works(works, CARD)
    assert scores[2] > scores[1] > scores[0] >= 0.0


def test_card_terms_weigh_by_field_and_generic_words_count_less() -> None:
    weights = idea_terms(CARD)
    # "kelp" is in title, problem, hypothesis and claimed delta; "train" (generic) only in the method
    assert weights["kelp"] > weights["backscatter"] > 0
    assert weights["kelp canopy"] > 0  # adjacent words form a phrase term
    assert weights["train"] < weights["segmentation"]


def test_british_spelling_and_hyphenated_compounds_meet_their_variants() -> None:
    card = {"title": "Long-context modelling of behaviour"}
    work = _work(9, "Long context modeling of behavior", "x " * MIN_ABSTRACT_WORDS)
    assert score_works([work], card)[0] > 0
    assert {"long", "context", "modeling", "behavior"} <= set(idea_terms(card))


def test_works_without_an_abstract_keep_the_retrieval_order_and_go_after_readable_ones() -> None:
    assert not has_abstract(TITLE_ONLY) and has_abstract(ON_TOPIC)
    # only title-only records (an offline replay: abstracts are stripped): the order does not change
    stripped = [w.model_copy(update={"abstract": None}) for w in (OFF_TOPIC, ON_TOPIC, TITLE_ONLY)]
    assert permute_by_text(stripped, CARD) == [0, 1, 2]
    # readable records first, by their match; a title-only record after them, in retrieval order
    positions = permute_by_text([TITLE_ONLY, OFF_TOPIC, ON_TOPIC], CARD)
    assert positions == [2, 1, 0]


def test_title_covers_needs_every_key_term_of_a_query() -> None:
    assert title_covers("Kelp Canopies from Synthetic-Aperture Radar: a survey", "kelp canopy radar")
    assert title_covers("Mapping kelp canopy with SAR backscatter.", "kelp canopy backscatter")
    assert title_covers("Fine tuning of kelp canopy maps", "kelp canopy fine-tuning")  # hyphen parts
    assert not title_covers("Kelp canopy mapping", "kelp canopy radar")
    assert not title_covers("Kelp canopy radar", "kelp radar")  # two key terms say too little
    assert not title_covers("The radar of the kelp", "the kelp of radar")  # stop words do not count


def test_a_precise_title_match_without_abstract_keeps_its_retrieval_place() -> None:
    readable = [_work(i, f"Coastal study {i}", "kelp canopy radar backscatter " + FILLER) for i in range(1, 6)]
    bare = _work(9, "Kelp canopy mapping from synthetic aperture radar backscatter")
    works = [bare, *readable]  # retrieval order: the bare exact-title match first
    positions = permute_by_text(works, CARD, keep_place=[0])
    assert positions[0] == 0
    # not kept: after every readable work, as before
    assert permute_by_text(works, CARD)[0] == len(readable)
    # a kept index of a readable work changes nothing (it is ordered by its text)
    assert permute_by_text(works, CARD, keep_place=[1]) == permute_by_text(works, CARD)


def test_empty_inputs() -> None:
    assert rerank([], CARD) == []
    assert score_works([ON_TOPIC], {}) == [0.0]
    assert permute_by_text([ON_TOPIC, OFF_TOPIC], {}) == [0, 1]


def test_cjk_text_is_compared_by_character_bigrams() -> None:
    card = {"title": "基于雷达后向散射的海带冠层制图"}
    near = _work(5, "雷达后向散射海带冠层", "雷达 " * MIN_ABSTRACT_WORDS + "海带冠层制图")
    far = _work(6, "蛋白质结构预测", "蛋白质 " * MIN_ABSTRACT_WORDS)
    assert rerank([far, near], card)[0] == 1
