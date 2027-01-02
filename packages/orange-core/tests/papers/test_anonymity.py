"""Author names left out of the PDF, and whether the paper still shows who the authors are
(``orange_core.papers.anonymity``, docs/dev/WRITING.md §6c). The gates and their acceptance are in
``test_paper_format.py``, the title blocks of official templates in ``test_template_trial.py``."""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
from collections.abc import Callable
from typing import Any

import pytest
from orange_core.literature import Library
from orange_core.literature.model import Author
from orange_core.papers import PaperService
from orange_core.papers.anonymity import Names, Person, SourceText, _Text, whole_names
from orange_core.papers.build import BuildResult
from orange_core.papers.figures import write_provenance
from orange_core.papers.model import NAME_PLACES_KEPT, PaperAuthor
from orange_core.paths import home_paths
from orange_core.resources import content_root
from orange_core.workspace import Workspace
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
)

from .conftest import record, work

needs_tex = pytest.mark.needs_tex

PEOPLE = ["Ada Lovelace", "Jörg Müller", "高峰", "欧阳修远"]


def _found(source: str, people: list[str | PaperAuthor]) -> list[tuple[str, bool]]:
    """The authors named in this LaTeX source (their place in the list) and whether that is sure."""
    authors = [PaperAuthor(name=p) if isinstance(p, str) else p for p in people]
    text = SourceText(source)
    return sorted((f"{hit.kind}{hit.author}", hit.sure) for n, a in enumerate(authors, 1) for hit in Person(n, a).hits(text.text))


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("We, Ada~Lovelace, show", [1]),
        ('J\\"org M\\"uller proposed', [2]),
        ("Ada \\textsc{Lovelace}", [1]),
        ("{\\bf Ada} Lovelace", [1]),
        ("Ada\\ Lovelace", [1]),
        ("Ada % c\nLovelace", [1]),
        ("As Ada\nLovelace said", [1]),
        ('\\emph{J\\"org} M\\"{u}ller', [2]),
        ("Lovelace, A. wrote", [1]),
        ("A.~Lovelace", [1]),
        ("\\verb|Ada Lovelace|", [1]),
        ("ADA LOVELACE", [1]),
        ("作者高峰与欧阳修远", [3, 4]),
        ("高峰、李雷", [3]),
        ("由欧阳修远完成", [4]),
        ("A.\\,Lovelace", [1]),
        ("Ada Love\\-lace", [1]),
        ("Ada\\\\Lovelace", [1]),
        ("Lovelace Ada", [1]),
        ("\\begin{tabular}{@{}lp{2cm}}Ada Lovelace & x", [1]),
        ("\\begin{theorem}[Ada Lovelace]", [1]),
        # not printed, or not the name
        ("% Ada Lovelace", []),
        ("\\label{sec:Ada Lovelace} \\ref{x}", []),
        ("in Lovelace Hall", []),
        ("Adam Lovelaceson", []),
        ("\\citep{lovelace2024ada}", []),
    ],
)
def test_the_spellings_of_a_name_in_latex_source(source: str, found: list[int]) -> None:
    assert _found(source, PEOPLE) == [(f"name{n}", True) for n in found]


def test_a_chinese_name_that_is_also_a_word_is_a_question() -> None:
    assert _found("在高峰流量下", PEOPLE) == [("name3", False)]
    assert _found("峰 值 高", PEOPLE) == []
    (alone, inside, longer) = (hit for text in ("。高峰 (3)", "在高峰流量下", "由欧阳修远") for p in [PaperAuthor(name=n) for n in PEOPLE[2:]] for hit in Person(1, p).hits(text))
    assert [(h.sure, h.word) for h in (alone, inside, longer)] == [(True, True), (False, True), (True, False)]


@pytest.mark.parametrize(
    ("name", "text", "found"),
    [
        ("Ludwig van der Berg", "L. van der Berg showed", True),
        ("van der Berg, Ludwig", "Ludwig van der Berg showed", True),
        ("Ludwig van der Berg", "Berg, Ludwig van der showed", True),  # as reference styles write it
        ("Ludwig van der Berg", "by Berg, L. van der.", True),
        ("Ludwig van der Berg", "by F. Berg, L. van der Molen", False),
        ("Ludwig van der Berg", "Ludwig Berg and L. Berg", False),  # a stated limit
        # more than a name in the entry
        ("Xiaofeng Lin, Example University", "the thesis of Xiaofeng Lin", True),
        ("Xiaofeng Lin, Example University", "see Lin et al.", False),
        ("林晓峰，某某大学", "这是林晓峰的学位论文", True),
        ("Xiaofeng Lin and Ada Lovelace", "as A. Lovelace showed", True),
        ("Jean-Pierre Serre", "J.-P. Serre showed", True),
        ("Robert King Jr.", "R. King showed", True),
        # suffixes, titles, degrees and marks are no part of the name
        *((name, "Robert King showed", True) for name in (
            "Robert King, Jr.", "King, Robert, Jr.", "King Jr., Robert", "Robert King, III", "Robert King, MD, PhD", "Dr. Robert King",
            "Prof. Dr. Robert King", "Robert King*", "Robert King †", "Robert King (MIT)",
        )),
        ("Hossain, Md", "Md Hossain showed", True),  # a given name there
        ("李伟（通讯作者）", "作者：李伟，清华大学", True),
        # the same name, written in another way
        ("Ada Lovelace", "Ada B. Lovelace showed", True),
        ("J. Robert Oppenheimer", "Robert Oppenheimer showed", True),
        ("J. Robert Oppenheimer", "J. Oppenheimer showed", True),
        ("Øystein Ore", "Oystein Ore showed", True),
        ("Łukasz Kaiser", "L. Kaiser and Lukasz Kaiser", True),
        # the family name of one person and the initial of the next
        ("Yanhan Li", "as F. Li, Y. Wu and others", False),
        ("Yanhan Li", "so it is. Li, Y. showed", True),
        ("Augusta Ada King", "Augusta King showed", True),
        ("Augusta Ada King", "A. A. King showed", True),
        ("Li Wei (李伟)", "see 李伟 and others", True),
        ("Li Wei (李伟)", "Li Wei showed", True),
        ("Ada Lovelace", "A Lovelace function", False),  # an initial has a point
        ("Ada Lovelace", "ada.\nLovelace", False),
    ],
)
def test_the_orders_and_the_initials_of_a_name(name: str, text: str, found: bool) -> None:
    assert set(_found(text, [name])) == ({("name1", True)} if found else set())


def test_a_name_of_one_word_is_a_question_and_an_address_is_one_place() -> None:
    assert _found("Plato wrote", ["Plato"]) == [("name1", False)]
    ada = PaperAuthor(name="Ada Lovelace", email="ada.lovelace@x.org", orcid="0000-0002-1825-0097")
    assert _found("write to ada.lovelace@x.org", [ada]) == [("email1", True)]
    assert _found("ORCID 0000-0002-1825-0097", [ada]) == [("orcid1", True)]
    assert _found("write to a.lovelace@x.org", [PaperAuthor(name="Ada Lovelace", email="a.lovelace@x.org")]) == [("email1", True)]


def test_a_name_as_a_pdf_with_old_fonts_writes_it() -> None:
    text = _Text([(1, "by J¨org M¨uller and"), (2, "Ada Love-"), (2, "lace")])
    people = [Person(1, PaperAuthor(name="Jörg Müller")), Person(2, PaperAuthor(name="Ada Lovelace"))]
    assert [(hit.author, text.number(hit.start)) for person in people for hit in person.hits(text.text)] == [(1, 1), (2, 2)]


@pytest.mark.parametrize("before", ["\\section{One}\n", "Words\n\\item ", "\\begin{center}\n", "It is so. ", "As G. Boole said!\n"])
def test_an_accepted_sentence_is_the_same_wherever_it_stands(before: str) -> None:
    text = SourceText(before + "Ada Lovelace did\nit. And more.")
    (hit,) = Person(1, PaperAuthor(name="Ada Lovelace")).hits(text.text)
    assert text.sentence(hit.start, hit.end).split() == ["ada", "lovelace", "did", "it."]


@pytest.mark.parametrize(
    ("typed", "name", "email", "affiliation"),
    [
        ("Xiaofeng Lin <x.lin@example.org> (Example University)", "Xiaofeng Lin", "x.lin@example.org", "Example University"),
        ("Xiaofeng Lin (林晓峰) <x.lin@example.org>，某某大学", "Xiaofeng Lin (林晓峰)", "x.lin@example.org", "某某大学"),
        ("林晓峰（x.lin@example.org）", "林晓峰", "x.lin@example.org", None),
        ("Xiaofeng Lin (林晓峰)", "Xiaofeng Lin (林晓峰)", None, None),
        ("A. Lin <a@example.org>, B. Wu <b@example.org>", "A. Lin <a@example.org>, B. Wu <b@example.org>", None, None),  # two people
        ("A. Lin <a@example.org> and B. Wu", "A. Lin <a@example.org> and B. Wu", None, None),
        ("Jane Doe <jane@example.org> (OpenAI)", "Jane Doe", "jane@example.org", "OpenAI"),
    ],
)
def test_an_address_in_the_name_of_an_author_goes_where_it_belongs(typed: str, name: str, email: str | None, affiliation: str | None) -> None:
    author = PaperAuthor(name=typed)
    assert (author.name, author.email, author.affiliation) == (name, email, affiliation)
    if email:  # a key of its own goes first
        author = PaperAuthor(name=typed, email="own@example.org", affiliation="Own")
        assert (author.name, author.email, author.affiliation) == (name, "own@example.org", "Own")


def test_an_address_does_not_hide_a_model_among_the_authors() -> None:
    for typed in ("ChatGPT <chat@example.org>", "Ada Lovelace <ada@example.org> and ChatGPT", "Ada Lovelace <ada@example.org>, ChatGPT"):
        with pytest.raises(ValueError, match="ai_author"):
            PaperAuthor(name=typed)


def test_the_parts_of_an_entry_that_may_be_whole_names() -> None:
    for name in ("Lovelace, Ada", "Ada Lovelace", "林晓峰", "Robert Anderson", "van der Berg, Ludwig"):
        assert whole_names(name) == []
    assert whole_names("Ada Lovelace, Example University; 林晓峰") == ["Ada Lovelace", "Example University", "林晓峰"]


def test_the_setting_goes_before_the_venue() -> None:
    assert [Names(s, blind).omit for s in ("auto", "print", "omit") for blind in (False, True)] == [
        False, True, False, False, True, True,
    ]  # fmt: skip


# --- with TeX ------------------------------------------------------------------------------------------------


AUTHORS: list[PaperAuthor | str] = [
    PaperAuthor(
        name="Ada Lovelace", affiliation="Analytical Society", email="ada@x.org", orcid="0000-0002-1825-0097", corresponding=True
    ),
    PaperAuthor(name="Jörg Müller", affiliation="Engine Works"),
]
NAMED = re.compile(r"Ada|Lovelace|J.?.?rg|M.?.?ller|Analytical|Engine Works|ada@|0002-1825|Babbage")


class Blind:
    """A paper without author names in its PDF."""

    def __init__(self, ws: Workspace, **settings: Any) -> None:
        self.svc = PaperService(ws)
        self.ws = ws
        settings = {"title": "On engines", "authors": AUTHORS, "paper_language": "en"} | settings
        self.id = self.svc.create(**settings).id
        self.folder = ws.root / self.svc.get(self.id).dir
        self.write("introduction", "Plain words.")
        text = (self.folder / "paper.toml").read_text("utf-8")
        start = text.index("sections = [")
        self.toml(text[start : text.index("]", start) + 1], 'sections = ["introduction"]')
        self.svc.set_format(self.id, {"names": "omit"})

    def write(self, name: str, words: str) -> None:
        (self.folder / f"sections/{name}.tex").write_text(f"\\section{{{name.title()}}}\n{words}\n", encoding="utf-8")

    def thank(self, words: str) -> None:
        self.write("acknowledgements", words)
        self.toml('sections = ["introduction"]', 'sections = ["introduction", "acknowledgements"]')

    def toml(self, old: str, new: str) -> None:
        text = (self.folder / "paper.toml").read_text("utf-8")
        assert old in text
        (self.folder / "paper.toml").write_text(text.replace(old, new, 1), encoding="utf-8")

    def figure(self, name: str, data: bytes, folder: str = "") -> None:
        path = (self.ws.root / folder if folder else self.folder / "figures") / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        write_provenance(path, script="", ledger_entries=[], runs=[], inputs=self.svc.figure_inputs(), generator="author")
        self.write("introduction", f"\\begin{{figure}}[t]\\includegraphics[width=3cm]{{figures/{name}}}\\caption{{An engine}}\\end{{figure}}")

    def build(self) -> BuildResult:
        result = self.svc.build(self.id)
        assert result.ok, [(e.code, e.message) for e in result.errors]
        assert result.format is not None and "names" not in result.format.unchecked
        return result

    def setting(self, key: str, value: Any) -> None:
        """A top-level list of ``paper.toml``."""
        text = (self.folder / "paper.toml").read_text("utf-8")
        line = f"{key} = {json.dumps(value)}\n"
        (self.folder / "paper.toml").write_text(line + re.sub(rf"(?ms)^{key} = \[.*?\]\n", "", text), encoding="utf-8")

    def places(self) -> list[tuple[Any, ...]]:
        """``(code, file, line, page)`` of each place of a new build."""
        self.build()
        facts = self.svc.get(self.id).last_build.format  # type: ignore[union-attr]
        assert facts is not None
        return [(p.code, p.file and p.file.rsplit("/", 1)[-1], p.line, p.page) for p in facts.places]

    def gates(self) -> list[dict[str, Any]]:
        return [g for g in self.svc.gates(self.id) if g["gate"] in ("names_printed", "not_anonymous", "format_unchecked")]

    def pdf(self) -> tuple[str, str]:
        """The text and the properties of the PDF."""
        from orange_core.papers.visible import extract_visible_text

        data = (self.folder / "build/main.pdf").read_bytes()
        text = "\n".join(line for _, line in extract_visible_text(data, include_hidden=True).lines())
        return text, " ".join(str(v) for v in (PdfReader(io.BytesIO(data)).metadata or {}).values())

    def everything(self) -> str:
        """Every object of the PDF, and the data in it."""
        reader = PdfReader(self.folder / "build/main.pdf")
        objects = [reader.get_object(n) for n in range(1, int(reader.trailer["/Size"]))]  # type: ignore[call-overload]
        return " ".join(str(o) + (o.get_data().decode("utf-8", "replace") if isinstance(o, StreamObject) else "") for o in objects)


@pytest.fixture
def blind(workspace: Workspace) -> Callable[..., Blind]:
    return lambda **settings: Blind(workspace, **settings)


@needs_tex
@pytest.mark.parametrize("language", ["en", pytest.param("zh-CN", marks=pytest.mark.needs_tex("xelatex"))])
def test_a_venue_that_reviews_blind_gets_a_pdf_without_names(workspace: Workspace, language: str) -> None:
    people = AUTHORS if language == "en" else ["高峰", *AUTHORS]
    d = Blind(workspace, paper_language=language, venue="venue/iclr", authors=people)
    d.svc.set_format(d.id, {"names": None})
    d.thank("We thank Charles Babbage.")
    assert d.places() == []
    text, properties = d.pdf()
    anonymous = "Anonymous Authors" if language == "en" else "匿名作者"
    assert anonymous in text.replace("\n", " ") and "On engines" in text
    assert not NAMED.search(text + properties) and "高峰" not in text + properties
    # TeX was never given them: no file of the build holds a name either
    for path in (d.folder / "build").rglob("*"):
        if path.is_file() and path.suffix in (".tex", ".aux", ".out", ".bbl") and path.name != "acknowledgements.tex":
            assert not NAMED.search(path.read_text("utf-8", "replace")), path
    view = d.svc.detail(d.id)["author_names"]
    assert (view["case"], view["blind"], view["acknowledgements_left_out"]) == ("omitted_venue", True, True)
    # printed again: all of it
    d.svc.set_format(d.id, {"names": "print"})
    assert d.svc.detail(d.id)["author_names"]["outdated"]
    assert d.places() == []
    text, properties = d.pdf()
    assert "Ada Lovelace" in text and "Analytical Society" in text and "Babbage" in text
    last = d.svc.get(d.id).last_build
    assert last is not None and last.format is not None and (last.format.names, last.format.names_in_pdf) == ("print", True)
    assert d.svc.detail(d.id)["author_names"]["case"] == "printed_blind"


@needs_tex
def test_places_in_the_text_have_a_file_and_a_line(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.write(
        "introduction",
        "Plain words.\n\nAda Lovelace showed it, and so did J.~M\\\"uller.\nWrite to ada@x.org.\n\n"
        "Code: \\url{https://github.com/engines/code}; data: \\url{https://example.org/~ada/data}.\n"
        "No account: \\url{https://example.org/paper}. My ORCID is 0000-0002-1825-0097.",
    )
    d.toml("keywords = []", 'keywords = ["Lovelace, Ada", "engines"]')
    settings = (d.folder / "paper.toml").read_text("utf-8").splitlines()
    line = next(n for n, text in enumerate(settings, 1) if text.startswith("keywords"))
    assert sorted(d.places(), key=str) == [
        ("email_in_text", "introduction.tex", 5, None),
        ("link_may_identify", "introduction.tex", 7, None),
        ("link_may_identify", "introduction.tex", 7, None),
        ("name_in_text", "introduction.tex", 4, None),  # two authors in one sentence
        ("name_in_text", "introduction.tex", 4, None),
        ("name_in_text", "paper.toml", line, None),
        ("orcid_in_text", "introduction.tex", 8, None),
    ]
    assert d.gates() == [{"gate": "not_anonymous", "count": 5}]
    view = d.svc.detail(d.id)["format"]["places"]
    assert [p["blocking"] for p in view] == [True] * 5 + [False] * 2
    assert [p.get("name") for p in view] == ["Ada Lovelace", "Jörg Müller"] + ["Ada Lovelace"] * 3 + [None] * 2
    assert {p.get("host") for p in view if p["code"] == "link_may_identify"} == {"github.com", None}
    # no event holds a name
    for event in d.ws.events.iter_events():
        if event.type == "paper.built":
            assert not NAMED.search(json.dumps(event.data, ensure_ascii=False))


@needs_tex
def test_what_only_the_pdf_shows_is_found_there(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.write("introduction", "\\newcommand{\\us}{Ada Love\\relax lace}As \\us\\ showed, it turns.")
    d.build()
    assert "Ada Lovelace" in d.pdf()[0]
    assert d.places() == [("name_on_page", None, None, 1)]
    assert d.gates() == [{"gate": "not_anonymous", "count": 1}]
    d.write("introduction", "See \\url{https://example.org/by?ada@x.org}.")  # one place, not two
    assert d.places() == [("email_in_text", "introduction.tex", 2, None)]


@needs_tex
def test_the_template_s_own_text_and_the_statement_on_ai_use(blind: Callable[..., Blind]) -> None:
    folder = home_paths(create=True).root / "templates/own"
    shutil.copytree(content_root() / "templates/article-en", folder)
    spec = (folder / "template.toml").read_text("utf-8")
    (folder / "template.toml").write_text(re.sub(r"(?m)^id = .*$", 'id = "own"', spec), encoding="utf-8")
    main = (folder / "main.tex").read_text("utf-8")
    (folder / "main.tex").write_text(main.replace("\\end{document}", "\\par Draft of Ada Lovelace, \\href{https://github.com/engines}{code}\n\\end{document}"), encoding="utf-8")
    d = blind(template="own")
    d.toml("[format]", '[disclosure]\nstatement = "J. Müller used a model for wording."\n\n[format]')
    found = d.places()
    assert [place[0] for place in found] == ["name_in_text", "name_on_page", "link_may_identify"]
    assert found[0][1] == "paper.toml" and [place[3] for place in found] == [None, 1, 1]


def _cite(ws: Workspace, key: str, *authors: str, **more: Any) -> None:
    """A work of these authors ("Ada Lovelace") in the library of the project."""
    people = [Author(family=name.rpartition(" ")[2], given=name.rpartition(" ")[0]) for name in authors]
    entry = work(f"10.1000/{key}", "Notes on engines", retracted=False).model_copy(update={"authors": people, **more})
    Library.for_workspace(ws).add(entry, citekey=key, verification=record(f"doi:10.1000/{key}"))


@needs_tex
def test_citing_one_s_own_work_is_allowed(blind: Callable[..., Blind], workspace: Workspace) -> None:
    _cite(workspace, "own2024", "J. Müller", "Ada Lovelace", url="https://github.com/adalovelace/notes")
    d = blind()
    d.write("introduction", "As is known [@own2024].")
    assert d.places() == []
    assert "Lovelace" in d.pdf()[0]  # in the reference list, whose line is left as it is
    d.write("introduction", "As is known [@own2024], and Ada Lovelace says it again.")
    assert [place[0] for place in d.places()] == ["name_in_text"]
    # the name of somebody who is cited, but not in the reference list
    d.write("introduction", "\\newcommand{\\us}{Ada Love\\relax lace}As \\us\\ knows [@own2024].\\clearpage")
    assert d.places() == [("name_on_page", None, None, 1)]
    # also above the references on their page, and behind them, where the appendix begins
    d.write("introduction", "\\newcommand{\\us}{Ada Love\\relax lace}As \\us\\ knows [@own2024].")
    assert d.places() == [("name_on_page", None, None, 1)]
    d.write("introduction", "As is known [@own2024].")
    d.write("proofs", "\\newcommand{\\us}{Ada Love\\relax lace}A proof of \\us.")
    d.setting("appendix", ["proofs"])
    assert d.places() == [("name_on_page", None, None, 1)]
    text = d.pdf()[0]
    assert text.index("References") < text.index("Proofs") < text.index("A proof of Ada Lovelace")
    (d.folder / "sections/proofs.tex").write_text("\\clearpage\\newcommand{\\us}{Ada Love\\relax lace}No heading, by \\us.", encoding="utf-8")
    assert d.places() == [("name_on_page", None, None, 2)]


@needs_tex
def test_other_people_in_the_reference_list_are_not_the_authors(workspace: Workspace) -> None:
    _cite(workspace, "li2024", "Xin Li", "Wen Zhang", "Yang Chen")
    d = Blind(workspace, authors=["Wen Li"])
    d.write("introduction", "As is known [@li2024].")
    assert d.places() == []
    assert "Xin Li, Wen Zhang" in d.pdf()[0]


@needs_tex
@pytest.mark.parametrize("name", ["acknowledgements", "acknowledgments", "acknowledgement"])
def test_the_acknowledgements_are_left_out_by_each_of_their_names(blind: Callable[..., Blind], name: str) -> None:
    d = blind()
    d.write(name, "We thank Charles Babbage and Ada Lovelace.")
    for key, value in (("sections", ["introduction", name]), ("sections", []), ("appendix", [name])):
        d.setting("sections", ["introduction"])
        d.setting(key, value)
        assert d.places() == [] and "Babbage" not in d.pdf()[0], key
        assert d.svc.detail(d.id)["author_names"]["acknowledgements_left_out"]
    d.svc.set_format(d.id, {"names": "print"})
    d.build()
    assert "We thank Charles Babbage" in d.pdf()[0]


@needs_tex
def test_acknowledgements_that_are_printed_all_the_same_are_pointed_out(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.write("introduction", "Plain words.\n\\section*{Acknowledgments}\nWe thank Charles Babbage.")
    assert d.places() == [("thanks_printed", "introduction.tex", 3, None)] and d.gates() == []
    # the file is read by another section: it is printed, and searched
    d.write("introduction", "Plain words.\n\\input{sections/acknowledgements}")
    (d.folder / "sections/acknowledgements.tex").write_text("We thank Charles Babbage\nand Ada Lovelace.\n", encoding="utf-8")
    assert d.places() == [("name_in_text", "acknowledgements.tex", 2, None), ("thanks_printed", "acknowledgements.tex", 1, None)]


@needs_tex
def test_a_keyword_that_is_a_name_hides_no_other_place(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.toml("keywords = []", 'keywords = ["Ada Lovelace", "engines"]')
    assert [place[:2] for place in d.places()] == [("name_in_text", "paper.toml")]
    d.svc.accept_format(d.id, "not_anonymous", reason="a historical person")
    assert d.gates() == []
    d.write("introduction", "\\newcommand{\\us}{Ada Love\\relax lace}Drawn by \\us.")
    assert [place[:2] for place in d.places()] == [("name_in_text", "paper.toml"), ("name_on_page", None)]
    assert d.gates() == [{"gate": "not_anonymous", "count": 1}]
    d.setting("keywords", ["Ada Lovelace"])  # nothing beside it
    assert ("name_on_page", None) in [place[:2] for place in d.places()]


@needs_tex
def test_a_number_beside_a_name_makes_no_second_place(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.write("introduction", "\\label{s}See Section~\\ref{s} Ada Lovelace, \\ref{s} too.")
    assert d.places() == [("name_in_text", "introduction.tex", 2, None)]


@needs_tex
def test_the_title_and_the_hidden_text_are_searched(blind: Callable[..., Blind]) -> None:
    d = blind(title="On the engines of Ada Lovelace")
    d.svc.set_format(d.id, {"short_title": "Engines of A. Lovelace"})
    d.write("introduction", "\\newcommand{\\us}{Jörg Mül\\relax ler}Words {\\color{white}by \\us}.")
    assert [(code, file, page) for code, file, _, page in d.places()] == [
        ("name_in_text", "paper.toml", None), ("name_in_text", "paper.toml", None), ("name_on_page", None, 1),
    ]  # fmt: skip


@needs_tex
def test_without_authors_nothing_is_said_to_be_searched(blind: Callable[..., Blind]) -> None:
    d = blind(authors=[])
    d.write("introduction", "We, Ada Lovelace, did it.")
    assert d.build().format.unchecked == ("authors",)  # type: ignore[union-attr]
    d.svc.set_format(d.id, {"names": None})
    assert d.build().format.unchecked == ()  # type: ignore[union-attr]


@pytest.mark.parametrize("name", ["高峰", "Ada Lovelace"])
def test_an_english_paper_without_the_names_needs_no_chinese_font_for_them(blind: Callable[..., Blind], name: str) -> None:
    d = blind(authors=[name])
    prepared = d.svc._prepare(d.svc.get(d.id), d.svc.read_toml(d.id))
    assert "CJKutf8" not in prepared.generated["main.tex"]


@needs_tex
def test_two_places_in_one_line_are_told_apart_by_the_words_around_them(blind: Callable[..., Blind]) -> None:
    d = blind()
    long = "The first engine was described in much detail by Ada Lovelace long before anybody could build one of them. There were many, and A.~Lovelace knew it."
    d.write("introduction", long)
    assert d.places() == [("name_in_text", "introduction.tex", 2, None)] * 2
    assert [p["words"] for p in d.svc.detail(d.id)["format"]["places"]] == [
        "…described in much detail by Ada Lovelace long before anybody could…", "…them. There were many, and A. Lovelace knew it.",
    ]  # fmt: skip
    # what is recorded stays without them, and a changed text has none to show
    assert not [e for e in d.ws.events.iter_events() if "much detail" in str(e.data)]
    d.write("introduction", "Plain words.")
    assert all("words" not in p for p in d.svc.detail(d.id)["format"]["places"])


@needs_tex
def test_two_names_in_one_sentence_are_two_places(blind: Callable[..., Blind]) -> None:
    d = blind(authors=["Ada Lovelace, Example University"])  # two forms of her name find the same place
    first, second = "Here Ada Lovelace wrote the whole series down in her notes,", "and much later Ada Lovelace, Example University, repeated it."
    d.write("introduction", f"\\begin{{figure}}[t]\\centering\\caption{{Engines}}\\end{{figure}}\n{first}\n{second}")
    assert d.places() == [("name_in_text", "introduction.tex", 3, None), ("name_in_text", "introduction.tex", 4, None)]
    assert [p["words"] for p in d.svc.detail(d.id)["format"]["places"]] == [  # and no “[t]” of the figure
        "Introduction Engines Here Ada Lovelace wrote the whole series down…", "…in her notes, and much later Ada Lovelace, Example University, repeated it.",
    ]  # fmt: skip
    assert d.gates() == [{"gate": "not_anonymous", "count": 2}]
    d.svc.accept_format(d.id, "not_anonymous", reason="a historical person")
    assert d.gates() == []


@needs_tex("xelatex")
def test_a_name_that_is_a_word_is_one_place_and_accepted_once(workspace: Workspace) -> None:
    d = Blind(workspace, authors=["方程"], paper_language="zh-CN", title="关于一类问题的解")
    words = [f"考虑第 {n} 种情形。方程 ({n}) 的解存在，方程组有界。" for n in range(1, 61)]
    d.write("introduction", "\n\n".join(words))
    assert d.places() == [("name_alone", "introduction.tex", 2, None), ("name_maybe", "introduction.tex", 2, None)]
    view = d.svc.detail(d.id)["format"]["places"]
    assert [(p["name"], p["count"], p["blocking"]) for p in view] == [("方程", 60, True), ("方程", 60, False)]
    assert d.gates() == [{"gate": "not_anonymous", "count": 1}]
    d.svc.accept_format(d.id, "not_anonymous", reason="这里是普通词语")
    assert [p["accepted"] for p in d.svc.detail(d.id)["format"]["places"]] == [True, True]  # the same word inside other words, too
    d.write("introduction", "\n\n".join([*words, "由方程组，方程 (61) 也成立。"]))
    d.build()
    assert d.gates() == []
    # but not where the sources do not have it
    d.write("introduction", "\\newcommand{\\us}{方\\relax 程}\n\n作者：\\us。\n\n" + "\n\n".join(words))
    assert [(place[0], place[3]) for place in d.places()] == [("name_alone", None), ("name_alone", 1), ("name_maybe", None)]
    assert d.gates() == [{"gate": "not_anonymous", "count": 1}]


@needs_tex
def test_more_places_than_are_recorded_are_accepted_by_their_number(blind: Callable[..., Blind]) -> None:
    d = blind()
    lines = [f"Ada Lovelace wrote part {n}." for n in range(NAME_PLACES_KEPT + 3)]
    d.write("introduction", "\n".join(lines[:-1]))
    facts = d.build().format
    assert facts is not None and (len(facts.places), facts.more_places) == (NAME_PLACES_KEPT, 2)
    d.svc.accept_format(d.id, "not_anonymous", reason="a biography")
    assert d.gates() == []
    d.write("introduction", "\n".join(lines))
    d.build()
    assert d.gates() == [{"gate": "not_anonymous", "count": 1}]


@needs_tex
@pytest.mark.parametrize("title", ["Closures for the Flow in the Largest of the Industrial Engines: An Introduction", "Engines: An Introduction"])
def test_a_title_that_ends_like_the_first_heading_hides_no_names(blind: Callable[..., Blind], title: str) -> None:
    d = blind(title=title)
    d.svc.set_format(d.id, {"names": "print"})
    assert d.build().format.names_in_pdf is True  # type: ignore[union-attr]


@needs_tex
def test_another_place_after_an_acceptance_asks_again(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.write("introduction", "Ada Lovelace built the first one.")
    d.build()
    d.svc.accept_format(d.id, "not_anonymous", reason="a historical person")
    assert d.gates() == [] and [p["accepted"] for p in d.svc.detail(d.id)["format"]["places"]] == [True]
    # the same sentence on another line, in a new build: still accepted
    d.write("introduction", "Plain words.\n\nAda Lovelace built\nthe first one.")
    d.build()
    assert d.gates() == []
    d.write("introduction", "Ada Lovelace built the first one. Our grant went to Ada Lovelace.")
    d.build()
    assert d.gates() == [{"gate": "not_anonymous", "count": 1}]
    assert [p["accepted"] for p in d.svc.detail(d.id)["format"]["places"]] == [True, False]


_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAAB"
    "AAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)


def _pdf_figure(author: str, hidden: str = "", at: str = "") -> bytes:
    """A figure by ``author``, with the text ``hidden`` ``at`` a place that no reader shows."""
    writer = PdfWriter()
    page = writer.add_blank_page(200, 100)
    writer.add_metadata({"/Author": author, "/Creator": "a plot program"})
    stream = DecodedStreamObject()
    stream.set_data(f"<dc:creator>{hidden}</dc:creator>".encode())
    if at == "file":
        writer.root_object[NameObject("/Metadata")] = writer._add_object(stream)
    elif at == "page":
        page[NameObject("/Metadata")] = writer._add_object(stream)
    elif at == "program":  # as Illustrator keeps what it needs to open the figure again
        private = DictionaryObject({NameObject("/Creator"): TextStringObject(hidden)})
        page[NameObject("/PieceInfo")] = DictionaryObject({NameObject("/Illustrator"): DictionaryObject({NameObject("/Private"): private})})
    elif at:
        kind = {"picture": "/XObject", "layer": "/Properties"}[at]
        content = DecodedStreamObject()
        content.set_data(b"q 9 0 0 9 0 0 cm /X Do Q" if at == "picture" else b"/OC /X BDC 0 0 9 9 re f EMC")
        picture = DecodedStreamObject()
        picture.set_data(b"\x00")
        size = {"/Width": NumberObject(1), "/Height": NumberObject(1), "/BitsPerComponent": NumberObject(8)}
        names = {"/Type": NameObject("/XObject"), "/Subtype": NameObject("/Image"), "/ColorSpace": NameObject("/DeviceGray")}
        picture.update({NameObject(k): v for k, v in {**size, **names, "/Metadata": writer._add_object(stream)}.items()})
        layer = DictionaryObject({NameObject("/Type"): NameObject("/OCG"), NameObject("/Name"): TextStringObject(hidden)})
        what = writer._add_object(picture if at == "picture" else layer)
        page[NameObject("/Contents")] = writer._add_object(content)
        page[NameObject("/Resources")] = DictionaryObject({NameObject(kind): DictionaryObject({NameObject("/X"): what})})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@needs_tex
def test_the_properties_of_a_figure_travel_in_the_pdf(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.figure("photo.jpg", _JPEG[:2] + b"\xff\xfe\x00\x12By Ada Lovelace." + _JPEG[2:])
    assert d.places() == [("name_in_metadata", "photo.jpg", None, None)]
    for shift in (b"", b"\x00"):  # the fields of Windows
        note = shift + "Jörg Müller".encode("utf-16-le")
        d.figure("photo.jpg", _JPEG[:2] + b"\xff\xfe" + (len(note) + 2).to_bytes(2, "big") + note + _JPEG[2:])
        assert d.places() == [("name_in_metadata", "photo.jpg", None, None)]
    # the place is the file that the user has to repair: this one is no copy in the folder of the paper
    for name, data in (("shot.jpg", _JPEG[:2] + b"\xff\xfe\x00\x12By Ada Lovelace." + _JPEG[2:]), ("shot.pdf", _pdf_figure("x", "Ada Lovelace", "page"))):
        d.figure(name, data, "results/figures")
        d.build()
        assert [p["file"] for p in d.svc.detail(d.id)["format"]["places"]] == [f"results/figures/{name}"]


@needs_tex
@pytest.mark.parametrize("engine", ["pdflatex", "xelatex"])
def test_who_drew_a_figure_and_the_name_of_its_file_stay_out_of_the_pdf(blind: Callable[..., Blind], engine: str) -> None:
    """pdfTeX writes both into the PDF, unless the names are left out."""
    if not shutil.which(engine):
        pytest.skip(f"no {engine}")
    d = blind()
    folder = d.ws.paths.dot_orange / "templates" / "own"
    shutil.copytree(content_root() / "templates" / "article-en", folder)
    spec = (folder / "template.toml").read_text("utf-8")
    (folder / "template.toml").write_text(spec.replace('id = "article-en"', 'id = "own"').replace('"pdflatex"', f'"{engine}"'), encoding="utf-8")
    d.svc.set_format(d.id, {"template": "own"})
    d.figure("QuenbyFjordhaven_loss.pdf", _pdf_figure("A. Lovelace", "x", "picture"))
    assert d.places() == []
    assert not re.search("Lovelace|Fjordhaven", d.everything())
    d.svc.set_format(d.id, {"names": "print"})
    d.build()
    assert ("Fjordhaven" in d.everything()) is (engine != "xelatex")


@needs_tex
@pytest.mark.parametrize(
    ("at", "template", "kept"),
    [
        ("page", "article-en", True), ("program", "article-en", True), ("picture", "article-en", True), ("layer", "article-en", True),
        ("picture", "article-zh-cn", True), ("layer", "article-zh-cn", True),  # XeLaTeX
        ("file", "article-en", False),  # TeX does not take it over: nothing to report
    ],
)  # fmt: skip
def test_hidden_data_of_a_figure_is_found_when_the_pdf_keeps_it(blind: Callable[..., Blind], at: str, template: str, kept: bool) -> None:
    d = blind(template=template, paper_language="zh-CN" if "zh" in template else "en")
    d.figure("plot.pdf", _pdf_figure("A plot program", "Ada Lovelace", at))
    assert d.places() == ([("name_in_metadata", "plot.pdf", None, None)] if kept else [])
    assert ("Ada Lovelace" in d.everything()) is kept
    assert d.gates() == ([{"gate": "not_anonymous", "count": 1}] if kept else [])


@needs_tex
def test_a_check_that_fails_is_said_and_blocks(blind: Callable[..., Blind], monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.papers import anonymity

    def broken(*_a: Any, **_k: Any) -> Any:
        raise ValueError("no such font")

    d = blind()
    monkeypatch.setattr(anonymity, "check", broken)
    result = d.svc.build(d.id)
    assert result.ok and result.format is not None and result.format.unchecked == ("names",)
    assert d.gates() == [{"gate": "format_unchecked", "detail": "names"}]
    d.svc.set_format(d.id, {"names": None})  # printed: nothing depends on the search
    result = d.svc.build(d.id)
    assert result.format is not None and result.format.unchecked == () and d.gates() == []


@needs_tex
def test_the_word_file_still_prints_the_names(blind: Callable[..., Blind]) -> None:
    from orange_core.papers.wordtex import flatten

    d = blind()
    d.thank("We thank Charles Babbage.")
    prepared = d.svc._prepare(d.svc.get(d.id), d.svc.read_toml(d.id))
    assert prepared.omit_names and "Lovelace" not in prepared.generated["main.tex"]
    flat = flatten(prepared).tex
    assert "Ada Lovelace" in flat and "Babbage" in flat and "Anonymous Authors" not in flat
