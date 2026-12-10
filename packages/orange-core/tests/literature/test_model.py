from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from orange_core.clock import frozen_clock
from orange_core.literature.model import Author, Work, WorkIds, WorkType, merge_works, reconstruct_abstract
from orange_core.literature.sources.openalex import work_from_openalex
from orange_core.shared_types import WorkRef
from pydantic import ValidationError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# --- authors ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "family", "given"),
    [
        ("Ashish Vaswani", "Vaswani", "Ashish"),
        ("Brown, Tom B.", "Brown", "Tom B."),
        ("Juan M. Maldacena", "Maldacena", "Juan M."),
        ("Ludwig van Beethoven", "van Beethoven", "Ludwig"),
        ("Johannes Diderik van der Waals", "van der Waals", "Johannes Diderik"),
        ("Martin Luther King Jr.", "King", "Martin Luther Jr."),
        (" The ATLAS Collaboration", "The ATLAS Collaboration", None),
        ("Wei Wang 0001", "Wang", "Wei"),
        ("Plato", "Plato", None),
        ("张三", "张", "三"),
        ("欧阳修", "欧阳", "修"),
    ],
)
def test_author_parse(name: str, family: str, given: str | None) -> None:
    a = Author.parse(name)
    assert (a.family, a.given) == (family, given)


def test_author_orcid_and_display() -> None:
    a = Author.parse("Ashish Vaswani", orcid="https://orcid.org/0000-0002-7794-2085")
    assert a.orcid == "0000-0002-7794-2085"
    assert a.display_name == "Ashish Vaswani"
    assert Author(family="张", given="三").display_name == "张三"
    assert Author(family="The ATLAS Collaboration").is_organization
    assert not Author(family="Vaswani", given="A").is_organization
    assert Author(orcid="garbage").orcid is None


# --- keys -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ids", "key"),
    [
        (WorkIds(doi="10.1000/X", arxiv="1706.03762", openalex="W1", dblp="conf/a/b"), "doi:10.1000/x"),
        (WorkIds(doi="10.48550/arXiv.1706.03762", openalex="W1"), "arxiv:1706.03762"),
        (WorkIds(arxiv="1706.03762v2", openalex="W1", dblp="conf/a/b"), "arxiv:1706.03762"),
        (WorkIds(openalex="W1", dblp="conf/a/b"), "openalex:W1"),
        (WorkIds(dblp="conf/a/b"), "dblp:conf/a/b"),
    ],
)
def test_work_key_precedence(ids: WorkIds, key: str) -> None:
    assert Work(ids=ids, title="T").key == key


def test_arxiv_doi_fills_arxiv_id_and_aliases() -> None:
    ids = WorkIds(doi="https://doi.org/10.48550/ARXIV.1706.03762", openalex="https://openalex.org/W2626778328")
    assert ids.arxiv == "1706.03762"
    assert ids.aliases() == ["arxiv:1706.03762", "doi:10.48550/arxiv.1706.03762", "openalex:W2626778328"]


def test_work_needs_an_identifier() -> None:
    with pytest.raises(ValidationError):
        Work(ids=WorkIds(doi="garbage"), title="T")


def test_work_key_survives_dump_and_reload() -> None:
    w = Work(ids=WorkIds(doi="10.1000/x"), title="  Some\n  title ", year=2020, type="journal-article")
    data = w.model_dump(mode="json")
    assert data["key"] == "doi:10.1000/x"
    assert data["title"] == "Some title"
    again = Work.model_validate(data)
    assert again == w
    assert Work(ids=WorkIds(doi="10.1000/x"), title="t", type="weird-type").type is WorkType.OTHER


def test_to_work_ref() -> None:
    w = Work(ids=WorkIds(arxiv="1706.03762"), title="Attention", year=2017, venue="NeurIPS", url="https://x")
    ref = w.to_work_ref()
    assert isinstance(ref, WorkRef)
    # unverified by default, like WorkRef itself: a Work may be rebuilt from an unverified library item
    assert ref.key == "arxiv:1706.03762" and not ref.verified and ref.year == 2017 and ref.venue == "NeurIPS"
    ref2 = w.to_work_ref(verified=True, differences={"method": "attention only"})
    assert ref2.verified and ref2.differences == {"method": "attention only"}


# --- abstracts --------------------------------------------------------------------------------


def test_reconstruct_abstract() -> None:
    assert reconstruct_abstract({"The": [0, 3], "dominant": [1], "models": [2], "end.": [4]}) == "The dominant models The end."
    assert reconstruct_abstract(None) is None
    assert reconstruct_abstract({}) is None
    assert reconstruct_abstract({"x": []}) is None


def test_reconstruct_abstract_from_fixture() -> None:
    rec = load("openalex.work.by_doi.json")
    text = reconstruct_abstract(rec["abstract_inverted_index"])
    assert text is not None and text.startswith("The dominant sequence transduction models are based on")


# --- OpenAlex mapping -------------------------------------------------------------------------


def test_openalex_mapping_by_doi_fixture() -> None:
    with frozen_clock(datetime(2026, 11, 27, 12, tzinfo=UTC)):
        w = work_from_openalex(load("openalex.work.by_doi.json"))
    assert w is not None
    assert w.key == "arxiv:1706.03762"
    assert w.ids.openalex == "W2626778328" and w.ids.doi == "10.48550/arxiv.1706.03762"
    assert w.title == "Attention Is All You Need"
    assert w.year == 2017 and w.type is WorkType.CONFERENCE_PAPER
    assert w.venue == "neural information processing systems"
    assert w.authors[0].family == "Vaswani" and w.authors[0].orcid == "0000-0002-7794-2085"
    assert w.cited_by == 128030
    assert w.retracted is False
    assert w.sources_seen == ["openalex"]
    assert w.retrieved_at == datetime(2026, 11, 27, 12, tzinfo=UTC)
    assert "Topic Modeling" in w.topics or w.topics
    # best_oa_location.pdf_url is null and locations[] are absent in the fixture: fall back to arXiv
    assert w.oa_pdf_url == "https://arxiv.org/pdf/1706.03762"
    assert w.url and w.url.startswith("https://proceedings.neurips.cc/")


def test_openalex_oa_pdf_scans_locations() -> None:
    rec = load("openalex.work.by_doi.json")
    rec["locations"] = [
        {"id": "pmh:x", "is_oa": False, "pdf_url": "https://closed.example/paper.pdf"},
        {"id": "pmh:oai:arXiv.org:1706.03762", "is_oa": True, "pdf_url": "https://arxiv.org/pdf/1706.03762v7"},
    ]
    w = work_from_openalex(rec)
    assert w is not None and w.oa_pdf_url == "https://arxiv.org/pdf/1706.03762v7"
    rec["best_oa_location"]["pdf_url"] = "https://best.example/p.pdf"
    w = work_from_openalex(rec)
    assert w is not None and w.oa_pdf_url == "https://best.example/p.pdf"


def test_openalex_null_author_id_and_raw_name() -> None:
    rec = load("openalex.works.search.nokey.json")["results"][0]
    w = work_from_openalex(rec)
    assert w is not None
    assert [a.family for a in w.authors] == ["Brown", "Mann", "Ryder"]
    assert w.abstract and w.abstract.startswith("Recent work has demonstrated")


def test_openalex_retracted_fixture() -> None:
    w = work_from_openalex(load("openalex.work.retracted.select.json"))
    assert w is not None and w.retracted is True
    assert w.key == "doi:10.1016/s0140-6736(97)11096-0"


def test_openalex_record_without_ids_is_skipped() -> None:
    assert work_from_openalex({"title": "x"}) is None


@pytest.mark.parametrize(
    ("raw_type", "source_type", "expected"),
    [
        ("article", "journal", WorkType.JOURNAL_ARTICLE),
        ("article", "conference", WorkType.CONFERENCE_PAPER),
        ("article", "repository", WorkType.PREPRINT),
        ("article", None, WorkType.JOURNAL_ARTICLE),
        ("preprint", None, WorkType.PREPRINT),
        ("book-chapter", None, WorkType.BOOK_CHAPTER),
        ("paratext", None, WorkType.OTHER),
    ],
)
def test_openalex_types(raw_type: str, source_type: str | None, expected: WorkType) -> None:
    rec = {"id": "https://openalex.org/W1", "title": "t", "type": raw_type,
           "primary_location": {"source": {"type": source_type}} if source_type else None}
    w = work_from_openalex(rec)
    assert w is not None and w.type is expected


# --- merging ----------------------------------------------------------------------------------


def _w(**kw: object) -> Work:
    base: dict[str, object] = {"title": "Attention Is All You Need", "year": 2017}
    base.update(kw)
    return Work.model_validate(base)


def test_merge_prefers_openalex_fields_and_unions_ids() -> None:
    arxiv = _w(ids={"arxiv": "1706.03762"}, venue="arXiv", type="preprint", sources_seen=["arxiv"],
               abstract="arXiv abstract", oa_pdf_url="https://arxiv.org/pdf/1706.03762", topics=["cs.CL"],
               authors=[{"family": "Vaswani", "given": "Ashish"}, {"family": "Shazeer", "given": "Noam"}])
    dblp = _w(ids={"dblp": "conf/nips/VaswaniSPUJGKP17"}, title="Attention is All you Need", venue="NIPS",
              type="conference-paper", sources_seen=["dblp"])
    oa = _w(ids={"openalex": "W2626778328", "doi": "10.48550/arxiv.1706.03762"}, venue="NeurIPS",
            type="conference-paper", cited_by=100, sources_seen=["openalex"], topics=["Topic Modeling"],
            authors=[{"family": "Vaswani", "given": "Ashish", "orcid": "0000-0002-7794-2085"}], retracted=False)
    merged = merge_works([arxiv, dblp, oa])
    assert merged.key == "arxiv:1706.03762"
    assert merged.ids.openalex == "W2626778328" and merged.ids.dblp == "conf/nips/VaswaniSPUJGKP17"
    assert merged.title == "Attention Is All You Need"  # OpenAlex first
    assert merged.venue == "NeurIPS"
    assert merged.type is WorkType.CONFERENCE_PAPER
    assert merged.abstract == "arXiv abstract"
    assert merged.oa_pdf_url == "https://arxiv.org/pdf/1706.03762"
    assert merged.cited_by == 100
    assert merged.retracted is False
    assert merged.topics == ["Topic Modeling", "cs.CL"]
    assert set(merged.sources_seen) == {"arxiv", "dblp", "openalex"}
    # the longer author list wins, ORCIDs from other records are kept
    assert [a.family for a in merged.authors] == ["Vaswani", "Shazeer"]
    assert merged.authors[0].orcid == "0000-0002-7794-2085"


def test_merge_real_doi_beats_arxiv_doi_and_retraction_wins() -> None:
    a = _w(ids={"doi": "10.48550/arxiv.1706.03762"}, sources_seen=["openalex"], retracted=False)
    b = _w(ids={"doi": "10.5555/real", "arxiv": "1706.03762"}, sources_seen=["crossref"], retracted=True)
    merged = merge_works([a, b])
    assert merged.ids.doi == "10.5555/real"
    assert merged.key == "doi:10.5555/real"
    assert merged.retracted is True
    assert merge_works([a]) is a
    with pytest.raises(ValueError):
        merge_works([])


def test_merge_retracted_unknown_when_nobody_checked() -> None:
    a = _w(ids={"arxiv": "1706.03762"}, sources_seen=["arxiv"])
    b = _w(ids={"dblp": "conf/a/b"}, sources_seen=["dblp"])
    assert merge_works([a, b]).retracted is None


# --- regressions (review of 2026-11-27) -----------------------------------------------------


def test_closed_access_pdf_is_never_reported_as_open_access() -> None:
    rec = {
        "id": "https://openalex.org/W1",
        "doi": "https://doi.org/10.1000/closed",
        "title": "Closed paper",
        "primary_location": {"is_oa": False, "pdf_url": "https://publisher.example/paywalled.pdf"},
        "best_oa_location": None,
        "locations": [{"is_oa": False, "pdf_url": "https://publisher.example/paywalled.pdf"}, {"pdf_url": "https://x/unknown.pdf"}],
    }
    w = work_from_openalex(rec)
    assert w is not None and w.oa_pdf_url is None
    rec["locations"].append({"is_oa": True, "pdf_url": "https://repo.example/green.pdf"})
    w = work_from_openalex(rec)
    assert w is not None and w.oa_pdf_url == "https://repo.example/green.pdf"


def test_orcids_are_not_given_to_co_authors_with_the_same_surname() -> None:
    openalex = Work(
        ids=WorkIds(doi="10.1000/wang"), title="T", sources_seen=["openalex"],
        authors=[Author.parse("Wei Wang", orcid="0000-0001-0000-0001"), Author.parse("Lei Wang", orcid="0000-0002-0000-0002")],
    )
    crossref = Work(
        ids=WorkIds(doi="10.1000/wang"), title="T", sources_seen=["crossref"],
        authors=[Author(family="Wang", given="Wei"), Author(family="Wang", given="Lei"), Author(family="Li", given="Na")],
    )
    merged = merge_works([openalex, crossref])
    assert [(a.given, a.orcid) for a in merged.authors] == [
        ("Wei", "0000-0001-0000-0001"),
        ("Lei", "0000-0002-0000-0002"),
        ("Na", None),
    ]


def test_ambiguous_orcid_keys_are_never_used() -> None:
    # two Wangs with the same initial: nobody can tell whose ORCID it is
    openalex = Work(ids=WorkIds(doi="10.1000/w"), title="T", sources_seen=["openalex"],
                    authors=[Author.parse("Wei Wang", orcid="0000-0001-0000-0001"), Author.parse("Wan Wang")])
    crossref = Work(ids=WorkIds(doi="10.1000/w"), title="T", sources_seen=["crossref"],
                    authors=[Author(family="Wang", given="Wei"), Author(family="Wang", given="Wan"), Author(family="Li")])
    assert [a.orcid for a in merge_works([openalex, crossref]).authors] == [None, None, None]
    # one key, two different ORCIDs across records: not used either
    a = Work(ids=WorkIds(doi="10.1000/z"), title="T", sources_seen=["openalex"], authors=[Author.parse("Wei Zhang", orcid="0000-0001-0000-0001")])
    b = Work(ids=WorkIds(doi="10.1000/z"), title="T", sources_seen=["dblp"], authors=[Author.parse("Wei Zhang", orcid="0000-0003-0000-0003")])
    c = Work(ids=WorkIds(doi="10.1000/z"), title="T", sources_seen=["crossref"],
             authors=[Author(family="Zhang", given="W."), Author(family="Li", given="N.")])
    assert [x.orcid for x in merge_works([a, b, c]).authors] == [None, None]


def test_work_ref_is_unverified_unless_said_otherwise() -> None:
    w = Work(ids=WorkIds(doi="10.9999/made.up"), title="Made Up", sources_seen=["openalex"])
    assert w.to_work_ref().verified is False
    assert w.to_work_ref(verified=True).verified is True


def test_mappers_keep_the_fetch_time() -> None:
    from orange_core.literature.sources.arxiv import parse_atom
    from orange_core.literature.sources.crossref import work_from_crossref
    from orange_core.literature.sources.dblp import works_from_description, works_from_sparql

    then = datetime(2026, 10, 1, 8, 30, tzinfo=UTC)
    oa = work_from_openalex(load("openalex.work.by_doi.json"), retrieved_at=then)
    cr = work_from_crossref(load("crossref.work.retracted_original.json")["message"], retrieved_at=then)
    ax, _ = parse_atom((FIXTURES / "arxiv.query.id_list_with_doi.atom.xml").read_text(), retrieved_at=then)
    db = works_from_sparql(load("handmade.dblp.sparql.find.json"), retrieved_at=then)
    dd = works_from_description(load("handmade.dblp.sparql.describe.json"), retrieved_at=then)
    assert oa is not None and cr is not None and ax and db and dd
    assert {w.retrieved_at for w in [oa, cr, *ax, *db, *dd]} == {then}
    with frozen_clock(then):
        assert work_from_openalex(load("openalex.work.by_doi.json")).retrieved_at == then  # type: ignore[union-attr]



def test_work_ids_pmid_and_openreview() -> None:
    ids = WorkIds(pmid=32015507, openreview="https://openreview.net/forum?id=gbxhesw4UH")  # type: ignore[arg-type]
    assert ids.pmid == "32015507" and ids.openreview == "gbxhesw4UH"
    assert ids.key() == "pmid:32015507"
    assert ids.aliases() == ["pmid:32015507", "openreview:gbxhesw4UH"]
    assert WorkIds(pmid="PMC123", openreview="a b").key() is None  # invalid values are dropped
    merged = WorkIds(doi="10.1000/x").merged_with(ids)
    assert merged.key() == "doi:10.1000/x" and merged.pmid == "32015507" and merged.openreview == "gbxhesw4UH"
    assert "pmid:32015507" in merged.aliases()
    work = Work(ids=ids, title="T", type=WorkType.SOFTWARE)
    assert WorkRef.model_validate(work.to_work_ref().model_dump()).key == "pmid:32015507"
    assert WorkType("software") is WorkType.SOFTWARE
