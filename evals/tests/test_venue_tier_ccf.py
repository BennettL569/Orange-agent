"""venue-tier CCF half (offline): CCF-only set loading, the fixed OpenAlex source map, and the
builder's pure helpers / fallback wiring. No network — the builder's transport is monkeypatched with
small fixtures, and the committed cache is never read (it is gitignored)."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import build_venue_tier as bvt
import pytest
from orange_evals.datasets import (
    VenueTierSource,
    dataset_path,
    load_dataset,
)
from orange_evals.runners import venue_tier

FIXTURE = Path(__file__).parent / "fixtures" / "venue-tier" / "venue-tier.v0.jsonl"
A, B, C = "ccf-a-ai-ml-conf", "ccf-b-ai-ml-conf", "ccf-c-ai-ml-conf"


def _ccf_only_file(tmp_path: Path) -> Path:
    """A small CCF-only gold set built from the synthetic fixture's CCF items (no OpenReview)."""
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    ccf = [json.loads(ln) for ln in lines[1:] if json.loads(ln).get("kind") == "ccf"]
    assert ccf and all(it["kind"] == "ccf" for it in ccf)
    p = tmp_path / "ccf-only.v0.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [header, *ccf]) + "\n", encoding="utf-8")
    return p


def test_ccf_only_set_loads_and_openreview_metrics_are_null(tmp_path: Path) -> None:
    ds = load_dataset(_ccf_only_file(tmp_path), "venue-tier")
    assert {it.kind for it in ds} == {"ccf"}
    # scripted judge rows: A meets on the A profile, B meets on B, C meets on C
    rows = []
    for it in ds:
        gold = it.ccf_tier
        for tier, target in (("A", A), ("B", B), ("C", C)):
            rows.append(
                {"id": it.id, "kind": "ccf", "target": target, "failed": False,
                 "uncapped": "meets" if tier == gold else "below",
                 "mean_level": venue_tier._ordinal("meets" if tier == gold else "below")}
            )
    m = venue_tier._metrics(rows, list(ds))
    assert m["n_openreview"] == 0 and m["n_ccf"] == len(ds)
    assert m["decision_accuracy"] is None
    assert m["decision_balanced_accuracy"] is None
    assert m["spearman_human"] is None
    assert m["tier_accuracy"] == pytest.approx(1.0)
    assert m["tier_within_one"] == pytest.approx(1.0)


def test_committed_v0_is_ccf_only_and_well_formed() -> None:
    path = dataset_path("venue-tier")
    if not path.is_file():
        pytest.skip("venue-tier gold set not built yet")
    ds = load_dataset(path, "venue-tier")
    assert len(ds) == 18
    assert {it.kind for it in ds} == {"ccf"}
    for tier in ("A", "B", "C"):
        assert sum(it.ccf_tier == tier for it in ds) == 6, tier
    # at most two items per venue
    per_venue: dict[str, int] = {}
    for it in ds:
        per_venue[it.dblp_venue] = per_venue.get(it.dblp_venue, 0) + 1
    assert max(per_venue.values()) <= 2
    name_by_dblp = {key: name for venues in bvt.CCF_VENUES.values() for name, key in venues}
    for it in ds:
        assert re.fullmatch(r"openalex:W\d+", it.source.key), it.id
        assert it.ccf_edition == "7th-2026"
        assert it.targets == [A, B, C]
        assert it.dblp_venue in name_by_dblp, it.id
        assert it.source.venue == f"{name_by_dblp[it.dblp_venue]} {it.source.year}", it.id
        # the point is a paraphrase: no point field contains the source title
        title = it.source.title.casefold()
        for text in (it.point.title, it.point.problem, it.point.hypothesis, it.point.method, it.point.claimed_increment):
            assert title not in text.casefold(), it.id


def test_source_key_accepts_openalex_and_rejects_bad() -> None:
    base = {"title": "T", "year": 2025, "venue": "V", "url": "https://example.org"}
    for key in ("openalex:W4414835343", "doi:10.1609/aaai.v40i36.40339", "openreview:ABC123"):
        assert VenueTierSource.model_validate({**base, "key": key}).key == key
    for key in ("openalex:123", "openalex:W", "arxiv:2401.00001", "W4414835343", "doi:11.1/x"):
        with pytest.raises(ValueError):
            VenueTierSource.model_validate({**base, "key": key})


def test_openalex_source_map_covers_every_candidate() -> None:
    candidates = {name for venues in bvt.CCF_VENUES.values() for name, _ in venues}
    assert set(bvt.OPENALEX_SOURCES) == candidates
    assert len(bvt.OPENALEX_SOURCES) == len(candidates)  # no duplicate venue
    ids = list(bvt.OPENALEX_SOURCES.values())
    assert len(set(ids)) == len(ids)  # no source id reused across venues
    for name, sid in bvt.OPENALEX_SOURCES.items():
        assert re.fullmatch(r"S\d+", sid), (name, sid)
    for tier in ("A", "B", "C"):
        assert len(bvt.CCF_VENUES[tier]) == 6


def test_rebuild_abstract() -> None:
    assert bvt.rebuild_abstract({"hello": [0, 2], "world": [1]}) == "hello world hello"
    assert bvt.rebuild_abstract({"a": [0]}) == "a"
    assert bvt.rebuild_abstract(None) == ""
    assert bvt.rebuild_abstract({}) == ""


def test_long_overlap() -> None:
    abstract = "one two three four five six seven eight nine ten"
    assert bvt.long_overlap("zero one two three four five six seven eight", abstract)  # 8-word run
    assert not bvt.long_overlap("zero one two three four five six seven", abstract)  # only 7
    assert not bvt.long_overlap("a completely different sentence here", abstract)
    assert not bvt.long_overlap("short", abstract)


def test_fetch_openalex_uses_the_fixed_map_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []

    def fake_get_json(url: str) -> Any:
        urls.append(url)
        if "/sources/" in url:
            return {"display_name": "Proceedings of AAAI", "type": "conference", "issn_l": "2159-5399",
                    "works_count": 25108, "last_publication_year": 2026, "works_api_url": "https://api.openalex.org/works?filter=..."}
        return {"meta": {"count": 1}, "results": [{
            "id": "https://openalex.org/W1", "title": "A paper", "publication_year": 2026,
            "publication_date": "2026-03-14", "doi": None, "type": "conference-paper", "biblio": {},
            "primary_location": {"source": {"id": "https://openalex.org/S4210191458", "display_name": "AAAI"}},
            "abstract_inverted_index": {"hello": [0], "world": [1]},
        }]}

    monkeypatch.setattr(bvt, "_get_json", fake_get_json)
    bvt.fetch_openalex(tmp_path, only=["AAAI"])
    out = json.loads((tmp_path / "openalex-works-aaai.json").read_text(encoding="utf-8"))
    assert out["source_id"] == bvt.OPENALEX_SOURCES["AAAI"]
    assert out["works"][0]["abstract"] == "hello world"
    # the works query is built from the fixed map id, never a fuzzy name search
    works_url = next(u for u in urls if u.startswith(bvt.OPENALEX))
    assert f"primary_location.source.id:{bvt.OPENALEX_SOURCES['AAAI']}" in works_url
    assert "search=" not in " ".join(urls)


def test_fetch_dblp_non_json_returns_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def html_answer(url: str) -> Any:
        raise ValueError("Expecting value: line 1 column 1 (char 0)")  # dblp answered HTML, not JSON

    monkeypatch.setattr(bvt, "_get_json", html_answer)
    assert bvt.fetch_dblp(tmp_path) == []


def test_auto_falls_back_to_openalex_when_dblp_gives_no_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, Any] = {}
    monkeypatch.setattr(bvt, "fetch_openreview", lambda cache, year: None)
    monkeypatch.setattr(bvt, "fetch_ccf_list", lambda cache: None)
    monkeypatch.setattr(bvt, "fetch_ccf_official", lambda cache: {})
    monkeypatch.setattr(bvt, "fetch_dblp", lambda cache: [])  # every dblp answer was non-JSON
    monkeypatch.setattr(bvt, "fetch_openalex", lambda cache, only=None: calls.setdefault("only", only))
    ns = argparse.Namespace(cache=str(tmp_path), year=2026, ccf_source="auto")
    assert bvt.cmd_fetch(ns) == 0
    expected = [name for venues in bvt.CCF_VENUES.values() for name, _ in venues]
    assert calls["only"] == expected


def test_verify_ccf_item_against_a_small_cache(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    work = {"id": "https://openalex.org/W1", "title": "A real source title", "publication_year": 2026,
            "publication_date": "2026-03-14", "doi": None, "type": "conference-paper", "biblio": {},
            "source_id": "https://openalex.org/S4210191458", "source_display_name": "AAAI",
            "raw_source_name": None, "abstract": "tiny abstract"}
    (cache / "openalex-works-aaai.json").write_text(json.dumps(
        {"venue": "AAAI", "dblp": "conf/aaai", "tier_candidate": "A", "source_id": "S4210191458",
         "works": [work]}), encoding="utf-8")
    (cache / "ccf-tier-confirmation.json").write_text(json.dumps(
        {"edition": "7th-2026", "venues": {"AAAI": {"dblp": "conf/aaai", "confirmed_tier": "A"}}}), encoding="utf-8")
    item = {
        "record": "item", "id": "vt-ccf-a-aaai", "kind": "ccf", "lang": "en",
        "point": {"title": "A paraphrased idea", "problem": "a problem", "hypothesis": "a hypothesis",
                  "method": "a method", "claimed_increment": "a delta"},
        "source": {"key": "openalex:W1", "title": "A real source title", "year": 2026,
                   "venue": "AAAI 2026", "url": "https://openalex.org/W1"},
        "license": "test", "targets": [A, B, C], "ccf_tier": "A", "ccf_edition": "7th-2026",
        "dblp_venue": "conf/aaai",
    }
    header = {"record": "header", "set": "venue-tier", "version": "v0", "created": "2026-12-11",
              "sources": ["test"], "license": "CC0-1.0"}
    set_path = tmp_path / "set.jsonl"
    set_path.write_text("\n".join(json.dumps(r) for r in [header, item]) + "\n", encoding="utf-8")
    ns = argparse.Namespace(cache=str(cache), set=str(set_path))
    assert bvt.cmd_verify(ns) == 0
    # a wrong title fails verify
    bad = {**item, "source": {**item["source"], "title": "Wrong title"}}
    set_path.write_text("\n".join(json.dumps(r) for r in [header, bad]) + "\n", encoding="utf-8")
    assert bvt.cmd_verify(ns) == 1
    # a copied abstract sentence (8+ words) fails verify
    long_abs = "one two three four five six seven eight nine ten"
    work2 = {**work, "abstract": long_abs}
    (cache / "openalex-works-aaai.json").write_text(json.dumps(
        {"venue": "AAAI", "dblp": "conf/aaai", "tier_candidate": "A", "source_id": "S4210191458",
         "works": [work2]}), encoding="utf-8")
    copied = {**item, "point": {**item["point"], "method": "zero one two three four five six seven eight"}}
    set_path.write_text("\n".join(json.dumps(r) for r in [header, copied]) + "\n", encoding="utf-8")
    assert bvt.cmd_verify(ns) == 1
