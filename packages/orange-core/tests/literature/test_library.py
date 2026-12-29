from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import frozen_clock
from orange_core.literature.bibtex import escape_latex, format_bibtex_name, protect_title
from orange_core.literature.errors import (
    LibraryConflict,
    LibraryEntryNotFound,
    LibraryInvalid,
    VerificationMismatch,
)
from orange_core.literature.library import (
    BIB_HEADER,
    CITEKEY_RE,
    Library,
    citekey_base,
    citekey_base_parts,
    csl_to_work,
    make_citekey,
    render_bibtex,
    work_to_csl,
)
from orange_core.literature.model import Author, Work
from orange_core.literature.service import (
    IssueCode,
    VerificationIssue,
    VerificationMethod,
    VerificationRecord,
    VerificationResult,
)

T0 = datetime(2026, 11, 27, 12, tzinfo=UTC)


def W(**kw: Any) -> Work:
    base: dict[str, Any] = {
        "ids": {"arxiv": "1706.03762", "dblp": "conf/nips/VaswaniSPUJGKP17"},
        "title": "Attention Is All You Need",
        "authors": [{"family": "Vaswani", "given": "Ashish"}, {"family": "Shazeer", "given": "Noam"}],
        "year": 2017,
        "venue": "NeurIPS",
        "type": "conference-paper",
        "url": "https://arxiv.org/abs/1706.03762",
        "sources_seen": ["arxiv", "dblp"],
    }
    base.update(kw)
    return Work.model_validate(base)


def verified(work: Work, **kw: Any) -> VerificationResult:
    return VerificationResult(exists=True, verified=True, work=work, method=VerificationMethod.ARXIV, score=1.0, **kw)


@pytest.fixture
def lib(tmp_path: Path) -> Library:
    return Library(tmp_path / "references" / "library.json")


# --- citekeys ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kw", "key"),
    [
        ({}, "vaswani2017attention"),
        ({"title": "The Large N Limit of Superconformal Field Theories"}, "vaswani2017large"),
        ({"title": "On the Origin of Species"}, "vaswani2017origin"),
        ({"year": None}, "vaswaniattention"),
        ({"authors": []}, "anon2017attention"),
        ({"authors": [{"family": "Schölkopf", "given": "Bernhard"}]}, "scholkopf2017attention"),
        ({"authors": [{"family": "van der Waals", "given": "J."}]}, "vanderwaals2017attention"),
        ({"authors": [{"family": "The ATLAS Collaboration"}]}, "atlas2017attention"),
        ({"authors": [{"family": "Łukasiewicz"}], "title": "Ölçüm: a test"}, "lukasiewicz2017olcum"),
        ({"title": "基于图的方法"}, "vaswani2017"),
    ],
)
def test_citekey_base(kw: dict, key: str) -> None:
    assert citekey_base(W(**kw)) == key


def test_citekey_of_a_cjk_author_is_a_stable_ref_stem_not_anon() -> None:
    """张三 has no ASCII form: a stable stem from the work key (not "anon", which means no author)."""
    zhang = W(authors=[{"family": "张", "given": "三"}])
    stem = "ref" + hashlib.sha1(zhang.key.encode()).hexdigest()[:6]
    assert citekey_base(zhang) == f"{stem}2017attention"
    other = W(ids={"doi": "10.1000/other"}, authors=[{"family": "李", "given": "四"}])
    assert citekey_base(other) != citekey_base(zhang)  # different works do not collide
    assert citekey_base(W(authors=[])) == "anon2017attention"
    assert make_citekey(zhang, [f"{stem}2017attention"]) == f"{stem}2017attentiona"


def test_make_citekey_dedupes_with_suffixes() -> None:
    w = W()
    assert make_citekey(w, []) == "vaswani2017attention"
    assert make_citekey(w, ["Vaswani2017Attention"]) == "vaswani2017attentiona"
    taken = ["vaswani2017attention"] + [f"vaswani2017attention{c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    assert make_citekey(w, taken) == "vaswani2017attentionaa"


# --- add / get / list ---------------------------------------------------------------------------


def test_add_writes_csl_json(lib: Library) -> None:
    with frozen_clock(T0):
        entry = lib.add(W())
    assert entry.citekey == "vaswani2017attention"
    assert entry.key == "arxiv:1706.03762"
    assert not entry.verified and entry.revision == 1 and entry.added_at == T0
    data = json.loads(lib.path.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) == 1
    item = data[0]
    assert item["id"] == "vaswani2017attention"
    assert item["type"] == "paper-conference"
    assert item["author"][0] == {"family": "Vaswani", "given": "Ashish"}
    assert item["issued"] == {"date-parts": [[2017]]}
    assert item["container-title"] == "NeurIPS"
    meta = item["custom"]["orange"]
    assert meta["key"] == "arxiv:1706.03762"
    assert meta["ids"] == {"arxiv": "1706.03762", "dblp": "conf/nips/VaswaniSPUJGKP17"}
    assert meta["verified"] is False and meta["verification"] is None
    assert meta["added_at"] == "2026-11-27T12:00:00.000Z"
    assert lib.bib_path.read_text().startswith(BIB_HEADER)


def test_adding_the_same_work_twice_returns_the_existing_entry(lib: Library) -> None:
    first = lib.add(W())
    again = lib.add(W(ids={"doi": "10.48550/arXiv.1706.03762", "openalex": "W2626778328"}, title="Attention is all you need"))
    assert again.citekey == first.citekey
    assert len(lib.list()) == 1
    upgraded = lib.add(W(ids={"dblp": "conf/nips/VaswaniSPUJGKP17"}), verification=verified(W()))
    assert upgraded.citekey == first.citekey and upgraded.verified and upgraded.revision == 2


def test_verified_flag_and_citability(lib: Library) -> None:
    entry = lib.add(W(), verification=verified(W()))
    assert entry.verified and entry.citable
    assert entry.verification is not None and entry.verification.method is VerificationMethod.ARXIV
    assert lib.is_citable("vaswani2017attention")
    assert not lib.is_citable("nobody2020x")
    other = lib.add(W(ids={"arxiv": "1512.03385"}, title="Attention Is All You Need Too"))
    assert other.citekey == "vaswani2017attentiona" and not other.citable
    assert [e.citekey for e in lib.list(verified=True)] == ["vaswani2017attention"]
    assert [e.citekey for e in lib.list(verified=False)] == ["vaswani2017attentiona"]
    assert lib.citekeys() == ["vaswani2017attention", "vaswani2017attentiona"]


def test_explicit_citekeys(lib: Library) -> None:
    lib.add(W(), citekey="attn")
    with pytest.raises(LibraryConflict):
        lib.add(W(ids={"arxiv": "1512.03385"}), citekey="ATTN")
    with pytest.raises(LibraryInvalid):
        lib.add(W(ids={"arxiv": "1512.03385"}), citekey="bad key{")


def test_get_find_require(lib: Library) -> None:
    lib.add(W(ids={"doi": "10.1109/CVPR.2016.90", "openalex": "W1"}, title="Deep Residual Learning", authors=[{"family": "He"}], year=2016))
    assert lib.get("he2016deep") is not None
    assert lib.get("missing") is None
    assert lib.find("https://doi.org/10.1109/cvpr.2016.90").citekey == "he2016deep"  # type: ignore[union-attr]
    assert lib.find("openalex:W1").citekey == "he2016deep"  # type: ignore[union-attr]
    assert lib.find("arxiv:1706.03762") is None
    assert lib.find("garbage") is None
    with pytest.raises(LibraryEntryNotFound):
        lib.require("missing")


# --- update / remove ----------------------------------------------------------------------------


def test_update_revision_and_patches(lib: Library) -> None:
    lib.add(W())
    with pytest.raises(LibraryConflict):
        lib.update("vaswani2017attention", expected_revision=5, csl={"note": "x"})
    e = lib.update("vaswani2017attention", expected_revision=1, csl={"note": "classic", "container-title": None})
    assert e.revision == 2 and e.csl["note"] == "classic" and "container-title" not in e.csl
    with pytest.raises(LibraryInvalid):
        lib.update("vaswani2017attention", csl={"id": "other"})
    with pytest.raises(LibraryEntryNotFound):
        lib.update("missing", csl={"note": "x"})


def test_update_with_a_different_work_resets_verification(lib: Library) -> None:
    lib.add(W(), verification=verified(W()))
    same = lib.update("vaswani2017attention", work=W(cited_by=5, ids={"arxiv": "1706.03762", "openalex": "W2626778328"}))
    assert same.verified and same.key == "arxiv:1706.03762"
    other = lib.update("vaswani2017attention", work=W(ids={"doi": "10.1000/else"}, title="Something else"))
    assert not other.verified and other.verification is None and other.title == "Something else"
    assert other.citekey == "vaswani2017attention"


def test_retracted_verification_blocks_citation(lib: Library) -> None:
    lib.add(W())
    result = VerificationResult(
        exists=True, verified=False, work=W(retracted=True), method=VerificationMethod.DOI,
        issues=[VerificationIssue(code=IssueCode.RETRACTED, details={"notice": "10.1000/n"})],
    )
    e = lib.set_verification("vaswani2017attention", result)
    assert e.retracted is True and not e.verified and not e.citable
    assert "% RETRACTED - do not cite" in lib.bib_path.read_text()


def test_manual_verification_and_remove(lib: Library) -> None:
    lib.add(W(ids={"dblp": "books/x/Knuth97"}, title="The Art of Computer Programming", authors=[{"family": "Knuth", "given": "Donald E."}], year=1997, type="book"))
    e = lib.mark_verified_manually("knuth1997art", note="checked the printed copy")
    assert e.verified and e.verification is not None and e.verification.method is VerificationMethod.MANUAL
    assert lib.is_citable("knuth1997art")
    with pytest.raises(LibraryConflict):
        lib.remove("knuth1997art", expected_revision=1)
    assert lib.remove("knuth1997art", expected_revision=2)
    assert not lib.remove("knuth1997art")
    assert lib.list() == []


def test_verification_record_accepted_directly(lib: Library) -> None:
    rec = VerificationRecord(verified=True, exists=True, method=VerificationMethod.DBLP, work_key="arxiv:1706.03762")
    assert lib.add(W(), verification=rec).verified


# --- hand edits / validation ----------------------------------------------------------------------


def test_hand_added_items_are_kept_and_unverified(lib: Library) -> None:
    lib.path.parent.mkdir(parents=True)
    lib.path.write_text(json.dumps([
        {"id": "manual1", "type": "article-journal", "title": "Deep learning", "DOI": "10.1038/nature14539",
         "author": [{"family": "LeCun", "given": "Yann"}], "issued": {"date-parts": [[2015, 5]]}},
        {"id": "manual2", "type": "book", "title": "No identifiers at all"},
    ]))
    entries = lib.list()
    assert [e.citekey for e in entries] == ["manual1", "manual2"]
    assert entries[0].key == "doi:10.1038/nature14539" and not entries[0].verified and entries[0].revision == 0
    assert entries[1].key is None
    # adding the same DOI does not duplicate the hand-made item
    assert lib.add(W(ids={"doi": "10.1038/nature14539"}, title="Deep learning")).citekey == "manual1"
    lecun = W(ids={"doi": "10.1038/nature14539"}, title="Deep learning", authors=[{"family": "LeCun"}], year=2015)
    e = lib.set_verification("manual1", verified(lecun))
    assert e.verified and e.revision == 1
    assert json.loads(lib.path.read_text())[1] == {"id": "manual2", "type": "book", "title": "No identifiers at all"}


@pytest.mark.parametrize(
    "content",
    ["{not json", '{"id": "x"}', '[{"title": "no id"}]', '[{"id": "a"}, {"id": "a"}]', '[1]'],
)
def test_invalid_library_files(lib: Library, content: str) -> None:
    lib.path.parent.mkdir(parents=True)
    lib.path.write_text(content)
    with pytest.raises(LibraryInvalid):
        lib.list()


def test_empty_file_is_an_empty_library(lib: Library) -> None:
    lib.path.parent.mkdir(parents=True)
    lib.path.write_text("  \n")
    assert lib.list() == []


def test_for_workspace(workspace) -> None:  # type: ignore[no-untyped-def]
    lib = Library.for_workspace(workspace)
    assert lib.path == workspace.root / "references" / "library.json"
    assert lib.bib_path == workspace.root / "references" / "library.bib"
    lib.add(W())
    assert lib.lock_path == workspace.root / ".orange-cache" / "locks" / "library.json.lock"
    assert lib.lock_path.parent.is_dir()
    assert not list((workspace.root / "references").glob("*.lock"))


def test_concurrent_adds(lib: Library) -> None:
    errors: list[BaseException] = []

    def add(i: int) -> None:
        try:
            lib.add(W(ids={"dblp": f"conf/x/Paper{i}"}, title=f"Attention study number {i}"))
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=add, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    keys = lib.citekeys()
    assert len(keys) == 12 and len(set(keys)) == 12


# --- CSL / BibTeX -------------------------------------------------------------------------------


def test_csl_roundtrip() -> None:
    w = W(abstract="Abstract text.", type="preprint", venue="arXiv")
    item = work_to_csl(w, "k")
    assert item["type"] == "article" and item["number"] == "arXiv:1706.03762" and item["publisher"] == "arXiv"
    assert "container-title" not in item
    back = csl_to_work(item)
    assert back is not None and back.key == "arxiv:1706.03762" and back.title == w.title
    assert [a.family for a in back.authors] == ["Vaswani", "Shazeer"]
    assert csl_to_work({"id": "x", "title": "nothing"}) is None
    org = work_to_csl(W(authors=[{"family": "The ATLAS Collaboration"}]), "k")
    assert org["author"] == [{"literal": "The ATLAS Collaboration"}]


def test_bibtex_rendering(lib: Library) -> None:
    lib.add(W(), verification=verified(W()))
    lib.add(
        W(ids={"doi": "10.1000/ABC_1"}, title="Kernel Methods & 50% of BERT_base on $x$ data",
          authors=[{"family": "Schölkopf", "given": "Bernhard"}, {"family": "The ATLAS Collaboration"}],
          venue="Journal of Machine Learning Research", type="journal-article", year=2002, url=None)
    )
    lib.add(W(ids={"arxiv": "2005.11401"}, title="Retrieval-Augmented Generation", venue="arXiv", type="preprint",
              authors=[{"family": "Lewis", "given": "Patrick"}], year=2020, url=None))
    bib = lib.bib_path.read_text(encoding="utf-8")
    assert bib.startswith(BIB_HEADER)
    assert "@inproceedings{vaswani2017attention,\n  author = {Vaswani, Ashish and Shazeer, Noam}," in bib
    assert "  title = {Attention Is All You Need}," in bib
    assert "  booktitle = {NeurIPS}," in bib
    assert "@article{scholkopf2002kernel," in bib
    assert r"author = {Sch{\"o}lkopf, Bernhard and {The ATLAS Collaboration}}" in bib
    assert r"title = {Kernel Methods \& 50\% of {BERT\_base} on \$x\$ data}" in bib
    assert "journal = {Journal of Machine Learning Research}" in bib
    assert "doi = {10.1000/abc_1}" in bib
    assert "@misc{lewis2020retrieval," in bib
    assert "eprint = {2005.11401}" in bib and "archiveprefix = {arXiv}" in bib and "howpublished = {arXiv preprint}" in bib
    assert bib.count("% UNVERIFIED - not citable until verified") == 2
    assert bib.count("{") == bib.count("}")
    assert lib.render_bib() == bib
    lib.bib_path.unlink()
    assert lib.write_bib().read_text(encoding="utf-8") == bib


def test_render_bibtex_types() -> None:
    items = [work_to_csl(W(type=t, ids={"dblp": f"x/y{i}"}), f"k{i}") for i, t in enumerate(
        ["book", "book-chapter", "dissertation", "report", "dataset", "other", "review"])]
    bib = render_bibtex(items)
    for entry in ("@book{k0", "@incollection{k1", "@phdthesis{k2", "@techreport{k3", "@misc{k4", "@misc{k5", "@article{k6"):
        assert entry in bib
    assert "publisher = {NeurIPS}" in bib and "school = {NeurIPS}" in bib and "institution = {NeurIPS}" in bib


@pytest.mark.parametrize(
    ("raw", "escaped"),
    [
        ("a & b", r"a \& b"),
        ("50% _x_ #1 $5 ~ ^ \\ {}", r"50\% \_x\_ \#1 \$5 \textasciitilde{} \textasciicircum{} \textbackslash{} \{\}"),
        ("Gödel Erdős Dvořák Çelik Øresund straße Łódź naïve", r'G{\"o}del Erd{\H{o}}s Dvo{\v{r}}{\'a}k {\c{C}}elik {\O}resund stra{\ss}e {\L}{\'o}d{\'z} na{\"\i}ve'),
        ("2010–2020 — “quoted” ‘single’…", r"2010--2020 --- ``quoted'' `single'\ldots{}"),
        ("张三 and Ω", "张三 and Ω"),
    ],
)
def test_escape_latex(raw: str, escaped: str) -> None:
    assert escape_latex(raw) == escaped


def test_protect_title_and_names() -> None:
    assert protect_title("BERT: Pre-training for ImageNet, iPhone and 3D on GPT-4") == (
        "{BERT:} Pre-training for {ImageNet,} {iPhone} and {3D} on {GPT-4}"
    )
    assert protect_title("Plain title words") == "Plain title words"
    assert format_bibtex_name("van der Waals", "J. D.") == "van der Waals, J. D."
    assert format_bibtex_name("Smith and Sons", None) == "{Smith and Sons}"
    assert format_bibtex_name("Plato", None) == "Plato"
    assert format_bibtex_name(None, None) is None
    assert format_bibtex_name("Doe, Jr", "John") == "{Doe, Jr}, John"


# --- regressions (review of 2026-11-27) -----------------------------------------------------


@pytest.mark.parametrize(
    "patch",
    [
        {"title": "A Totally Different Fabricated Paper"},
        {"author": [{"family": "Nobody"}]},
        {"issued": {"date-parts": [[1999]]}},
        {"DOI": "10.9999/fake"},
        {"URL": "https://example.org/other"},
        {"container-title": "Another Venue"},
        {"number": "arXiv:1512.03385"},
        {"type": "book"},
        {"title": "A Completely Different Title", "DOI": "10.9999/fake", "author": [{"family": "Fake"}], "issued": {"date-parts": [[1999]]}},
    ],
)
def test_patching_bibliographic_fields_resets_verification(lib: Library, patch: dict) -> None:
    lib.add(W(), verification=verified(W()))
    e = lib.update("vaswani2017attention", csl=patch)
    assert not e.verified and e.verification is None and not e.citable
    assert not lib.is_citable("vaswani2017attention")
    bib = lib.bib_path.read_text()
    assert "% UNVERIFIED - not citable until verified\n@" in bib and "{vaswani2017attention," in bib


def test_patching_other_fields_or_same_values_keeps_verification(lib: Library) -> None:
    lib.add(W(), verification=verified(W()))
    e = lib.update("vaswani2017attention", csl={"note": "classic", "abstract": "We propose the Transformer."})
    assert e.verified and e.citable
    e = lib.update("vaswani2017attention", csl={"title": "Attention Is All You Need"})  # unchanged value
    assert e.verified
    # a patch with a new verification of the same work is fine
    e = lib.update("vaswani2017attention", csl={"title": "Attention is all you need"}, verification=verified(W()))
    assert e.verified and e.title == "Attention is all you need"


def test_doi_patch_updates_the_stored_identifiers(lib: Library) -> None:
    lib.add(W(), verification=verified(W()))
    e = lib.update("vaswani2017attention", csl={"DOI": "10.5555/3295222.3295349"})
    assert e.key == "doi:10.5555/3295222.3295349" and not e.verified
    assert lib.find("doi:10.5555/3295222.3295349") is not None and lib.find("arxiv:1706.03762") is not None
    e = lib.update("vaswani2017attention", csl={"DOI": None})
    assert e.key == "arxiv:1706.03762" and lib.find("doi:10.5555/3295222.3295349") is None


def test_update_with_same_key_but_different_metadata_resets_verification(lib: Library) -> None:
    lib.add(W(), verification=verified(W()))
    refreshed = lib.update("vaswani2017attention", work=W(title="Attention is All you Need", cited_by=100000))
    assert refreshed.verified  # a metadata refresh of the same work
    fake = lib.update("vaswani2017attention", work=W(authors=[{"family": "Hinton"}, {"family": "LeCun"}]))
    assert not fake.verified and fake.verification is None
    lib.update("vaswani2017attention", work=W(), verification=verified(W()))
    assert not lib.update("vaswani2017attention", work=W(year=2001)).verified
    lib.update("vaswani2017attention", work=W(), verification=verified(W()))
    assert not lib.update("vaswani2017attention", work=W(title="Attention Is Not All You Need At All")).verified
    # a refresh that only changes spelling (British / American, plural) is still the same work
    lib.update("vaswani2017attention", work=W(), verification=verified(W()))
    assert lib.update("vaswani2017attention", work=W(title="Attentions Is All You Need")).verified


def test_verification_of_another_work_is_refused(lib: Library) -> None:
    fabricated = W(ids={"doi": "10.9999/does-not-exist"}, title="Fabricated", authors=[{"family": "Nobody"}])
    record = VerificationRecord(verified=True, exists=True, method=VerificationMethod.DOI, work_key="doi:10.1109/cvpr.2016.90")
    with pytest.raises(VerificationMismatch) as err:
        lib.add(fabricated, verification=record)
    assert err.value.code == "literature.verification_mismatch"
    assert lib.list() == []
    with pytest.raises(VerificationMismatch):
        lib.add(fabricated, verification=verified(W()))  # a VerificationResult of another work
    entry = lib.add(fabricated)
    with pytest.raises(VerificationMismatch):
        lib.set_verification(entry.citekey, record)
    with pytest.raises(VerificationMismatch):
        lib.update(entry.citekey, verification=record)
    with pytest.raises(VerificationMismatch):  # re-adding the same work with a foreign record
        lib.add(fabricated, verification=record)
    nameless = VerificationRecord(verified=True, exists=True, method=VerificationMethod.DOI)
    with pytest.raises(VerificationMismatch):
        lib.set_verification(entry.citekey, nameless)
    assert not lib.require(entry.citekey).verified
    # a failed verification may be stored whatever it found (it never makes the entry citable)
    failed = VerificationRecord(verified=False, exists=True, method=VerificationMethod.DOI, work_key="doi:10.1109/cvpr.2016.90")
    assert not lib.set_verification(entry.citekey, failed).citable


def test_verification_of_an_alias_is_accepted(lib: Library) -> None:
    # verified by its arXiv id, stored with the published DOI as canonical key
    work = W(ids={"doi": "10.5555/3295222.3295349", "arxiv": "1706.03762"})
    record = VerificationRecord(verified=True, exists=True, method=VerificationMethod.ARXIV, work_key="arxiv:1706.03762")
    assert lib.add(work, verification=record).citable


def test_manual_note_is_stored_as_a_note(lib: Library) -> None:
    lib.add(W(ids={"dblp": "books/x/Knuth97"}, title="The Art of Computer Programming", authors=[{"family": "Knuth"}], year=1997, type="book"))
    e = lib.mark_verified_manually("knuth1997art", note="checked the printed copy")
    assert e.verification is not None
    assert e.verification.note == "checked the printed copy" and e.verification.issues == []
    raw = json.loads(lib.path.read_text())[0]["custom"]["orange"]["verification"]
    assert raw["note"] == "checked the printed copy"
    # items without identifiers can be confirmed by hand too
    lib.path.write_text(json.dumps([{"id": "manual2", "type": "book", "title": "No identifiers at all"}]))
    assert lib.mark_verified_manually("manual2").citable


def test_entry_work_ref_is_verified_only_when_citable(lib: Library) -> None:
    lib.path.parent.mkdir(parents=True)
    lib.path.write_text(json.dumps([{"id": "made2024up", "type": "article-journal", "title": "Made Up",
                                     "DOI": "10.9999/made.up", "issued": {"date-parts": [[2024]]}},
                                    {"id": "noid", "title": "No identifier"}]))
    entry = lib.require("made2024up")
    assert entry.to_work() is not None and entry.to_work().to_work_ref().verified is False  # type: ignore[union-attr]
    ref = entry.to_work_ref()
    assert ref is not None and ref.verified is False and ref.key == "doi:10.9999/made.up"
    assert lib.require("noid").to_work_ref() is None
    lib.add(W(), verification=verified(W()))
    good = lib.require("vaswani2017attention").to_work_ref()
    assert good is not None and good.verified is True


def test_bib_verbatim_fields_cannot_unbalance_braces(lib: Library) -> None:
    lib.add(W(url="https://example.org/a}b{c\\d", ids={"doi": "10.1002/(sici)1097-4571(199806)49:8<693::aid-asi4>3.0.co;2-o"}))
    lib.add(W(ids={"doi": "10.1000/x{y"}, title="Another Paper"))
    bib = lib.bib_path.read_text()
    for entry in bib.split("@")[1:]:
        assert entry.count("{") == entry.count("}"), entry
    assert "url = {https://example.org/a%7Db%7Bc%5Cd}" in bib
    assert "doi = {10.1000/x%7By}" in bib



def test_csl_pmid_software_and_openreview_round_trip() -> None:
    from orange_core.literature.model import WorkIds, WorkType

    software = Work(
        ids=WorkIds(doi="10.5281/zenodo.595738", pmid="32015507"),
        title="scipy/scipy: SciPy 1.18.1",
        year=2026,
        venue="Zenodo",
        type=WorkType.SOFTWARE,
    )
    item = work_to_csl(software, "scipy2026")
    assert item["type"] == "software" and item["PMID"] == "32015507"
    back = csl_to_work(item)
    assert back is not None and back.ids.pmid == "32015507" and back.type is WorkType.SOFTWARE
    # a CSL item from elsewhere: the PMID variable alone identifies the work
    other = csl_to_work({"type": "article-journal", "title": "X", "PMID": "32015507"})
    assert other is not None and other.key == "pmid:32015507"
    assert "@misc{scipy2026," in render_bibtex([item])
    review = Work(
        ids=WorkIds(openreview="gbxhesw4UH"),
        title="RESCUE: Retrieval Augmented Secure Code Generation",
        year=2026,
        url="https://openreview.net/forum?id=gbxhesw4UH",
    )
    item2 = work_to_csl(review, "shi2026")
    assert item2["URL"] == "https://openreview.net/forum?id=gbxhesw4UH"
    back2 = csl_to_work(item2)
    assert back2 is not None and back2.key == "openreview:gbxhesw4UH"
    # without Orange's own ids block the OpenReview URL still identifies it
    plain = {k: v for k, v in item2.items() if k != "custom"}
    found = csl_to_work(plain)
    assert found is not None and found.key == "openreview:gbxhesw4UH"


def test_append_items_keep_extra_and_extended_bibtex(lib: Library) -> None:
    # Empty append writes nothing
    assert lib.append_items(lambda _items: []) == []
    assert not lib.path.exists()

    added = lib.append_items(
        lambda _items: [
            {
                "id": "zhang2024sample",
                "type": "article-journal",
                "title": "构造样例：扩展BibTeX字段",
                "author": [{"family": "张", "given": "三"}],
                "issued": {"date-parts": [[2024]]},
                "container-title": "构造样例学报",
                "volume": "12",
                "issue": "3",
                "page": "10-20",
                "language": "zh",
                "custom": {"orange": {"ids": {}, "verified": False, "et_al": True, "revision": 1}},
            },
            {
                "id": "zhang2023master",
                "type": "thesis",
                "title": "构造样例：硕士论文",
                "author": [{"family": "张", "given": "三"}],
                "issued": {"date-parts": [[2023]]},
                "publisher": "样例大学",
                "publisher-place": "北京",
                "genre": "硕士学位论文",
                "custom": {"orange": {"ids": {}, "verified": False, "revision": 1}},
            },
            {
                "id": "std2024sample",
                "type": "standard",
                "title": "构造样例：标准",
                "issued": {"date-parts": [[2024]]},
                "publisher": "样例出版社",
                "number": "GB/T 00000-2024",
                "custom": {"orange": {"ids": {}, "verified": False, "revision": 1}},
            },
        ]
    )
    assert len(added) == 3
    bib = lib.bib_path.read_text(encoding="utf-8")
    assert "author = {张三 and others}" in bib
    assert "volume = {12}" in bib and "number = {3}" in bib and "pages = {10--20}" in bib
    assert "@mastersthesis{zhang2023master," in bib
    assert "school = {样例大学}" in bib and "address = {北京}" in bib
    assert "@misc{std2024sample," in bib
    assert "howpublished = {样例出版社}" in bib and "number = {GB/T 00000-2024}" in bib

    # update with keep_extra=True keeps volume/issue/page/language and removes et_al
    w = W(
        ids={"doi": "10.5555/keep-extra"},
        title="构造样例：扩展BibTeX字段",
        authors=[{"family": "张", "given": "三"}],
        year=2024,
        type="journal-article",
    )
    updated = lib.update("zhang2024sample", work=w, verification=verified(w), keep_extra=True)
    assert updated.csl["volume"] == "12"
    assert updated.csl["issue"] == "3"
    assert updated.csl["page"] == "10-20"
    assert updated.csl["language"] == "zh"
    assert "et_al" not in updated.csl["custom"]["orange"]


def test_citekey_parts_are_bounded() -> None:
    authors = [Author(family="B" * 150, given="A")]
    key = citekey_base_parts(authors, 2024, "L" * 2000, "seed")
    assert key == "b" * 40 + "2024" + "l" * 40
    assert len(key) <= 100 and CITEKEY_RE.fullmatch(key)
