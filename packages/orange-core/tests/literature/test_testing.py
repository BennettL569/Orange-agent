"""The in-memory FakeLiteratureService offered to other modules' tests."""

from __future__ import annotations

import pytest
from orange_core.config import LiteratureSection
from orange_core.literature.errors import InvalidQuery, PrivacyRestricted, SourceUnavailable
from orange_core.literature.model import Author, Work, WorkIds
from orange_core.literature.service import IssueCode, VerificationMethod
from orange_core.literature.testing import FakeLiteratureService

RAG = Work(
    ids=WorkIds(arxiv="2005.11401", openalex="W3027879771"),
    title="Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks",
    authors=[Author.parse("Patrick Lewis"), Author.parse("Ethan Perez")],
    year=2020,
    abstract="Large pre-trained language models store factual knowledge in their parameters.",
    cited_by=5000,
    sources_seen=["openalex", "arxiv"],
)
RAG_DBLP = Work(
    ids=WorkIds(dblp="conf/nips/LewisPPPKGKLYR020"),
    title="Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks.",
    authors=[Author.parse("Patrick S. H. Lewis")],
    year=2020,
    venue="NeurIPS",
    sources_seen=["dblp"],
)
RETRACTED = Work(
    ids=WorkIds(doi="10.1016/S0140-6736(97)11096-0"),
    title="Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children",
    authors=[Author(family="Wakefield", given="A.J.")],
    year=1998,
    retracted=True,
    sources_seen=["crossref"],
)
SELF_RAG = Work(
    ids=WorkIds(arxiv="2310.11511"),
    title="Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection",
    year=2023,
    sources_seen=["arxiv"],
)


def fake(**kw) -> FakeLiteratureService:  # type: ignore[no-untyped-def]
    return FakeLiteratureService([RAG, RAG_DBLP, RETRACTED, SELF_RAG], **kw)


async def test_search_uses_privacy_reduction_and_merges() -> None:
    svc = fake(config=LiteratureSection(dblp_keyword_search=True))
    res = await svc.search("We propose a novel retrieval-augmented generation method for NLP tasks")
    assert res.outgoing_query == "retrieval-augmented generation method nlp tasks"
    assert res.privacy_mode == "keywords_only"
    assert [w.key for w in res] == ["arxiv:2005.11401"]  # openalex + arxiv + dblp copies merged
    assert set(res[0].sources_seen) == {"openalex", "arxiv", "dblp"} and res[0].venue == "NeurIPS"
    assert svc.corpus_sources["dblp"].queries == ["retrieval-augmented generation method nlp tasks"]
    assert {r.source for r in res.requests} == {"openalex", "crossref", "arxiv", "dblp"}


async def test_search_rules_match_the_real_service() -> None:
    svc = fake()
    with pytest.raises(PrivacyRestricted):
        await svc.search("retrieval", semantic=True)
    with pytest.raises(InvalidQuery):
        await svc.search("the of and")
    full = fake(config=LiteratureSection(external_search="full"))
    res = await full.search("How do we retrieve and generate?", year_from=2021)
    assert res.outgoing_query == "How do we retrieve and generate"  # tidied, not reduced
    assert [w.key for w in res] == ["arxiv:2310.11511"]  # the 2020 RAG paper is filtered by year


async def test_failures_are_reported_per_source() -> None:
    svc = fake(failures={"crossref": SourceUnavailable("down", details={"source": "crossref"})})
    res = await svc.search("retrieval generation")
    assert res.source_errors == {"crossref": "literature.source_unavailable"}
    everything_down = FakeLiteratureService([RAG], failures={s: SourceUnavailable("down") for s in ("openalex", "crossref", "arxiv", "dblp")})
    with pytest.raises(SourceUnavailable):
        await everything_down.search("retrieval")


async def test_get_and_add() -> None:
    svc = fake()
    assert (await svc.get("arXiv:2005.11401v2")) is RAG
    assert await svc.get("doi:10.1000/missing") is None
    extra = Work(ids=WorkIds(doi="10.1000/new"), title="New", sources_seen=["crossref"])
    svc.add(extra)
    assert await svc.get("https://doi.org/10.1000/NEW") is extra


async def test_verify_reference_rules() -> None:
    svc = fake()
    ok = await svc.verify_reference(title="Retrieval-augmented generation for knowledge-intensive NLP tasks", authors=["Lewis, P."], year=2020)
    assert ok.verified and ok.method is VerificationMethod.OPENALEX
    by_id = await svc.verify_reference(arxiv="2005.11401", title="Something else entirely", year=2020)
    assert by_id.exists and not by_id.verified
    assert [i.code for i in by_id.issues] == [IssueCode.TITLE_MISMATCH]
    retracted = await svc.verify_reference(doi="10.1016/s0140-6736(97)11096-0")
    assert retracted.exists and not retracted.verified
    assert [i.code for i in retracted.issues] == [IssueCode.RETRACTED]
    assert await svc.check_retraction("10.1016/S0140-6736(97)11096-0") is True
    assert await svc.check_retraction("10.1000/unknown") is None
    missing = await svc.verify_reference(title="Retrieval augmented generation for knowledge tasks", year=2020)
    assert not missing.exists and [c.key for c in missing.candidates] == ["arxiv:2005.11401", "dblp:conf/nips/LewisPPPKGKLYR020"]
    assert missing.lookups[0].source == "fake"


async def test_disabled_sources_are_invisible() -> None:
    svc = fake(config=LiteratureSection(sources=["dblp"]))
    r = await svc.verify_reference(title="Self-RAG: Learning to Retrieve, Generate, and Critique through Self-Reflection")
    assert not r.exists  # only known to arXiv, which is disabled
    r2 = await svc.verify_reference(title="Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks", year=2020)
    assert r2.verified and r2.method is VerificationMethod.DBLP


async def test_retraction_semantics_follow_the_real_gate() -> None:
    """Corpus works count as checked (not retracted) unless every retraction service fails."""
    paper = Work(ids=WorkIds(doi="10.1000/paper"), title="A Paper on Graphs", authors=[Author(family="Lovelace")],
                 year=2020, sources_seen=["crossref"])
    ok = await FakeLiteratureService([paper]).verify_reference(doi="10.1000/paper")
    assert ok.verified and ok.work is not None and ok.work.retracted is False
    down = SourceUnavailable("down")
    blocked = await FakeLiteratureService([paper], failures={"openalex": down, "crossref": down}).verify_reference(
        title="A Paper on Graphs", year=2020
    )
    assert blocked.exists and not blocked.verified
    assert [(i.code, i.details) for i in blocked.issues] == [
        (IssueCode.RETRACTION_UNCHECKED, {"reason": "error", "code": "literature.source_unavailable"})
    ]
    one_down = await FakeLiteratureService([paper], failures={"openalex": down}).verify_reference(doi="10.1000/paper")
    assert one_down.verified


async def test_the_demo_literature_keeps_no_record_of_retraction_checks() -> None:
    """The demo server keeps its literature service as long as a workspace is open: the fake's test
    record of retraction checks must not grow there."""
    from orange_core.explore.demo import demo_literature

    lit = demo_literature()
    status, _ = await lit.recheck_retraction("10.1000/not-in-the-demo-corpus")
    assert status.retracted is None and getattr(lit, "retraction_checks", None) is None
