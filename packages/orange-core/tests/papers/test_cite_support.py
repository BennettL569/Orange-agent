"""Unit tests for deterministic citation support logic (Part A; C1, C2, C4, C5, C9, C17)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from orange_core.literature.library import Library
from orange_core.literature.model import Author, Work, WorkIds
from orange_core.literature.service import VerificationMethod, VerificationResult
from orange_core.papers import PaperService
from orange_core.papers import cite_support as cs
from orange_core.papers.cite_support_schemas import (
    CITE_SUPPORT_VERSION,
    CiteSupportReport,
    SupportDraft,
    SupportItem,
)
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.review_demo import demo_review_handlers, demo_support
from orange_core.papers.reviewing import _citations_block
from orange_core.papers.values import PaperValue
from orange_core.prompts import PromptRegistry
from orange_core.references.fulltext import parsed_body, parsed_document
from orange_core.runtime_api import AgentCall, CallAttribution, ModelRef
from orange_core.workspace import Workspace


def _add_entry(
    ws: Workspace,
    citekey: str,
    *,
    title: str = "Synthetic Study",
    abstract: str | None = None,
    body: str | None = None,
    origin: str = "custom_origin",
    authors: list[str] | None = None,
) -> Any:
    lib = Library.for_workspace(ws)
    work = Work(
        ids=WorkIds(doi=f"10.9999/{citekey}"),
        title=title,
        authors=[Author.parse(a) for a in (authors or ["Alex Example"])],
        year=2024,
        abstract=abstract,
    )
    ver = VerificationResult(exists=True, verified=True, method=VerificationMethod.DOI, work=work)
    entry = lib.add(work, citekey=citekey, verification=ver)
    if body is not None:
        parsed_dir = ws.paths.references_parsed
        parsed_dir.mkdir(parents=True, exist_ok=True)
        path = parsed_dir / f"{citekey}.md"
        path.write_text(parsed_document({"title": title, "citekey": citekey}, body), encoding="utf-8")
        entry = lib.set_fulltext(
            citekey,
            {
                "origin": origin,
                "parsed": f"references/parsed/{citekey}.md",
                "chars": len(body),
            },
        )
    return entry


# --- C1: sentence cutting and pairs ----------------------------------------------------------


def test_citing_pairs_handles_abbreviations_decimals_initials_cjk_borders_and_values() -> None:
    paper_dir = "papers/W0001"
    intro_file = f"{paper_dir}/sections/introduction.tex"
    method_file = f"{paper_dir}/sections/method.tex"
    intro_tex = (
        "\\section{Introduction}\\label{sec:intro}\n"
        "Lead context before first citation.\n"
        "Earlier work (e.g. Fig. 1, Figs. 2, Eq. 3, Eqs. 4, Sec. 5, Tab. 6, Ref. 7, Refs. 8, "
        "No. 9, approx. 0.95, cf. J. Smith et al. vs. resp. baseline) reached \\ov{R0001.acc} "
        "and \\ov{R9999.unknown} [@alpha; @beta].\n"
        "% Comment with fake sentence. And [@commented].\n"
        "Multi-line sentence\n"
        "continues here with same key twice [@alpha] and [@alpha].\n"
        "Citation after period works. [@gamma] Trailing context sentence.\n"
        "\n"
        "中文第一句说明背景。第二句引用该工作 [@zhkey]。第三句是后文！[@afterzh] 第四句？\n"
        "\\begin{itemize}\n"
        "  \\item Item one cites [@itemone]. Item context.\n"
        "  \\item Item two cites [@itemtwo].\n"
        "\\end{itemize}\n"
        "\\begin{figure}\n"
        "  \\includegraphics{figures/a.pdf}\n"
        "  \\caption{Caption sentence cites [@capkey]. Caption context.}\n"
        "\\end{figure}\n"
    )
    method_tex = "\\section{Method}\nSecond file cites [@methodkey].\n"
    val = PaperValue(
        key="R0001.acc",
        value=0.812,
        number="81.2",
        unit="\\%",
        text="81.2%",
        run_id="R0001",
        experiment_id="E0001",
        point_id=None,
        entry_id="le_1",
        name="acc",
        split="test",
        seed=0,
        step=None,
        ledger_unit="%",
        source_file="m.json",
        source_line=1,
    )
    pairs = cs.citing_pairs([(intro_file, intro_tex), (method_file, method_tex)], paper_dir, {"R0001.acc": val})

    keys = [p.citekey for p in pairs]
    assert keys == ["alpha", "beta", "alpha", "gamma", "zhkey", "afterzh", "itemone", "itemtwo", "capkey", "methodkey"]
    assert all(p.citekey != "commented" for p in pairs)

    # First pair: abbreviations, decimals, initials kept intact; \ov expanded; unknown \ov preserved
    p0, p1 = pairs[0], pairs[1]
    assert p0.file == intro_file and p0.section == "introduction" and p0.line == 3
    assert p0.sentence == p1.sentence
    assert "e.g. Fig. 1" in p0.sentence and "J. Smith et al." in p0.sentence and "0.95" in p0.sentence
    assert "81.2%" in p0.sentence and "\\ov{R9999.unknown}" in p0.sentence
    assert "[@alpha; @beta]" in p0.sentence
    assert "Lead context before first citation." in p0.context
    assert "Multi-line sentence continues here" in p0.context
    assert "Introduction" not in p0.context  # \section heading is a hard border

    # Multi-line sentence across comment-only line, deduplicated @alpha
    p2 = pairs[2]
    assert p2.sentence == "Multi-line sentence continues here with same key twice [@alpha] and [@alpha]."
    assert "Comment with fake sentence" not in p2.sentence
    assert p2.line == 6

    # Citation right after period belongs to the sentence before it
    p3 = pairs[3]
    assert p3.sentence == "Citation after period works. [@gamma]"
    assert p3.line == 7
    assert "Trailing context sentence." in p3.context
    assert "Multi-line sentence continues here" in p3.context

    # CJK sentences and citation after CJK terminator
    p4, p5 = pairs[4], pairs[5]
    assert p4.sentence == "第二句引用该工作 [@zhkey]。"
    assert "中文第一句说明背景。" in p4.context and "第三句是后文！[@afterzh]" in p4.context
    assert p5.sentence == "第三句是后文！[@afterzh]"
    assert "第四句？" in p5.context

    # Hard borders: \item and \caption isolate their blocks
    p6, p7, p8 = pairs[6], pairs[7], pairs[8]
    assert p6.sentence == "Item one cites [@itemone]." and p6.context == "Item context."
    assert p7.sentence == "Item two cites [@itemtwo]." and p7.context == ""
    assert p8.sentence == "Caption sentence cites [@capkey]." and p8.context == "Caption context."

    # File order preserved
    p9 = pairs[9]
    assert p9.file == method_file and p9.section == "method" and p9.line == 2


def test_parsed_body_strips_yaml_front_matter_only() -> None:
    doc = parsed_document({"title": "Demo", "citekey": "a"}, "# Heading\n\nBody text.")
    assert parsed_body(doc) == "# Heading\n\nBody text.\n"
    plain = "No front matter here.\n"
    assert parsed_body(plain) == plain
    hr = "---\nnot a mapping\n---\nBody\n"
    assert parsed_body(hr) == hr


# --- C2: sources, cache, plan_support, personal data -----------------------------------------


def test_load_source_reads_fulltext_without_origin_filter_and_ignores_links(workspace: Workspace) -> None:
    e_full = _add_entry(workspace, "full1", body="Full text body here.", abstract="Abs text.", origin="anything")
    src = cs.load_source(workspace, e_full)
    assert src.body == "Full text body here."
    assert src.abstract == "Abs text."
    assert src.relpath == "full1.md"
    assert src.basis == "fulltext"

    # Symlinked parsed file means no body, falls back to abstract
    e_link = _add_entry(workspace, "linked1", abstract="Fallback abstract.")
    secret = workspace.root.parent / "outside.md"
    secret.write_text("SECRET OUTSIDE FILE", encoding="utf-8")
    link_path = workspace.paths.references_parsed / "linked1.md"
    link_path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(secret, link_path)
    Library.for_workspace(workspace).set_fulltext("linked1", {"parsed": "references/parsed/linked1.md"})
    e_link = Library.for_workspace(workspace).require("linked1")
    src_link = cs.load_source(workspace, e_link)
    assert src_link.body is None and src_link.abstract == "Fallback abstract." and src_link.basis == "abstract"

    # Neither fulltext nor abstract
    e_empty = _add_entry(workspace, "empty1")
    src_empty = cs.load_source(workspace, e_empty)
    assert not src_empty.has_text and src_empty.basis is None


def test_cache_and_usable_rules(workspace: Workspace) -> None:
    key = "a" * 64
    assert cs.cache_get(workspace, key) is None
    cs.cache_put(
        workspace,
        key,
        {
            "verdict": "supported",
            "basis": "fulltext",
            "quote": "Exact verified quote from text.",
            "explanation": "Supported.",
            "passages": "MUST NEVER BE STORED",
        },
        job_id="J0001",
    )
    raw = json.loads((workspace.paths.cache_dir / cs.CITE_SUPPORT_DIR / f"{key}.json").read_text(encoding="utf-8"))
    assert "passages" not in raw and raw["version"] == CITE_SUPPORT_VERSION and raw["job_id"] == "J0001"
    got = cs.cache_get(workspace, key)
    assert got is not None and got["verdict"] == "supported"
    assert cs.usable(got, refresh=False, job_id="J0002") is True
    assert cs.usable(got, refresh=True, job_id="J0002") is False
    assert cs.usable(got, refresh=True, job_id="J0001") is True

    # Wrong version -> ignored
    bad_path = workspace.paths.cache_dir / cs.CITE_SUPPORT_DIR / f"{'b' * 64}.json"
    bad_path.write_text(json.dumps({"version": 999, "key": "b" * 64, "verdict": "supported"}), encoding="utf-8")
    assert cs.cache_get(workspace, "b" * 64) is None

    # Corrupt JSON -> ignored
    corrupt = workspace.paths.cache_dir / cs.CITE_SUPPORT_DIR / f"{'c' * 64}.json"
    corrupt.write_text("{broken", encoding="utf-8")
    assert cs.cache_get(workspace, "c" * 64) is None

    # Symlinked cache entry -> ignored
    target = workspace.root.parent / "cache_target.json"
    target.write_text(json.dumps({"version": 1, "key": "d" * 64, "verdict": "supported"}), encoding="utf-8")
    link = workspace.paths.cache_dir / cs.CITE_SUPPORT_DIR / f"{'d' * 64}.json"
    os.symlink(target, link)
    assert cs.cache_get(workspace, "d" * 64) is None


def test_plan_support_classifies_cannot_check_and_deduplicates_keys(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="Test", authors=[{"name": "Ada Lovelace", "email": "ada@example.org"}])
    _add_entry(workspace, "hasfull", body="Synthetic method achieves fast convergence on synthetic benchmarks.")
    _add_entry(workspace, "hasabs", abstract="Synthetic abstract describing a simple heuristic.")
    _add_entry(workspace, "notext")

    folder = svc.paper_dir(paper)
    (folder / "sections" / "introduction.tex").write_text(
        "\\section{Introduction}\n"
        "Ada Lovelace wrote this sentence [@hasfull].\n\n"
        "Unknown work cited here [@missing].\n\n"
        "Work without stored text [@notext].\n\n"
        "Fast convergence was shown [@hasfull].\n\n"
        "Fast convergence was shown [@hasfull].\n\n"
        "Heuristic works [@hasabs].\n",
        encoding="utf-8",
    )
    prompt_ref = PromptRegistry().get(cs.PROMPT_ID).ref
    plan = cs.plan_support(svc, paper.id, prompt_ref)

    assert plan.estimate["pairs"] == 6
    assert plan.estimate["calls"] == 2  # duplicate identical sentence shares one open key!
    assert plan.estimate["cached"] == 0
    assert plan.estimate["skipped"] == 0
    assert plan.estimate["cannot_check"] == {"no_text": 1, "personal_data": 1, "unknown_citekey": 1}
    assert plan.estimate["by_basis"] == {"fulltext": 2, "abstract": 1}

    # Stored sentence for personal_data item is redacted
    personal_item = next(i for i in plan.items if i.reason == "personal_data")
    assert "Ada Lovelace" not in personal_item.sentence
    assert "[author block removed]" in personal_item.sentence
    assert personal_item.key is None


# --- C4 & C5: settle -------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", ["supported", "partly_supported", "contradicted"])
def test_settle_lowers_unverified_quote_for_all_quoted_verdicts(verdict: str) -> None:
    passages = [("P1", "Alpha beta gamma delta epsilon zeta eta theta.")]
    source = cs.SupportSource(body=passages[0][1], abstract=None, relpath="a.md", sha256="x")
    draft = SupportDraft(verdict=verdict, passage="P1", quote="Completely fabricated words not present.", explanation="Reason.")
    settled = cs.settle(draft, passages, source, basis="fulltext", cross_language=False, by_vector=False)
    assert settled["verdict"] == "cannot_check"
    assert settled["reason"] == "quote_not_found"
    assert settled["proposed_verdict"] == verdict
    assert settled["quote"] == ""


def test_settle_accepts_quote_in_other_passage_rejects_splice_and_cuts_after_check() -> None:
    long_sentence = "A" * 10 + " " + "synthetic verified claim phrase " * 12 + "end."
    assert len(long_sentence) > cs.STORED_QUOTE_CHARS
    passages = [
        ("P1", "Unrelated opening paragraph without matching phrase."),
        ("P2", f"Prefix text. {long_sentence} Suffix text."),
    ]
    source = cs.SupportSource(body=passages[0][1] + "\n\n" + passages[1][1], abstract=None, relpath="a.md", sha256="x")

    # Named P1, actually in P2 -> accepted, and truncated to STORED_QUOTE_CHARS only AFTER verification
    draft = SupportDraft(verdict="supported", passage="P1", quote=long_sentence, explanation="Matches P2.")
    settled = cs.settle(draft, passages, source, basis="fulltext", cross_language=False, by_vector=False)
    assert settled["verdict"] == "supported"
    assert len(settled["quote"]) == cs.STORED_QUOTE_CHARS

    # Splicing end of P1 + start of P2 -> rejected (one QuoteIndex per passage)
    splice = SupportDraft(
        verdict="supported",
        passage="P1",
        quote="without matching phrase. Prefix text.",
        explanation="Spliced.",
    )
    bad = cs.settle(splice, passages, source, basis="fulltext", cross_language=False, by_vector=False)
    assert bad["verdict"] == "cannot_check" and bad["reason"] == "quote_not_found"

    # Short quote (< 12 non-space Latin, < 6 CJK) -> rejected; 6 CJK -> accepted
    short_en = SupportDraft(verdict="supported", passage="P2", quote="Prefix text", explanation="Too short.")
    assert cs.settle(short_en, passages, source, basis="fulltext", cross_language=False, by_vector=False)["reason"] == "quote_not_found"

    zh_passages = [("P1", "本方法在合成数据上收敛更快。")]
    zh_source = cs.SupportSource(body=zh_passages[0][1], abstract=None, relpath="z.md", sha256="z")
    zh_ok = SupportDraft(verdict="supported", passage="P1", quote="在合成数据上收敛", explanation="够长。")
    assert cs.settle(zh_ok, zh_passages, zh_source, basis="fulltext", cross_language=False, by_vector=False)["verdict"] == "supported"
    zh_short = SupportDraft(verdict="supported", passage="P1", quote="收敛更快", explanation="太短。")
    assert cs.settle(zh_short, zh_passages, zh_source, basis="fulltext", cross_language=False, by_vector=False)["reason"] == "quote_not_found"


def test_settle_not_found_drops_quote_and_sets_weak_reason() -> None:
    draft = SupportDraft(verdict="not_found", passage="P1", quote="Should be dropped.", explanation="Not settled.")
    passages = [("P1", "Some text here.")]
    source = cs.SupportSource(body="Some text here.", abstract="Some abstract.", relpath="a.md", sha256="x")

    abs_res = cs.settle(draft, passages, source, basis="abstract", cross_language=False, by_vector=False)
    assert abs_res["verdict"] == "not_found" and abs_res["quote"] == "" and abs_res["weak_reason"] == "abstract_only"

    cross_bm25 = cs.settle(draft, passages, source, basis="fulltext", cross_language=True, by_vector=False)
    assert cross_bm25["weak_reason"] == "cross_language"

    cross_vec = cs.settle(draft, passages, source, basis="fulltext", cross_language=True, by_vector=True)
    assert cross_vec["weak_reason"] is None

    same_lang = cs.settle(draft, passages, source, basis="fulltext", cross_language=False, by_vector=False)
    assert same_lang["weak_reason"] is None


# --- C9 & Freshness: report, schema, markdown neutralization, link safety --------------------


def test_report_order_schema_markdown_and_link_safety(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="Report Test", authors=["Ada Lovelace"])
    raw_items = [
        SupportItem(id="S1", citekey="a", file="f", line=1, sentence="s1", verdict="supported", basis="fulltext", quote="q", explanation="ok", key="1" * 64),
        SupportItem(id="S2", citekey="b", file="f", line=2, sentence="s2", verdict="cannot_check", reason="no_text"),
        SupportItem(id="S3", citekey="c", file="f", line=3, sentence="s3", verdict="not_found", basis="abstract", weak_reason="abstract_only", explanation="abs", key="2" * 64),
        SupportItem(id="S4", citekey="d", file="f", line=4, sentence="s4", verdict="partly_supported", basis="fulltext", quote="q", explanation="part", key="3" * 64),
        SupportItem(id="S5", citekey="e", file="f", line=5, sentence="s5", verdict="not_found", basis="fulltext", explanation="none", key="4" * 64),
        SupportItem(
            id="S6",
            citekey="f",
            file="f",
            line=6,
            sentence="s6",
            verdict="contradicted",
            basis="fulltext",
            quote="<script>alert(1)</script> [click](https://evil.invalid)",
            explanation="<b>bad</b> ![img](https://evil.invalid/x.png)",
            key="5" * 64,
        ),
    ]
    report = cs.build_report(paper.id, raw_items, job_id="J0001", created_at="2026-12-01T00:00:00Z", prompt_ref="p@1#abc", calls=5)
    assert [i.citekey for i in report.items] == ["f", "e", "d", "c", "b", "a"]
    assert [i.id for i in report.items] == ["S1", "S2", "S3", "S4", "S5", "S6"]
    assert report.weak == 1 and report.counts["contradicted"] == 1

    # Validate against the exported JSON schema file on disk (C9)
    assert isinstance(report, CiteSupportReport)
    repo_root = Path(__file__).resolve().parents[4]
    exported_report_schema = json.loads(
        (repo_root / "schemas" / "papers" / "cite-support-report.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(report.model_dump(mode="json"), exported_report_schema)
    exported_verdict_schema = json.loads(
        (repo_root / "schemas" / "papers" / "cite-support-verdict.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(
        SupportDraft(verdict="supported", passage="P1", quote="exact quote text", explanation="Matches.").model_dump(
            mode="json"
        ),
        exported_verdict_schema,
    )

    # Markdown neutralizes HTML and links, and carries honest notice in both languages
    for locale, weak_word in (("en", "weak evidence"), ("zh-CN", "弱证据")):
        md = cs.render_markdown(report, locale)
        assert "<script>" not in md and "<b>" not in md
        assert "[click](https://evil.invalid)" not in md
        assert "![img](https://evil.invalid/x.png)" not in md
        assert weak_word in md.lower()

    # Write & read back
    written = cs.write_report_files(svc, paper, report, "en")
    assert written["path"].endswith("/cite-support/report.json")
    loaded = cs.read_report(svc, paper)
    assert loaded is not None and loaded.model_dump() == report.model_dump()

    # Symlinked cite-support/ folder is refused on write and returns None on read
    other = svc.create(title="Link Test", authors=["Ada Lovelace"])
    outside = workspace.root.parent / "linked_cs"
    outside.mkdir()
    os.symlink(outside, svc.paper_dir(other) / cs.CITE_SUPPORT_DIR)
    with pytest.raises(PaperFileLink):
        cs.write_report_files(svc, other, report, "en")
    assert cs.read_report(svc, other) is None


def test_fresh_items_tracks_moved_pairs_and_drops_stale(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="Fresh Test", authors=["Ada Lovelace"])
    _add_entry(workspace, "k1", body="Synthetic alpha method lowers variance on synthetic tasks.")
    prompt_ref = PromptRegistry().get(cs.PROMPT_ID).ref

    assert cs.fresh_items(svc, paper.id, prompt_ref) == []

    folder = svc.paper_dir(paper)
    sec = folder / "sections" / "introduction.tex"
    sec.write_text("\\section{Introduction}\nAlpha method lowers variance [@k1].\n", encoding="utf-8")
    plan = cs.plan_support(svc, paper.id, prompt_ref)
    key = plan.items[0].key
    assert key is not None

    report = cs.build_report(
        paper.id,
        [
            SupportItem(
                id="S1",
                citekey="k1",
                file=plan.items[0].file,
                line=2,
                section="introduction",
                sentence=plan.items[0].sentence,
                verdict="supported",
                basis="fulltext",
                quote="Synthetic alpha method lowers variance",
                explanation="Matches.",
                key=key,
            ),
            SupportItem(
                id="S2",
                citekey="k1",
                file=plan.items[0].file,
                line=2,
                section="introduction",
                sentence="No key item.",
                verdict="cannot_check",
                reason="no_text",
                key=None,
            ),
        ],
        prompt_ref=prompt_ref,
    )
    cs.write_report_files(svc, paper, report, "en")

    # Move the sentence down by 3 blank lines (same paragraph context = "") -> still fresh with new line!
    sec.write_text("\\section{Introduction}\n\n\n\nAlpha method lowers variance [@k1].\n", encoding="utf-8")
    fresh = cs.fresh_items(svc, paper.id, prompt_ref)
    supported_id = next(i.id for i in report.items if i.verdict == "supported")
    assert len(fresh) == 1 and fresh[0].id == supported_id and fresh[0].line == 5

    # Change the sentence -> no longer fresh
    sec.write_text("\\section{Introduction}\nAlpha method increases variance [@k1].\n", encoding="utf-8")
    assert cs.fresh_items(svc, paper.id, prompt_ref) == []


# --- Prompt & DEMO handler -------------------------------------------------------------------


def test_prompt_renders_and_demo_support_is_deterministic() -> None:
    registry = PromptRegistry()
    assert cs.PROMPT_ID in demo_review_handlers()
    rendered = registry.render(
        cs.PROMPT_ID,
        work="[@k1] Synthetic Study (2024)",
        basis="fulltext",
        sentence="Synthetic solver reduces memory usage by half [@k1].",
        context="none",
        passages="[P1]\nOur synthetic solver reduces memory usage by half on benchmark tasks.",
    )
    call = AgentCall(
        role="citation_reviewer",
        model=ModelRef.parse("demo:qwen-demo-1"),
        instructions=rendered.text,
        user_prompt="Judge the citing sentence.",
        prompt_ref=rendered.ref,
        output_type=SupportDraft,
        attribution=CallAttribution(role="citation_reviewer", stage="cite_support"),
    )
    out = SupportDraft.model_validate(demo_support(call))
    assert out.verdict == "supported" and out.passage == "P1" and "reduces memory usage" in out.quote

    # Negated passage -> contradicted
    rendered_contra = registry.render(
        cs.PROMPT_ID,
        work="[@k1] Synthetic Study (2024)",
        basis="fulltext",
        sentence="Synthetic solver reduces memory usage by half [@k1].",
        context="none",
        passages="[P1]\nOur synthetic solver does not reduce memory usage on benchmark tasks.",
    )
    out_contra = SupportDraft.model_validate(demo_support(call.model_copy(update={"instructions": rendered_contra.text})))
    assert out_contra.verdict == "contradicted" and out_contra.passage == "P1"

    # Unrelated passage -> not_found
    rendered_nf = registry.render(
        cs.PROMPT_ID,
        work="[@k1] Synthetic Study (2024)",
        basis="fulltext",
        sentence="Synthetic solver reduces memory usage by half [@k1].",
        context="none",
        passages="[P1]\nWeather forecasting relies on atmospheric barometric sensors.",
    )
    out_nf = SupportDraft.model_validate(demo_support(call.model_copy(update={"instructions": rendered_nf.text})))
    assert out_nf.verdict == "not_found" and out_nf.quote == ""


def test_only_the_capitalised_abbreviation_no_keeps_a_sentence_open() -> None:
    tex = "The answer is no. We follow No. 9 of the list [@alpha].\n"
    pairs = cs.citing_pairs([("papers/W0001/sections/a.tex", tex)], "papers/W0001", {})
    assert [(p.sentence, p.context) for p in pairs] == [("We follow No. 9 of the list [@alpha].", "The answer is no.")]


# --- H4: sign and whole number in quotes -----------------------------------------------------

_SIGNED = "Trials showed a change of \u221225 percent in mortality with state-of-the-\nart care in 10-25 percent of wards."


@pytest.mark.parametrize(
    "quote,kept",
    [
        ("a change of 25 percent in mortality", False),
        ("25 percent in mortality with", False),
        ("5 percent in mortality with", False),
        ("a change of -25 percent in mortality", True),
        ("-25 percent in mortality with", True),
        ("mortality with state-of-the-art care", True),
        ("25 percent of wards", True),
    ],
)
def test_a_quote_keeps_the_sign_and_the_whole_number(quote: str, kept: bool) -> None:
    src = cs.SupportSource(body=_SIGNED, abstract=None, relpath="k.md", sha256="x")
    out = cs.settle(
        SupportDraft(verdict="contradicted", passage="P1", quote=quote, explanation="x"),
        [("P1", _SIGNED)],
        src,
        basis="fulltext",
        cross_language=False,
        by_vector=False,
    )
    assert (out["verdict"] == "contradicted") is kept


@pytest.mark.parametrize(
    "quote,kept",
    [
        ("mortality fell by 1", False),
        ("mortality fell by 15", False),
        ("mortality fell by 15.5 percent", True),
        ("in 2020 the cohort had 3", True),
    ],
)
def test_a_quote_does_not_stop_inside_a_number(quote: str, kept: bool) -> None:
    text = "Overall mortality fell by 15.5 percent; in 2020 the cohort had 3, 5 and 8 sites."
    assert cs._quote_in_text(text, quote) is kept


# --- M4: structurally invalid cache entries --------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"verdict": "supported", "basis": "none", "quote": "q", "explanation": "e"},
        {"verdict": "contradicted"},
        {"verdict": "contradicted", "basis": "fulltext", "quote": ""},
        {"verdict": "not_found", "basis": None},
        {"verdict": "not_found", "basis": "fulltext", "weak_reason": "whatever"},
    ],
)
def test_structurally_invalid_cache_entry_is_a_miss(workspace: Workspace, bad: dict[str, Any]) -> None:
    key = "a" * 64
    folder = workspace.paths.cache_dir / cs.CITE_SUPPORT_DIR
    folder.mkdir(parents=True)
    (folder / f"{key}.json").write_text(json.dumps({"version": 1, "key": key, "job_id": "J0001", **bad}))
    assert cs.cache_get(workspace, key) is None


# --- M2: reviewer sees which sentence a verdict is about -------------------------------------


def test_reviewer_sees_which_sentence_a_verdict_is_about() -> None:
    base = dict(id="S1", citekey="k", file="papers/W0001/sections/a.tex", basis="fulltext", explanation="e", section="a")
    items = [
        SupportItem(
            **{**base, "line": 9, "sentence": "Quality of life improved [@k].", "verdict": "contradicted", "quote": "Quality fell."}
        ),
        SupportItem(
            **{**base, "line": 3, "sentence": "Mortality fell [@k].", "verdict": "supported", "quote": "Mortality fell."}
        ),
    ]
    block = _citations_block(
        {
            "citations": [{"citekey": "k", "known": True, "title": "T", "contexts": []}],
            "cite_support": [i.model_dump() for i in items],
        }
    )
    lines = [x for x in block.splitlines() if "Support check" in x]
    assert "Quality of life improved" in lines[0] and "Mortality fell [@k]" in lines[1]
    assert "papers/W0001/sections/a.tex:9" in lines[0] and "papers/W0001/sections/a.tex:3" in lines[1]


# --- M11: glued citation ends sentence; abbreviations stay intact ----------------------------


@pytest.mark.parametrize("glue", ["", "~", " ~"])
def test_a_citation_glued_to_the_full_stop_ends_its_sentence(glue: str) -> None:
    pairs = cs.citing_pairs(
        [("papers/W0001/sections/a.tex", f"Mortality rises.{glue}[@a] Mortality falls [@b].")],
        "papers/W0001",
        {},
    )
    assert [(p.citekey, p.sentence) for p in pairs] == [
        ("a", f"Mortality rises.{glue}[@a]"),
        ("b", "Mortality falls [@b]."),
    ]


def test_abbreviation_with_tilde_citation_stays_one_sentence() -> None:
    tex = "Smith et al.~[@a] showed that mortality falls [@b].\n"
    pairs = cs.citing_pairs([("papers/W0001/sections/a.tex", tex)], "papers/W0001", {})
    assert [(p.citekey, p.sentence) for p in pairs] == [
        ("a", "Smith et al.~[@a] showed that mortality falls [@b]."),
        ("b", "Smith et al.~[@a] showed that mortality falls [@b]."),
    ]


# --- M7 & M8: hidden characters in abstract; linked parent folder below references/parsed ----


def test_abstract_has_no_hidden_characters(workspace: Workspace) -> None:
    e = _add_entry(workspace, "k", abstract="Trials by A\u200bda \u202echanged\U000e0061 mortality.")
    src = cs.load_source(workspace, e)
    assert src.abstract == "Trials by Ada changed mortality."


def test_linked_parent_folder_is_not_followed(workspace: Workspace, tmp_path: Path) -> None:
    out = tmp_path / "outside"
    out.mkdir()
    (out / "k.md").write_text("PRIVATE OUTSIDE TEXT")
    _add_entry(workspace, "k")
    workspace.paths.references_parsed.mkdir(parents=True, exist_ok=True)
    (workspace.paths.references_parsed / "sub").symlink_to(out, target_is_directory=True)
    e = Library.for_workspace(workspace).set_fulltext("k", {"origin": "x", "parsed": "references/parsed/sub/k.md"})
    assert cs.load_source(workspace, e).body is None


def test_linked_references_folder_still_works(workspace: Workspace, tmp_path: Path) -> None:
    import shutil

    disk = tmp_path / "other_disk_refs"
    shutil.move(str(workspace.root / "references"), str(disk))
    (workspace.root / "references").symlink_to(disk, target_is_directory=True)
    e = _add_entry(workspace, "moved", body="Stored full text on another disk.\n")
    src = cs.load_source(workspace, e)
    assert src.body == "Stored full text on another disk."


# --- L6: prompt forbids blaming the author on not_found --------------------------------------


def test_support_prompt_forbids_blaming_author_on_not_found() -> None:
    rendered = PromptRegistry().render(
        cs.PROMPT_ID,
        work="[@k] Study",
        basis="fulltext",
        sentence="Claim [@k].",
        context="",
        passages="[P1]\nSome text.",
    )
    text = rendered.text.lower()
    assert "only what the passages say or do not say" in text
    assert "not_found" in text and "never say that the sentence, the citation, or the author is wrong" in text


# --- Polish A2 & A3: word boundaries, range signs, sentence-opening citations ----------------


@pytest.mark.parametrize(
    "text,quote,kept",
    [
        ("An insignificant improvement in accuracy was observed.", "significant improvement in accuracy", False),
        ("We saw significant improvements in accuracy overall.", "significant improvement", False),
        ("An insignificant improvement in accuracy was observed.", "insignificant improvement in accuracy", True),
        ("中文significant improvement in accuracy中文", "significant improvement in accuracy", True),
        ("本方法在合成数据上收敛更快。", "在合成数据上收敛", True),
        ("Trials ran in 10-25 percent of wards.", "-25 percent of wards", False),
        ("Trials ran in 10\u201325 percent of wards.", "-25 percent of wards", False),
        ("Trials ran in 10 - 25 percent of wards.", "-25 percent of wards", False),
        ("Trials showed a change of \u221225 percent in mortality.", "-25 percent in mortality", True),
        ("Trials showed (-25 percent in mortality).", "-25 percent in mortality", True),
        ("Наблюдалось незначительное улучшение точности модели.", "значительное улучшение точности", False),
        ("A non-significant improvement in accuracy was observed.", "significant improvement in accuracy", False),
        ("An in-\nsignificant improvement in accuracy was observed.", "significant improvement in accuracy", False),
        ("A state-of-the-\nart solver for sparse grids.", "state-of-the-art solver", True),
        ("The method cannot help and the model can't converge here.", "and the model can", False),
        ("Errors fell\u2014significant improvement in accuracy followed.", "significant improvement in accuracy", True),
        ("We saw a significant improvement\u2014in every trial.", "a significant improvement", True),
        ("The solver is rate-limited on large grids.", "The solver is rate", False),
    ],
)
def test_quote_word_boundaries_and_range_signs(text: str, quote: str, kept: bool) -> None:
    assert cs._quote_in_text(text, quote) is kept


def test_citation_after_period_before_lower_case_latin_opens_next_sentence() -> None:
    tex = (
        "Memory falls. [@a] showed that speed rises.\n\n"
        "Memory falls. [@b] The next sentence.\n\n"
        "Memory falls. [@c]\n\n"
        "Memory falls. [@d] [@e] showed that speed rises.\n\n"
        "Memory falls. [@f] and [@g] showed that speed rises.\n"
    )
    pairs = cs.citing_pairs([("papers/W0001/sections/a.tex", tex)], "papers/W0001", {})
    assert [(p.citekey, p.sentence) for p in pairs] == [
        ("a", "[@a] showed that speed rises."),
        ("b", "Memory falls. [@b]"),
        ("c", "Memory falls. [@c]"),
        ("d", "Memory falls. [@d]"),
        ("e", "[@e] showed that speed rises."),
        ("f", "[@f] and [@g] showed that speed rises."),
        ("g", "[@f] and [@g] showed that speed rises."),
    ]
    assert pairs[0].context == "Memory falls."
    assert pairs[1].context == "The next sentence."


def test_plan_reuses_report_items_when_cache_is_missing(workspace: Workspace) -> None:
    import shutil

    svc = PaperService(workspace)
    paper = svc.create(title="Transfer Paper", authors=[{"name": "Ada Lovelace"}])
    _add_entry(workspace, "k1", abstract="Alpha method reduces error by 20 percent on benchmark data.")
    _add_entry(workspace, "k2", abstract="Beta method improves convergence speed.")
    sec = svc.paper_dir(paper) / "sections" / "introduction.tex"
    sec.write_text(
        "\\section{Introduction}\nAlpha method reduces error [@k1]. Beta method converges faster [@k2].\n",
        encoding="utf-8",
    )
    prompt_ref = PromptRegistry().get(cs.PROMPT_ID).ref
    first = cs.plan_support(svc, paper.id, prompt_ref)
    assert first.estimate["calls"] == 2
    by_ck = {item.citekey: item for item in first.items}
    # Write a report where k1 has a real verdict and k2 failed with model_error (not checked)
    k1_item = by_ck["k1"].model_copy(
        update={
            "verdict": "supported",
            "basis": "abstract",
            "quote": "Alpha method reduces error by 20 percent on benchmark data.",
            "explanation": "Matches the abstract.",
            "model": "demo:qwen-demo-1",
        }
    )
    k2_item = by_ck["k2"].model_copy(
        update={
            "verdict": "cannot_check",
            "basis": "abstract",
            "reason": "model_error",
            "model": "demo:qwen-demo-1",
        }
    )
    report = cs.build_report(paper.id, [k1_item, k2_item], job_id="J0001", prompt_ref=prompt_ref, calls=2)
    cs.write_report_files(svc, paper, report, "en")

    # Delete the local cache completely (as happens when moving a project to another computer)
    shutil.rmtree(workspace.paths.cache_dir / cs.CITE_SUPPORT_DIR, ignore_errors=True)
    reused = cs.plan_support(svc, paper.id, prompt_ref)
    assert reused.estimate["calls"] == 1 and reused.estimate["cached"] == 1
    reused_by_ck = {item.citekey: item for item in reused.items}
    assert reused_by_ck["k1"].verdict == "supported" and reused_by_ck["k1"].cached is True
    assert reused_by_ck["k2"].key in reused.open_keys

    # When every pair has a real verdict in report.json and cache is gone: 0 calls
    k2_ok = by_ck["k2"].model_copy(
        update={
            "verdict": "not_found",
            "basis": "abstract",
            "explanation": "Not stated in the abstract.",
            "weak_reason": "abstract_only",
            "model": "demo:qwen-demo-1",
        }
    )
    report_all = cs.build_report(paper.id, [k1_item, k2_ok], job_id="J0002", prompt_ref=prompt_ref, calls=2)
    cs.write_report_files(svc, paper, report_all, "en")
    zero = cs.plan_support(svc, paper.id, prompt_ref)
    assert zero.estimate["calls"] == 0 and zero.estimate["cached"] == 2

    # --refresh ignores the report and plans all calls again
    refreshed = cs.plan_support(svc, paper.id, prompt_ref, refresh=True)
    assert refreshed.estimate["calls"] == 2 and refreshed.estimate["cached"] == 0

