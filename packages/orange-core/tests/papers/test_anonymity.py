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
from orange_core.papers.anonymity import Names, Person, SourceText, _Text
from orange_core.papers.build import BuildResult
from orange_core.papers.figures import write_provenance
from orange_core.papers.model import PaperAuthor
from orange_core.paths import home_paths
from orange_core.resources import content_root
from orange_core.workspace import Workspace
from pypdf import PdfReader, PdfWriter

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


@pytest.mark.parametrize(
    ("name", "text", "found"),
    [
        ("Ludwig van der Berg", "L. van der Berg showed", True),
        ("van der Berg, Ludwig", "Ludwig van der Berg showed", True),
        ("Jean-Pierre Serre", "J.-P. Serre showed", True),
        ("Robert King Jr.", "R. King showed", True),
        ("Augusta Ada King", "Augusta King showed", True),
        ("Augusta Ada King", "A. A. King showed", True),
        ("Li Wei (李伟)", "see 李伟 and others", True),
        ("Li Wei (李伟)", "Li Wei showed", True),
        ("Ada Lovelace", "A Lovelace function", False),  # an initial has a point
        ("Ada Lovelace", "ada.\nLovelace", False),
    ],
)
def test_the_orders_and_the_initials_of_a_name(name: str, text: str, found: bool) -> None:
    assert _found(text, [name]) == ([("name1", True)] if found else [])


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


def test_who_wrote_a_cited_work() -> None:
    ada, gao = Person(1, PaperAuthor(name="Ada Lovelace")), Person(2, PaperAuthor(name="高峰"))
    assert ada.wrote({"author": [{"family": "Lovelace", "given": "A."}]})
    assert ada.wrote({"author": [{"literal": "Ada Lovelace"}]})
    assert not ada.wrote({"author": [{"family": "Lovelace", "given": "Byron"}]})
    assert gao.wrote({"author": [{"family": "高", "given": "峰"}]}) and not gao.wrote({"author": [{"family": "高"}]})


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

    def figure(self, name: str, data: bytes) -> None:
        path = self.folder / "figures" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        write_provenance(path, script="", ledger_entries=[], runs=[], inputs=self.svc.figure_inputs(), generator="author")
        self.write("introduction", f"\\begin{{figure}}[t]\\includegraphics[width=3cm]{{figures/{name}}}\\caption{{An engine}}\\end{{figure}}")

    def build(self) -> BuildResult:
        result = self.svc.build(self.id)
        assert result.ok, [(e.code, e.message) for e in result.errors]
        assert result.format is not None and "names" not in result.format.unchecked
        return result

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
    d.toml("keywords = []", 'keywords = ["Lovelace, Ada"]')
    settings = (d.folder / "paper.toml").read_text("utf-8").splitlines()
    line = next(n for n, text in enumerate(settings, 1) if text.startswith("keywords"))
    assert sorted(d.places(), key=str) == [
        ("email_in_text", "introduction.tex", 5, None),
        ("link_may_identify", "introduction.tex", 7, None),
        ("link_may_identify", "introduction.tex", 7, None),
        ("name_in_text", "introduction.tex", 4, None),
        ("name_in_text", "paper.toml", line, None),
        ("orcid_in_text", "introduction.tex", 8, None),
    ]
    assert d.gates() == [{"gate": "not_anonymous", "count": 4}]
    view = d.svc.detail(d.id)["format"]["places"]
    assert [p["blocking"] for p in view] == [True] * 4 + [False] * 2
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


@needs_tex
def test_citing_one_s_own_work_is_allowed(blind: Callable[..., Blind], workspace: Workspace) -> None:
    library = Library.for_workspace(workspace)
    own = work("10.1000/own", "Notes on engines", retracted=False)
    own = own.model_copy(update={"authors": [Author(family="Müller", given="J."), Author(family="Lovelace", given="Ada")]})
    library.add(own, citekey="own2024", verification=record("doi:10.1000/own"))
    d = blind()
    d.write("introduction", "As is known [@own2024].")
    assert d.places() == []
    assert "Lovelace" in d.pdf()[0]  # in the reference list, whose line is left as it is
    d.write("introduction", "As is known [@own2024], and Ada Lovelace says it again.")
    assert [place[0] for place in d.places()] == ["name_in_text"]
    # the name of somebody who is cited, but not in the reference list
    d.write("introduction", "\\newcommand{\\us}{Ada Love\\relax lace}As \\us\\ knows [@own2024].\\clearpage")
    assert d.places() == [("name_on_page", None, None, 1)]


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


def _pdf_figure(author: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(200, 100)
    writer.add_metadata({"/Author": author, "/Creator": "a plot program"})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@needs_tex
def test_the_properties_of_a_figure_travel_in_the_pdf(blind: Callable[..., Blind]) -> None:
    d = blind()
    d.figure("plot.pdf", _pdf_figure("A. Lovelace"))
    assert d.places() == [("name_in_metadata", "plot.pdf", None, None)]
    d.figure("plot.pdf", _pdf_figure("A plot program"))
    assert d.places() == []
    d.figure("photo.jpg", _JPEG[:2] + b"\xff\xfe\x00\x12By Ada Lovelace." + _JPEG[2:])
    assert d.places() == [("name_in_metadata", "photo.jpg", None, None)]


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
