"""Gold-set files: they load, have the sizes of the brief, and follow the provenance rules."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from orange_core.literature import title_similarity
from orange_evals.datasets import (
    CHECKLIST_ITEMS,
    SET_NAMES,
    DatasetError,
    load_dataset,
    load_set,
)


@pytest.mark.parametrize("name", SET_NAMES)
def test_every_v0_set_loads(name: str) -> None:
    from orange_evals.datasets import dataset_path

    if name == "venue-tier" and not dataset_path(name).is_file():
        pytest.skip("venue-tier gold set not built yet (evals/build_venue_tier.py needs OpenReview/dblp)")
    ds = load_set(name)
    assert ds.header.set == name and ds.header.version == "v0"
    assert ds.header.license and ds.header.sources


def test_citation_fake_composition() -> None:
    ds = load_set("citation-fake")
    real = [i for i in ds if i.label == "real"]
    fake = [i for i in ds if i.label == "fake"]
    assert len(real) >= 20 and len(fake) >= 20
    assert all(i.checked for i in ds)
    # every real reference states how it is given; several title-only ones exercise the title lookup
    assert {i.kind for i in real} >= {"doi", "arxiv", "title_only"}
    assert sum(i.kind == "title_only" for i in real) >= 5
    # both fields are covered
    assert {i.field for i in real} == {"cs_ai", "comp_sci_eng"}
    assert {i.field for i in fake} == {"cs_ai", "comp_sci_eng"}


def test_novelty_prior_composition_and_no_title_copy() -> None:
    ds = load_set("novelty-prior")
    assert len(ds) == 10
    assert sum(i.field == "cs_ai" for i in ds) == 5
    assert sum(i.field == "comp_sci_eng" for i in ds) == 5
    for it in ds:
        assert it.source_year >= 2024, it.id  # recent (the strict window: test below)
        assert title_similarity(it.idea.title, it.source_title) < 0.6, it.id
        core = it.source_title.split(":")[0].strip().lower()
        for text in (it.idea.title, it.idea.problem, it.idea.hypothesis, it.idea.method):
            assert it.source_title.lower() not in text.lower(), it.id
            if len(core.split()) >= 2 or len(core) > 6:
                assert core not in text.lower(), (it.id, core)


def _first_public_month(item: object) -> tuple[int, int]:
    """Month of the first public version: the arXiv id's YYMM, else January of ``source_year``."""
    months = [
        (2000 + int(m.group(1)), int(m.group(2)))
        for key in item.source_ids  # type: ignore[attr-defined]
        if (m := re.match(r"^arxiv:(\d{2})(\d{2})\.\d{4,5}$", key))
    ]
    return min(months) if months else (item.source_year, 1)  # type: ignore[attr-defined]


def test_novelty_prior_is_from_the_last_two_years() -> None:
    """M0 P0-1: "近两年真实论文". v0 preferred well-indexed papers and discloses that seven of its ten
    sources first appeared earlier; every later version must keep the window."""
    ds = load_set("novelty-prior")
    start = ds.header.created - timedelta(days=730)
    older = sorted(it.id for it in ds if _first_public_month(it) < (start.year, start.month))
    if ds.header.version == "v0":
        assert older == ["np-01", "np-02", "np-06", "np-07", "np-08", "np-09", "np-10"]
        assert any("近两年" in note and "seven of the ten" in note for note in ds.header.notes)
    else:
        assert older == [], f"sources older than two years at creation: {older}"


#: Named systems / models of the v0 sources: an idea card must describe the contribution, not name it.
_V0_SYSTEM_NAMES = {
    "np-01": ["DIFF Transformer", "Differential Transformer"],
    "np-02": ["VAR"],
    "np-03": ["DyT", "Dynamic Tanh"],
    "np-04": ["s1", "Qwen", "Wait", "s1K"],
    "np-05": ["LLaDA"],
    "np-06": ["NeuralGCM"],
    "np-07": ["GenCast"],
    "np-08": ["Transolver"],
    "np-09": ["Poseidon", "scOT"],
    "np-10": ["MACE", "MPtrj", "MACE-MP-0"],
}


def test_novelty_prior_cards_do_not_name_the_system() -> None:
    for it in load_set("novelty-prior"):
        text = " ".join((it.idea.title, it.idea.problem, it.idea.hypothesis, it.idea.method))
        for name in _V0_SYSTEM_NAMES.get(it.id, []):
            assert not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text), (it.id, name)
    np07 = next(it for it in load_set("novelty-prior") if it.id == "np-07")
    assert "(" not in np07.source_title  # the registry title, nothing appended


def test_novelty_fresh_is_within_six_months() -> None:
    ds = load_set("novelty-fresh")
    assert len(ds) == 5
    created = ds.header.created
    for it in ds:
        assert created - timedelta(days=183) <= it.published <= created, it.id
        assert title_similarity(it.idea.title, it.source_title) < 0.6, it.id


def test_ask_or_not_composition() -> None:
    ds = load_set("ask-or-not")
    under = [i for i in ds if i.label == "under_specified"]
    well = [i for i in ds if i.label == "well_specified"]
    assert len(under) == 20 and len(well) == 20
    for group in (under, well):
        assert {i.lang for i in group} == {"en", "zh-CN"}
    assert all(set(i.missing) <= set(CHECKLIST_ITEMS) for i in ds)
    # both regimes of plan §5.5: detailed (1-2 missing) and coarse (>= 3 missing)
    assert any(1 <= len(i.missing) <= 2 for i in under) and any(len(i.missing) >= 3 for i in under)


def test_score_stability_composition() -> None:
    ds = load_set("score-stability")
    assert len(ds) == 5
    for it in ds:
        assert len(it.paraphrases) == 3
        titles = [p.title for p in it.paraphrases]
        assert len(set(titles)) == 3  # really different wordings
        # the content is the same: identical dataset lists
        assert len({tuple(p.datasets) for p in it.paraphrases}) == 1, it.id


def test_no_abstracts_in_gold_sets() -> None:
    from orange_evals.datasets import dataset_path

    for name in SET_NAMES:
        if not dataset_path(name).is_file():
            continue  # venue-tier is not built yet (its synthetic fixture is checked below)
        if name in {"cite-support", "review-rule"}:
            # These sets carry only constructed synthetic abstracts, never copied from real papers.
            ds = load_set(name)
            assert all(it.constructed is True for it in ds)
            continue
        for line in load_set(name).path.read_text(encoding="utf-8").splitlines():
            assert '"abstract"' not in line
    fixture = Path(__file__).parent / "fixtures" / "venue-tier" / "venue-tier.v0.jsonl"
    for line in fixture.read_text(encoding="utf-8").splitlines():
        assert '"abstract"' not in line


def test_cite_support_composition_and_validation(tmp_path: Path) -> None:
    ds = load_set("cite-support")
    assert len(ds) >= 20
    assert all(it.constructed is True for it in ds)
    assert {it.label for it in ds} == {
        "supported",
        "partly_supported",
        "contradicted",
        "not_found",
        "cannot_check",
    }
    assert {it.lang for it in ds} == {"en", "zh-CN"}
    assert any(it.fulltext is not None for it in ds)
    assert any(it.abstract is not None and it.fulltext is None for it in ds)
    # Cross-language items (English sentence with Chinese text or vice versa) and prompt injection
    def has_cjk(s: str) -> bool:
        return any("\u4e00" <= ch <= "\u9fff" for ch in s)

    assert any(
        has_cjk(it.sentence) != has_cjk(it.fulltext or it.abstract or "")
        for it in ds
        if it.fulltext or it.abstract
    )
    assert any("</passages>" in (it.fulltext or "") for it in ds)
    assert "constructed" in ds.header.description.lower()
    assert "real papers" in ds.header.description.lower()

    # Validator: constructed must be True; cannot_check iff both texts are missing
    hdr = {
        "record": "header",
        "set": "cite-support",
        "version": "v0",
        "created": "2026-12-29",
        "sources": ["constructed"],
        "license": "CC0-1.0",
    }
    bad_constructed = {
        "record": "item",
        "id": "cs-bad-1",
        "lang": "en",
        "label": "cannot_check",
        "sentence": "A sentence [@a].",
        "context": "",
        "fulltext": None,
        "abstract": None,
        "constructed": False,
    }
    with pytest.raises(DatasetError):
        load_dataset(_write(tmp_path, [hdr, bad_constructed]))
    bad_cc_with_text = {**bad_constructed, "constructed": True, "abstract": "Some text."}
    with pytest.raises(DatasetError, match="cannot_check"):
        load_dataset(_write(tmp_path, [hdr, bad_cc_with_text]))
    bad_supported_no_text = {**bad_constructed, "constructed": True, "label": "supported"}
    with pytest.raises(DatasetError, match="cannot_check"):
        load_dataset(_write(tmp_path, [hdr, bad_supported_no_text]))


def test_review_rule_composition_and_validation(tmp_path: Path) -> None:
    ds = load_set("review-rule")
    assert len(ds) == 12
    assert sum(item.lang == "en" for item in ds) == 6
    assert sum(item.lang == "zh-CN" for item in ds) == 6
    for group in ("fixable_only", "counterexample", "already_done", "cannot_tell", "doubt_only"):
        assert {item.lang for item in ds if item.group == group} == {"en", "zh-CN"}
    assert ds.header.license == "CC0-1.0"
    assert "constructed" in ds.header.description and "real papers" in ds.header.description
    raw = ds.path.read_text(encoding="utf-8")
    assert '"doi:' not in raw and '"arxiv:' not in raw
    for item in ds:
        assert item.constructed is True
        assert 1 <= len(item.works) <= 2
        assert {reviewer.family for reviewer in item.scripted.reviewers} == {"gpt", "claude"}
        assert (item.expected == "failed") == (item.expected_kind is not None)
        for work in item.works:
            assert work.key.startswith(f"dblp:eval/{item.id}")
            prefix = "Constructed source: " if item.lang == "en" else "虚构来源："
            assert work.title.startswith(prefix)

    item = next(item for item in ds if item.id == "rr-fix-en-1")
    valid = item.model_dump(mode="json")
    header = ds.header.model_dump(mode="json")
    for patch in (
        {"expected": "failed"},
        {"expected_kind": "premise_contradicted"},
        {"group": "counterexample"},
        {"constructed": False},
    ):
        bad = {**valid, **patch}
        with pytest.raises(DatasetError):
            load_dataset(_write(tmp_path, [header, bad]))
    bad_answer = json.loads(json.dumps(valid))
    bad_answer["scripted"]["reviewers"][0]["answer"]["argument"] = "x"
    with pytest.raises(DatasetError):
        load_dataset(_write(tmp_path, [header, bad_answer]))


# --- loader errors ------------------------------------------------------------------------

HEADER = {
    "record": "header",
    "set": "ask-or-not",
    "version": "v0",
    "created": "2026-11-27",
    "sources": ["x"],
    "license": "CC0-1.0",
}


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    p = tmp_path / "set.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return p


def test_loader_rejects_missing_header(tmp_path: Path) -> None:
    p = _write(
        tmp_path, [{"record": "item", "id": "a", "lang": "en", "text": "xx", "label": "well_specified"}]
    )
    with pytest.raises(DatasetError, match="missing header"):
        load_dataset(p)


def test_loader_rejects_duplicate_ids_and_bad_labels(tmp_path: Path) -> None:
    item = {"record": "item", "id": "a", "lang": "en", "text": "xx", "label": "well_specified"}
    with pytest.raises(DatasetError, match="duplicate id"):
        load_dataset(_write(tmp_path, [HEADER, item, item]))
    bad = {**item, "missing": ["data"]}  # says well-specified but lists a missing item
    with pytest.raises(DatasetError, match="contradicts"):
        load_dataset(_write(tmp_path, [HEADER, bad]))


def test_loader_rejects_header_after_items_and_wrong_set(tmp_path: Path) -> None:
    item = {"record": "item", "id": "a", "lang": "en", "text": "xx", "label": "well_specified"}
    with pytest.raises(DatasetError, match="first record"):
        load_dataset(_write(tmp_path, [item, HEADER]))
    with pytest.raises(DatasetError, match="expected 'citation-fake'"):
        load_dataset(_write(tmp_path, [HEADER, item]), "citation-fake")


def test_limit_is_stratified() -> None:
    ds = load_set("citation-fake").limit(6)
    assert len(ds) == 6
    assert sum(i.label == "real" for i in ds) == 3 and sum(i.label == "fake" for i in ds) == 3


def test_checklist_items_match_orange_core() -> None:
    from orange_core.explore.direction import CHECKLIST_ITEMS as CORE_ITEMS

    assert tuple(CORE_ITEMS) == CHECKLIST_ITEMS
