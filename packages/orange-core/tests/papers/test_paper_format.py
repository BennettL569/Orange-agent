"""Venue, template and page limit of a paper (docs/dev/WRITING.md §6b): ``set_format``, the gates and the
self-check that stays, official templates, a template that is gone, damaged or changed. Builds are recorded
without TeX; the tests marked ``needs_tex`` build."""

from __future__ import annotations

import json
import os
import shutil
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.errors import ConflictError, ValidationFailed
from orange_core.events import Actor, NewEvent
from orange_core.papers import PaperService
from orange_core.papers import events as pevents
from orange_core.papers.build import uncounted_sections
from orange_core.papers.errors import (
    PaperConfigInvalid,
    TemplateInvalid,
    TemplateLanguageMismatch,
    TemplateNotFound,
    TomlNotEditable,
)
from orange_core.papers.model import LayoutFacts, LayoutPages, NamePlace
from orange_core.papers.states import InvalidPaperTransition, PaperAction
from orange_core.papers.templates import (
    default_template_id,
    get_template,
    list_templates,
    set_venues,
    venue_templates,
)
from orange_core.paths import home_paths
from orange_core.resources import content_root
from orange_core.workspace import Workspace

needs_tex = pytest.mark.needs_tex

ICLR = "venue/iclr"  # 9 pages of main text; ethics and reproducibility do not count


def _venue(name: str, **length: Any) -> str:
    """A venue profile of the user's own with this page limit."""
    import yaml

    data = yaml.safe_load((content_root() / "kb-venues/venues/jcp.yaml").read_text("utf-8"))
    data |= {"id": f"venue/{name}", "name": {"en": name.upper()}, "length": length, "schema_version": 3}
    folder = home_paths(create=True).root / "venues"
    folder.mkdir(exist_ok=True)
    (folder / f"venue-{name}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return f"venue/{name}"


def _user_template(name: str, *, venues: list[str] | None = None, language: str = "en") -> Path:
    """A template in the user's own folder, made from the general one."""
    folder = home_paths(create=True).root / "templates" / name
    shutil.copytree(content_root() / "templates" / ("article-en" if language == "en" else "article-zh-cn"), folder)
    spec = (folder / "template.toml").read_text("utf-8")
    lines = [f'id = "{name}"', *([f"venues = {json.dumps(venues)}"] if venues else [])]
    spec = "\n".join("\n".join(lines) if line.startswith("id = ") else line for line in spec.splitlines()) + "\n"
    (folder / "template.toml").write_text(spec, encoding="utf-8")
    return folder


def _style_file(folder: Path) -> Path:
    """A style file of its own in the template ``folder`` (one that TeX can read but does not load)."""
    spec = (folder / "template.toml").read_text("utf-8")
    (folder / "template.toml").write_text(spec.replace("files = [", 'files = ["own.sty", ', 1), encoding="utf-8")
    (folder / "own.sty").write_text("% one\n", encoding="utf-8")
    assert "own.sty" in get_template(None, folder.name).tex_files()
    return folder / "own.sty"


class Draft:
    """A paper whose sources pass every check, and builds and self-checks that are only recorded."""

    def __init__(self, ws: Workspace, sections: list[str] | None = None, **settings: Any) -> None:
        self.ws, self.svc = ws, PaperService(ws)
        settings = {"title": "On limits", "authors": ["Ada Lovelace"], "paper_language": "en"} | settings
        self.id = self.svc.create(**settings).id
        self.folder = ws.root / self.svc.get(self.id).dir
        self.toml = self.folder / "paper.toml"
        names = sections or ["introduction"]
        for name in names:
            (self.folder / f"sections/{name}.tex").write_text("\\section{One}\nPlain words.\n", encoding="utf-8")
        text = self.toml.read_text("utf-8")
        start = text.index("sections = [")
        text = text[:start] + f"sections = {json.dumps(names)}" + text[text.index("]", start) + 1 :]
        if settings.get("venue"):  # it asks for a statement
            text += '\n[disclosure]\nstatement = "No AI tool was used."\n'
        self.toml.write_text(text, encoding="utf-8")
        assert self.svc.read_toml(self.id).sections == names

    def commit(self, type_: str, data: dict[str, Any]) -> None:
        self.ws.commit([NewEvent(type=type_, actor=Actor.system("test"), subject=self.id, data=data)])

    def built(self, main: int | None = 7, *, facts: bool = True, places: tuple[NamePlace, ...] = (), **extra: Any) -> None:
        """Record a successful build of the current sources: ``main`` pages of main text, 12 with references, 14; and
        the ``places`` where it shows who the authors are."""
        prepared = self.svc._prepare(self.svc.get(self.id), self.svc.read_toml(self.id))
        pages = LayoutPages(total=14, main=main, with_references=12, text_end=main, used=0.4, uncounted=prepared.uncounted)
        data = {"ok": True, "stage": "done", "template": prepared.template.id, "pages": 14,
                "sources_sha256": prepared.sources_sha256, "template_sha256": prepared.template.sha256}  # fmt: skip
        if facts:
            names = "omit" if prepared.omit_names else "print"
            data["format"] = LayoutFacts(pages=pages, names=names, places=places).model_dump(mode="json")
        self.commit("paper.built", data | extra)
        self.status("built")

    def status(self, to: str) -> None:
        self.commit("paper.status_changed", {"from": self.svc.get(self.id).status, "to": to, "action": "test"})

    def reviewed(self, *open_blockers: str) -> None:
        prepared = self.svc._prepare(self.svc.get(self.id), self.svc.read_toml(self.id))
        data = {"round": 1, "blockers": len(open_blockers), "open_blockers": list(open_blockers)}
        self.commit("paper.reviewed", data | {"sources_sha256": prepared.sources_sha256})

    def gates(self) -> list[str]:
        return [g["gate"] for g in self.svc.gates(self.id)]

    def gate(self, name: str) -> dict[str, Any]:
        (found,) = [g for g in self.svc.gates(self.id) if g["gate"] == name]
        return found

    def events(self, type_: str) -> list[dict[str, Any]]:
        return [e.data for e in self.ws.events.iter_events() if e.type == type_ and e.subject == self.id]

    def view(self) -> dict[str, Any]:
        return self.svc.detail(self.id)["format"]


@pytest.fixture
def draft(workspace: Workspace) -> Callable[..., Draft]:
    return lambda **settings: Draft(workspace, **settings)


# --- the settings --------------------------------------------------------------------------------


def test_only_the_wanted_lines_of_paper_toml_change(draft: Callable[..., Draft]) -> None:
    d = draft()
    d.toml.write_text(d.toml.read_text("utf-8").replace("keywords = []", "keywords = []  # none yet"), encoding="utf-8")
    d.svc.read_toml(d.id)
    before = d.toml.read_text("utf-8")
    sha = d.svc.detail(d.id)["toml_file_sha256"]
    paper = d.svc.set_format(d.id, {"venue": ICLR, "page_limit": 10}, toml_sha256=sha)
    after = d.toml.read_text("utf-8")
    assert (paper.venue, paper.format) == (ICLR, {"page_limit": 10, "page_limit_counts": "main_text"})
    lines = before.splitlines()
    added = [line for line in after.splitlines() if line not in lines]
    assert added == [f'venue = "{ICLR}"', "[format]", "page_limit = 10", 'page_limit_counts = "main_text"']
    assert all(line in after.splitlines() for line in lines)
    event = d.events("paper.updated")[-1]
    assert event["changed"] == ["format.page_limit", "format.page_limit_counts", "venue"]
    assert event["format"] == {"page_limit": 10, "page_limit_counts": "main_text"}
    # the number is in the timeline
    assert d.svc.get(d.id).history[-1]["data"]["page_limit"] == 10
    detail = d.svc.detail(d.id)
    assert detail["page_limit"] == {"pages": 10, "counts": "main_text", "own": True}
    # the same again changes nothing and records nothing; taking both away leaves no trace
    count = len(d.events("paper.updated"))
    d.svc.set_format(d.id, {"venue": ICLR, "page_limit": 10})
    assert len(d.events("paper.updated")) == count
    paper = d.svc.set_format(d.id, {"venue": None, "page_limit": None})
    assert (paper.venue, paper.format) == (None, None) and "[format]" not in d.toml.read_text("utf-8")
    assert tomllib.loads(d.toml.read_text("utf-8")).keys() <= tomllib.loads(before).keys()


def test_a_changed_file_and_bad_settings_are_refused_and_nothing_is_written(draft: Callable[..., Draft]) -> None:
    d = draft()
    sha = d.svc.detail(d.id)["toml_file_sha256"]
    d.toml.write_text(d.toml.read_text("utf-8") + "\n# by hand\n", encoding="utf-8")
    before = d.toml.read_bytes()
    with pytest.raises(ConflictError):
        d.svc.set_format(d.id, {"page_limit": 9}, toml_sha256=sha)
    for changes, error in (
        ({"template": "gone"}, TemplateNotFound),
        ({"template": "article-zh-cn"}, TemplateLanguageMismatch),
        ({"page_limit": 0}, Exception),
        ({"page_limit_counts": "all"}, ValidationFailed),  # of which limit?
    ):
        with pytest.raises(error):
            d.svc.set_format(d.id, changes)
    d.toml.write_text('format = { page_limit = 8, page_limit_counts = "all" }\n' + before.decode(), encoding="utf-8")
    inline = d.toml.read_bytes()
    with pytest.raises(TomlNotEditable) as caught:
        d.svc.set_format(d.id, {"page_limit": 9})
    assert caught.value.details["line"] == "[format] page_limit = 9"
    assert d.toml.read_bytes() == inline
    assert not [e for e in d.events("paper.updated") if "format.page_limit" in e["changed"] and e["format"]["page_limit"] != 8]


def test_a_change_that_cannot_be_recorded_leaves_the_file_as_it_was(
    draft: Callable[..., Draft], monkeypatch: pytest.MonkeyPatch
) -> None:
    d = draft()
    before = d.toml.read_bytes()

    def full(_events: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(d.svc.ws, "commit", full)
    with pytest.raises(OSError, match="no space left"):
        d.svc.set_format(d.id, {"page_limit": 9})
    assert d.toml.read_bytes() == before


def test_settings_by_hand_and_the_limit_that_applies(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    limit = d.svc.page_limit(d.svc.read_toml(d.id))
    assert (limit.pages, limit.counts, limit.own, limit.general) == (9, "main_text", False, True)
    d.toml.write_text(d.toml.read_text("utf-8") + "\n[format]\npage_limit = 12\n", encoding="utf-8")
    limit = d.svc.page_limit(d.svc.read_toml(d.id))
    assert (limit.pages, limit.counts, limit.own) == (12, "main_text", True)
    assert d.events("paper.updated")[-1]["changed"] == ["format.page_limit"]
    # a later limit keeps the rule that was set for the paper
    d.svc.set_format(d.id, {"page_limit": 12, "page_limit_counts": "all"})
    d.svc.set_format(d.id, {"page_limit": 13})
    assert d.svc.get(d.id).format == {"page_limit": 13, "page_limit_counts": "all"}


def test_a_new_limit_for_a_new_venue_counts_as_that_venue_does(draft: Callable[..., Draft]) -> None:
    whole, silent = _venue("whole", pages=6, counts="all"), _venue("silent", pages=6)
    d = draft(venue=ICLR)
    d.svc.set_format(d.id, {"page_limit": 8})
    d.svc.set_format(d.id, {"venue": whole, "page_limit": 6})
    assert d.svc.get(d.id).format == {"page_limit": 6, "page_limit_counts": "all"}
    d.svc.set_format(d.id, {"venue": ICLR})  # the limit is the paper's own: it stays as it is
    assert d.svc.get(d.id).format == {"page_limit": 6, "page_limit_counts": "all"}
    d.svc.set_format(d.id, {"venue": silent, "page_limit": 7})  # its profile does not say
    assert d.svc.get(d.id).format == {"page_limit": 7, "page_limit_counts": "main_text"}


def test_what_a_limit_counts_is_not_accepted_without_the_limit(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    d.toml.write_text(d.toml.read_text("utf-8") + '\n[format]\npage_limit_counts = "all"\n', encoding="utf-8")
    with pytest.raises(PaperConfigInvalid, match="write page_limit too"):
        d.svc.read_toml(d.id)
    assert "write page_limit too" in d.svc.detail(d.id)["toml_error"]["details"]["errors"][0]["msg"]


# --- the verdict and the gates ---------------------------------------------------------------------


def test_over_the_limit_of_a_linked_template_is_not_ready_to_submit(draft: Callable[..., Draft]) -> None:
    _user_template("conf", venues=[ICLR])
    d = draft(venue=ICLR)
    assert d.svc.get(d.id).template == "conf"  # a new paper for the venue takes its template
    d.built(10)
    d.svc.accept_review(d.id, reason="read by a colleague")
    gate = {"gate": "pages_over_limit", "count": 10, "limit": 9, "counts": "main_text", "own": False}
    assert d.svc.gates(d.id) == [gate | {"items": [d.view()["venue"]["name"]]}]
    with pytest.raises(InvalidPaperTransition) as caught:
        d.svc.mark(d.id, "submittable")
    assert caught.value.details["gates"] == "pages_over_limit"
    view = d.view()
    assert (view["verdict"], view["state"], view["counted"], view["limit"]) == ("over", "failed", 10, 9)
    assert view["text_within"] is False
    d.built(11, format=LayoutFacts(pages=LayoutPages(total=14, main=11, with_references=12, text_end=10), names="omit").model_dump())
    assert d.view()["text_within"] is False  # a figure stands later still, but the text is too long too
    # only a figure that stands later than the text
    d.built(10, format=LayoutFacts(pages=LayoutPages(total=14, main=10, with_references=12, text_end=9), names="omit").model_dump())
    assert d.view()["text_within"] is True
    # an own limit for this paper, then within; the change of the limit alone asks for another build
    d.svc.set_format(d.id, {"page_limit": 10})
    assert d.gates() == ["build_outdated"]
    d.built(10)
    view = d.view()
    assert (view["state"], view["limit"], view["own_limit"], view["profile_limit"]) == ("passed", 10, True, 9)
    assert d.svc.mark(d.id, "submittable").status == "submittable"


@pytest.mark.parametrize(
    ("counts", "limit", "verdict", "counted", "shown"),
    [
        ("main_text", 7, "within", 7, "main_text"),
        ("with_references", 11, "over", 12, "with_references"),
        ("all", 13, "over", 14, "all"),
        (None, 14, "within", 14, "all"),  # so by every rule: the number in the sentence is the strictest one
        (None, 6, "over", 7, "main_text"),
        (None, 10, "counts_unknown", 7, None),
    ],
)
def test_the_number_that_is_compared_is_the_one_that_is_shown(
    draft: Callable[..., Draft], counts: str | None, limit: int, verdict: str, counted: int, shown: str | None
) -> None:
    venue = _venue("conf", pages=limit, **({"counts": counts} if counts else {}))
    _user_template("conf", venues=[venue])
    d = draft(venue=venue)
    d.built(7)  # 12 with the references, 14 in all
    view = d.view()
    assert (view["verdict"], view["counted"], view["counts"]) == (verdict, counted, shown)
    if verdict == "over":
        assert (d.gate("pages_over_limit")["count"], d.gate("pages_over_limit")["limit"]) == (counted, limit)


@pytest.mark.parametrize(("venue", "own"), [(None, None), ("venue/jcp", None), (ICLR, None), (None, 5), (ICLR, 5)])
def test_a_general_template_never_blocks(draft: Callable[..., Draft], venue: str | None, own: int | None) -> None:
    d = draft(venue=venue)
    if own:
        d.svc.set_format(d.id, {"page_limit": own})
    d.built(30)
    d.svc.accept_review(d.id, reason="read by a colleague")
    expected = "general_template" if own or venue == ICLR else "no_limit" if venue else "no_venue"
    assert (d.view()["verdict"], d.view()["state"]) == (expected, "not_compared")
    assert d.gates() == []
    d.svc.mark(d.id, "submittable")


def test_the_general_chinese_template_is_one_too(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR, paper_language="zh-CN")
    d.built(30)
    assert (d.svc.get(d.id).template, d.view()["verdict"]) == ("article-zh-cn", "general_template")


def test_an_own_template_that_is_not_marked_is_not_compared_until_it_is(draft: Callable[..., Draft]) -> None:
    _user_template("conf")
    d = draft(venue=ICLR, template="conf")
    d.built(10)
    d.svc.accept_review(d.id, reason="read by a colleague")
    view = d.view()
    assert (view["verdict"], view["template_layer"]) == ("template_not_linked", "user")
    assert d.gates() == []
    sha = get_template(d.ws, "conf").sha256
    set_venues(d.ws, "conf", [ICLR])
    assert get_template(d.ws, "conf").sha256 == sha  # the files that TeX reads are the same: no new build is asked for
    assert d.view()["verdict"] == "over" and d.gates() == ["pages_over_limit"]


def test_a_build_from_before_the_check_blocks_only_where_something_depends_on_it(draft: Callable[..., Draft]) -> None:
    _user_template("conf", venues=[ICLR])
    linked, general, blind = draft(venue=ICLR), draft(venue=ICLR), draft(venue=ICLR)
    linked.svc.set_format(linked.id, {"names": "print"})  # a limit can be compared
    general.svc.set_format(general.id, {"names": "print", "template": "article-en"})
    blind.svc.set_format(blind.id, {"template": "article-en"})  # nobody looked whether it shows the names
    for d in (linked, general, blind):
        d.built(facts=False, template_sha256=None)
        d.svc.accept_review(d.id, reason="read by a colleague")
        assert d.view()["verdict"] == "outdated"
    for d in (linked, general):
        d.svc.accept_format(d.id, "names_printed", reason="the final version")
    assert (linked.gates(), general.gates(), blind.gates()) == (["format_unchecked"], [], ["format_unchecked"])


def test_sections_that_do_not_count(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR, sections=["introduction", "ethics", "reproducibility-statement"])
    toml = d.svc.read_toml(d.id)
    names = ["reproducibility", "ethics"]
    assert uncounted_sections(toml, names) == ("ethics", "reproducibility-statement")
    assert uncounted_sections(toml, ["ethics"]) == ()  # a counted section follows it
    special = toml.model_copy(update={"sections": ["abstract", "introduction", "ethics", "acknowledgements"]})
    assert uncounted_sections(special, names) == ("ethics",)
    prepared = d.svc._prepare(d.svc.get(d.id), toml)
    main = prepared.generated["main.tex"]
    assert main.index("\\orangepart{back}") < main.index("sections/ethics") and main.count("\\orangepart{back}") == 1
    assert main.index("sections/introduction") < main.index("\\orangepart{back}")
    d.built(8)
    assert d.view()["uncounted"] == ["Ethics", "Reproducibility statement"]
    # the paper now counts everything: the pages of the last build are of another rule
    d.svc.set_format(d.id, {"page_limit": 20, "page_limit_counts": "all"})
    view = d.view()
    assert view["verdict"] == "outdated" and "pages" not in view  # nothing about the page of another template


# --- the self-check --------------------------------------------------------------------------------


def test_a_change_of_template_or_limit_keeps_the_self_check_a_change_of_venue_does_not(draft: Callable[..., Draft]) -> None:
    _user_template("conf")
    d = draft(venue=ICLR, template="article-en")
    d.built()
    d.reviewed()
    assert d.gates() == []
    d.svc.set_format(d.id, {"template": "conf"})
    assert d.gates() == ["build_outdated"]  # not review_outdated
    d.svc.set_format(d.id, {"page_limit": 8})
    assert d.gates() == ["build_outdated"]
    kept = d.events("paper.review_accepted")
    assert [(e["round"], e["items"], e["cause"]) for e in kept] == [(1, [], "format_changed")] * 2
    last = d.svc.get(d.id).last_review
    assert last is not None and (last["accepted"], last["accepted_reason"]) == ([], None)
    assert d.svc.get(d.id).history[-1]["data"]["cause"] == "format_changed"
    d.svc.set_format(d.id, {"venue": "venue/neurips"})
    assert "review_outdated" in d.gates() and len(d.events("paper.review_accepted")) == 2
    # once outdated, a new template does not bring it back
    d.svc.set_format(d.id, {"template": "article-en"})
    assert "review_outdated" in d.gates()


def _official(folder: Path) -> Path:
    """The template as an import leaves it: with the form of its title block, and tried."""
    (folder / "template.toml").write_text((folder / "template.toml").read_text("utf-8") + '\n[front]\nauthors = "article"\n', encoding="utf-8")
    trial = {"ok": True, "template_sha256": get_template(None, folder.name).sha256}
    (folder / "import.json").write_text(json.dumps({"trial": trial}), encoding="utf-8")
    return folder / "main.tex"


def test_a_line_that_is_changed_in_an_official_template_keeps_the_self_check(draft: Callable[..., Draft]) -> None:
    """Orange itself asks for it: the switch to the final version stands in the template's main.tex."""
    main = _official(_user_template("conf"))
    d = draft(template="conf")
    d.built()
    d.reviewed()
    assert d.gates() == []
    main.write_text(main.read_text("utf-8").replace("\\begin{document}", "\\conffinal\n\\begin{document}"), encoding="utf-8")
    assert d.gates() == ["template_not_ready"]  # not tried since: nothing is said of the self-check
    sha = get_template(None, "conf").sha256
    (main.parent / "import.json").write_text(json.dumps({"trial": {"ok": True, "template_sha256": sha}}), encoding="utf-8")
    assert d.gates() == ["build_outdated"]
    d.built(template_sha256=sha)
    assert d.gates() == []
    # also when the paper leaves a template that was changed and not tried
    main.write_text(main.read_text("utf-8") + "% one more\n", encoding="utf-8")
    d.svc.set_format(d.id, {"template": "article-en"})
    assert d.gates() == ["build_outdated"]


def test_open_blockers_stay_open_after_a_change_of_the_format(draft: Callable[..., Draft]) -> None:
    _user_template("conf")
    d = draft()
    d.built()
    d.reviewed("K1", "K2")
    d.svc.accept_review(d.id, items=["K1"], reason="K1 is wrong")
    for changes in ({"page_limit": 8}, {"template": "conf"}):
        d.svc.set_format(d.id, changes)
        assert d.gate("review_blockers")["items"] == ["K2"] and "review_outdated" not in d.gates()
    last = d.svc.get(d.id).last_review
    assert last is not None and (last["accepted"], last["accepted_reason"]) == (["K1"], "K1 is wrong")


def test_a_limit_that_is_removed_again_leaves_the_reviewed_file(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    d.built()
    d.reviewed()
    before = d.toml.read_bytes()
    for _ in range(2):
        d.svc.set_format(d.id, {"page_limit": 8})
        d.svc.set_format(d.id, {"page_limit": None})
    assert d.toml.read_bytes() == before and d.gates() == []


def test_a_hand_edit_is_not_hidden_behind_a_change_of_the_format(draft: Callable[..., Draft]) -> None:
    d = draft()
    d.built()
    d.reviewed()
    d.toml.write_text(d.toml.read_text("utf-8").replace("On limits", "On other things"), encoding="utf-8")
    d.svc.set_format(d.id, {"page_limit": 8})
    assert "review_outdated" in d.gates() and not d.events("paper.review_accepted")


# --- author names (§6c) ---------------------------------------------------------------------------------


def _place(code: str, number: int) -> NamePlace:
    return NamePlace(code=code, file="papers/W0001/sections/introduction.tex", line=number, hash=f"{number:064x}")


def test_names_follow_the_venue_until_the_paper_says_otherwise(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)

    def names() -> tuple[str, str, bool]:
        view = d.svc.detail(d.id)["author_names"]
        return view["setting"], view["case"], d.svc._prepare(d.svc.get(d.id), d.svc.read_toml(d.id)).omit_names

    plain = d.toml.read_bytes()
    assert names() == ("auto", "omitted_venue", True)
    d.svc.set_format(d.id, {"names": "print"})
    assert names() == ("print", "printed_blind", False) and 'names = "print"' in d.toml.read_text("utf-8")
    assert d.events("paper.updated")[-1]["format"] == {"names": "print"}
    d.svc.set_format(d.id, {"names": "auto"})  # the same as nothing: the line goes away again
    assert names() == ("auto", "omitted_venue", True) and d.toml.read_bytes() == plain
    d.svc.set_format(d.id, {"venue": "venue/jcp"})  # its profile does not say
    assert names() == ("auto", "printed", False)
    d.svc.set_format(d.id, {"venue": None, "names": "omit"})
    assert names() == ("omit", "omitted_own", True)
    with pytest.raises(ValidationFailed):
        d.svc.set_format(d.id, {"names": "hide"})
    d.toml.write_text(d.toml.read_text("utf-8").replace('"omit"', '"auto"'), encoding="utf-8")
    assert d.svc.read_toml(d.id).format.names is None


def test_a_paper_without_authors_still_needs_them_when_they_are_left_out(draft: Callable[..., Draft]) -> None:
    assert "authors" in draft(venue=ICLR, authors=[]).gates()


def test_printing_the_names_for_a_venue_that_reviews_blind_is_asked_about(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    d.reviewed()
    d.svc.set_format(d.id, {"names": "print"})
    assert d.gates() == ["names_printed", "build"]  # it does not wait for a build
    assert d.gate("names_printed")["items"] == ["International Conference on Learning Representations (ICLR)"]
    d.built(places=(_place("name_in_text", 1),))
    assert d.gates() == ["names_printed"]
    with pytest.raises(ValidationFailed):
        d.svc.accept_format(d.id, "names_printed", reason="  ")
    d.svc.accept_format(d.id, "names_printed", reason="the final\nversion")
    event = d.events("paper.format_accepted")[-1]
    assert event == {"gate": "names_printed", "reason": "the final version", "venue": ICLR, "names": "print"}
    assert d.gates() == [] and d.svc.detail(d.id)["author_names"]["accepted"]
    assert d.svc.get(d.id).history[-1]["data"] == {"gate": "names_printed", "reason": "the final version"}
    # for this venue: the next one is asked about again
    d.svc.set_format(d.id, {"venue": "venue/neurips"})
    assert "names_printed" in d.gates() and not d.svc.detail(d.id)["author_names"]["accepted"]


def test_places_that_show_who_the_authors_are_are_accepted_one_by_one(draft: Callable[..., Draft]) -> None:
    _user_template("conf", venues=[ICLR])
    d = draft(venue=ICLR)
    d.reviewed()
    one, two, hint = _place("name_in_text", 1), _place("name_in_metadata", 2), _place("link_may_identify", 3)
    with pytest.raises(ConflictError) as caught:
        d.svc.accept_format(d.id, "not_anonymous", reason="no build yet")
    assert caught.value.details == {"gate": "not_anonymous", "reason": "not_open"}
    d.built(11, places=(one, two, hint))
    assert d.gates() == ["pages_over_limit", "not_anonymous"] and d.gate("not_anonymous")["count"] == 2
    seen = d.svc.get(d.id).revision
    d.built(11, places=(one, two, hint))
    with pytest.raises(ConflictError, match="changed"):
        d.svc.accept_format(d.id, "not_anonymous", reason="both are fine", expected_revision=seen)
    d.svc.accept_format(d.id, "not_anonymous", reason="both are fine", expected_revision=d.svc.get(d.id).revision)
    # the other gate stays, and so does a refusal of what is not open
    assert d.gates() == ["pages_over_limit"]
    assert [(p["blocking"], p["accepted"]) for p in d.view()["places"]] == [(True, True), (True, True), (False, False)]
    for gate in ("not_anonymous", "names_printed"):
        with pytest.raises(ConflictError):
            d.svc.accept_format(d.id, gate, reason="again")
    assert d.events("paper.format_accepted")[-1]["places"] == [one.hash, two.hash]
    assert d.svc.get(d.id).history[-1]["data"]["places"] == 2  # a number, not the hashes
    # fewer places are still accepted, another one is not
    d.built(7, places=(one,))
    assert d.gates() == []
    d.built(7, places=(one, _place("name_on_page", 4)))
    assert d.gate("not_anonymous")["count"] == 1
    # a place that is no longer current blocks nothing by itself, and cannot be accepted
    d.svc.set_format(d.id, {"names": "print"})
    assert "not_anonymous" not in d.gates() and "places" not in d.view()


def test_a_paper_that_was_ready_before_this_keeps_its_status_until_its_next_build(draft: Callable[..., Draft]) -> None:
    """ICLR's profile did not say that it reviews blind when the paper was built: its PDF has the names."""
    d = draft(venue=ICLR)
    d.reviewed()
    pages = LayoutPages(total=14, main=7, with_references=12, text_end=7)
    d.built(format=LayoutFacts(pages=pages).model_dump(mode="json", exclude={"names", "names_in_pdf", "places", "more_places"}))
    d.status("submittable")
    detail = d.svc.detail(d.id)
    assert detail["status"] == "submittable" and [g["gate"] for g in detail["failing_gates"]] == ["format_unchecked"]
    assert detail["author_names"]["outdated"] and detail["format"]["verdict"] == "outdated"


def test_accepting_one_gate_leaves_the_other_accepted(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    d.reviewed()
    for names, gate in (("print", "names_printed"), ("omit", "not_anonymous")):
        d.svc.set_format(d.id, {"names": names})
        d.built(places=(_place("name_in_text", 1),) if names == "omit" else ())
        assert gate in d.gates()
        d.svc.accept_format(d.id, gate, reason="a reason")
    assert "not_anonymous" not in d.gates()
    d.svc.set_format(d.id, {"names": "print"})
    assert "names_printed" not in d.gates()
    assert set(d.svc.get(d.id).format_accepted or {}) == {"names_printed", "not_anonymous"}


def test_places_of_another_template_or_of_a_cancelled_paper_cannot_be_accepted(draft: Callable[..., Draft]) -> None:
    _user_template("conf")
    d = draft(venue=ICLR, template="article-en")
    d.built(places=(_place("name_in_text", 1),))
    d.svc.set_format(d.id, {"template": "conf"})  # the PDF is not that of this paper any more
    with pytest.raises(ConflictError) as caught:
        d.svc.accept_format(d.id, "not_anonymous", reason="of an old PDF")
    assert caught.value.details["reason"] == "not_open"
    d.svc.set_format(d.id, {"template": "article-en"})
    d.svc.mark(d.id, PaperAction.CANCEL)
    with pytest.raises(InvalidPaperTransition):
        d.svc.accept_format(d.id, "not_anonymous", reason="of a cancelled paper")
    assert d.events("paper.format_accepted") == []


def test_places_that_a_build_only_counted_are_accepted_by_their_number(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    d.reviewed()
    one = _place("name_in_text", 1)
    facts = LayoutFacts(pages=LayoutPages(total=14, main=7, with_references=12, text_end=7), names="omit", places=(one,), more_places=3)
    d.built(format=facts.model_dump(mode="json"))
    assert d.gate("not_anonymous")["count"] == 4
    d.svc.accept_format(d.id, "not_anonymous", reason="all of them")
    assert d.gates() == [] and d.events("paper.format_accepted")[-1]["more"] == 3
    assert d.svc.get(d.id).history[-1]["data"]["places"] == 4
    d.built(format=facts.model_copy(update={"more_places": 5}).model_dump(mode="json"))
    assert d.gate("not_anonymous")["count"] == 2
    # those that are not listed are hints only: the ones that block come first
    hint, new = _place("name_maybe", 2).model_copy(update={"author": 1, "count": 2}), _place("name_in_text", 3)
    d.built(format=facts.model_copy(update={"places": (new, hint), "more_places": 9}).model_dump(mode="json"))
    assert d.gate("not_anonymous")["count"] == 1
    assert [(p.get("name"), p.get("count")) for p in d.view()["places"]] == [(None, None), ("Ada Lovelace", 2)]


def test_a_change_of_the_names_alone_keeps_the_self_check(draft: Callable[..., Draft]) -> None:
    d = draft()
    d.built()
    d.reviewed()
    d.svc.set_format(d.id, {"names": "omit"})
    assert d.gates() == ["build_outdated"]
    assert d.svc.detail(d.id)["author_names"]["outdated"]
    d.built()
    assert d.gates() == [] and not d.svc.detail(d.id)["author_names"]["outdated"]


def test_a_template_that_hides_the_names_is_named_with_its_switch(draft: Callable[..., Draft]) -> None:
    folder = _user_template("conf")
    note = {"code": "switches", "items": ["3: %\\conffinal"]}
    trial = {"ok": True, "template_sha256": get_template(None, "conf").sha256}
    (folder / "import.json").write_text(json.dumps({"notes": [note], "trial": trial}), encoding="utf-8")
    d = draft(template="conf")
    pages = LayoutPages(total=14, main=7, with_references=12, text_end=7)
    d.built(format=LayoutFacts(pages=pages, names="print", names_in_pdf=False).model_dump(mode="json"))
    view = d.svc.detail(d.id)["author_names"]
    assert (view["case"], view["switches"], view["main"]) == ("hidden", note["items"], str(folder / "main.tex"))
    assert "not_anonymous" not in d.gates() and "names_printed" not in d.gates()
    d.built(format=LayoutFacts(pages=pages, names="print").model_dump(mode="json"))  # the PDF cannot be read
    assert d.svc.detail(d.id)["author_names"]["case"] == "printed"
    general = draft()  # the two general templates print them: what was not found there is a fault of the search
    general.built(format=LayoutFacts(pages=pages, names="print", names_in_pdf=False).model_dump(mode="json"))
    assert general.svc.detail(general.id)["author_names"]["case"] == "printed"


# --- a template that is gone, damaged or changed ------------------------------------------------------


def test_a_paper_whose_template_is_gone_still_opens_and_says_so(draft: Callable[..., Draft]) -> None:
    from orange_core.papers import reviewing

    folder = _user_template("conf", venues=[ICLR])
    d = draft(venue=ICLR)
    d.built(8)
    d.reviewed()
    d.svc.mark(d.id, "submittable")
    kept = folder.with_name("moved")
    folder.rename(kept)
    detail = d.svc.detail(d.id)
    assert [g["gate"] for g in detail["failing_gates"]] == ["template_missing"]
    assert detail["failing_gates"][0]["items"] == ["conf"]
    view = detail["format"]
    assert (view["template_layer"], view["verdict"], view["state"]) == (None, "template_missing", "failed")
    assert view["pages"]["main"] == 8  # the last build is what it was
    assert d.svc.ai_use_view(d.id)["disclosure_error"]["code"] == "papers.template_not_found"
    # no job starts, and no PDF made with another template is reviewed
    d.status("revising")
    for check in (d.svc.check_reviewable, d.svc.check_writable):
        with pytest.raises(TemplateNotFound):
            check(d.id)
    services: Any = type("S", (), {"workspace": d.ws, "venues": d.svc.venues})()
    assert reviewing._r_build_current(services, {"paper_id": d.id})["current"] is False
    # the same files again: everything is as it was
    kept.rename(folder)
    assert d.gates() == [] and reviewing._r_build_current(services, {"paper_id": d.id})["current"] is True


def test_a_damaged_template_and_one_for_another_language_have_their_own_gates(draft: Callable[..., Draft]) -> None:
    folder = _user_template("conf")
    d = draft(template="conf")
    d.built()
    d.svc.accept_review(d.id, reason="read by a colleague")
    spec = (folder / "template.toml").read_text("utf-8")
    (folder / "template.toml").write_text(spec + "\nwhat = 1\n", encoding="utf-8")
    assert d.gates() == ["template_invalid"]
    assert d.gate("template_invalid")["problem"] == {"reason": "field", "field": "bibliography.what"}
    with pytest.raises(TemplateInvalid):
        d.svc.check_writable(d.id)
    (folder / "template.toml").write_text(spec.replace('languages = ["en"]', 'languages = ["zh-CN"]'), encoding="utf-8")
    assert d.gate("template_language") == {"gate": "template_language", "items": ["conf"], "detail": "en"}
    assert (d.view()["verdict"], d.view()["detail"]) == ("template_language", "en")


def _gone(style: Path) -> None:
    style.unlink()


def _link(style: Path) -> None:
    outside = style.parents[2] / "outside.sty"
    outside.write_text("% from another place\n", encoding="utf-8")
    style.unlink()
    style.symlink_to(outside)


@pytest.mark.parametrize(
    ("damage", "en", "zh"),
    [
        (_gone, "own.sty is listed in its template.toml, but is not there", "列出的 own.sty 不存在"),
        (_link, "a link to another place", "指向别处的链接"),
        (lambda f: f.write_bytes(b"% J\xf6rg\n"), "own.sty, line 1: the file is not UTF-8 text", "own.sty 第 1 行：文件不是 UTF-8 文本"),
        (lambda f: f.write_text("%\n\\openin5=x\n"), "own.sty, line 2: \\openin is not allowed", "模板里不允许使用 \\openin"),
        (lambda f: (f.parent / "main.tex").unlink(), "main.tex is missing or cannot be read", "main.tex 不存在或无法读取"),
        (lambda f: (f.parent / "main.tex").write_text("x"), "its main file lacks @@ORANGE_HEADER@@", "主文件里缺少 @@ORANGE_HEADER@@"),
        (lambda f: (f.parent / "template.toml").write_text("id = "), "its template.toml cannot be read", "template.toml 无法读取"),
    ],
)
def test_a_template_that_no_build_can_use_is_refused_before_a_model_is_paid(
    draft: Callable[..., Draft], damage: Callable[[Path], Any], en: str, zh: str
) -> None:
    from orange_core.i18n import t

    style = _style_file(_user_template("conf"))
    d = draft(template="conf")
    d.svc.check_writable(d.id)
    d.status("drafting")
    damage(style)
    for check in (d.svc.check_writable, d.svc.check_reviewable):
        with pytest.raises(TemplateInvalid) as caught:
            check(d.id)
    # its page says the same, before the first build too; what needs the template is not called checked
    problem = d.gate("template_invalid")["problem"]
    assert problem | {"template": "conf"} == dict(caught.value.details) and "sources" not in d.gates()
    for locale, words in (("en", en), ("zh-CN", zh)):
        assert words in t(f"errors.papers.template_invalid.reason.{problem['reason']}", locale, **problem)
    view = d.view()
    assert (view["verdict"], view["state"], view["problem"]) == ("template_invalid", "failed", problem)
    assert "pages" not in view
    # the build of a user who tries anyway names the file
    if "own.sty" in en:
        (error,) = [e for e in d.svc.build(d.id).errors if e.stage == "sanitize"]
        assert (error.file, error.code.startswith("template_")) == ("template:conf/own.sty", True)


def test_a_listed_file_that_is_no_tex_must_be_there_too(draft: Callable[..., Draft]) -> None:
    folder = _user_template("conf")
    spec = (folder / "template.toml").read_text("utf-8")
    (folder / "template.toml").write_text(spec.replace("files = [", 'files = ["conf.bst", ', 1), encoding="utf-8")
    with pytest.raises(TemplateInvalid) as caught:
        get_template(None, "conf").check()
    assert (caught.value.details["reason"], caught.value.details["file"]) == ("file_missing", "conf.bst")


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file permissions")
def test_an_unreadable_folder_concerns_only_the_papers_that_use_it(draft: Callable[..., Draft]) -> None:
    other, mine = _user_template("other"), _user_template("mine")
    d, own = draft(), draft(template="mine")
    d.built()
    for folder in (other, mine, other.parent):
        folder.chmod(0)
        try:
            assert "article-en" in {t.id for t in list_templates(d.ws)}
            assert d.view()["verdict"] == "no_venue" and draft()
            expected = {other: None, mine: "template_invalid", other.parent: "template_missing"}[folder]
            assert (own.view() or {}).get("verdict") == expected
            assert expected is None or expected in own.gates()
        finally:
            folder.chmod(0o755)


def test_a_changed_class_file_asks_for_another_build(draft: Callable[..., Draft]) -> None:
    style = _style_file(_user_template("conf"))
    d = draft(template="conf")
    d.built()
    d.svc.accept_review(d.id, reason="read by a colleague")
    assert d.gates() == []
    style.write_text("% two\n", encoding="utf-8")
    assert d.gates() == ["build_outdated"]
    # a build that did not record the template says nothing about it
    d.built(template_sha256=None)
    assert d.gates() == []


# --- whose official template ---------------------------------------------------------------------------


def test_official_templates_of_a_venue(workspace: Workspace) -> None:
    _user_template("conf-2026", venues=[ICLR])
    _user_template("conf-2027", venues=[ICLR, "venue/neurips"])
    _user_template("conf-zh", venues=[ICLR], language="zh-CN")
    ids = lambda *a, **k: [t.id for t in venue_templates(workspace, *a, **k)]  # noqa: E731
    assert ids(ICLR, "en") == ["conf-2027", "conf-2026"]  # the later one is the automatic choice
    assert ids(ICLR, "en", named="conf-2026") == ["conf-2026", "conf-2027"]
    assert ids(ICLR, "zh-CN") == ["conf-zh"] and ids("venue/jcp", "en") == []
    assert default_template_id("en", None, workspace, ICLR) == "conf-2027"
    assert default_template_id("en", None, workspace, None) == "article-en"
    # only the user's own ones are changed, and only that line
    path = home_paths().root / "templates/conf-2027/template.toml"
    before = path.read_text("utf-8")
    changed = set_venues(workspace, "conf-2027", ["venue/jcp", "venue/jcp"])
    assert changed.as_json()["venues"] == ["venue/jcp"]
    assert [a for a, b in zip(before.splitlines(), path.read_text("utf-8").splitlines(), strict=True) if a != b] == [
        f'venues = ["{ICLR}", "venue/neurips"]'
    ]
    set_venues(workspace, "conf-2027", [])
    assert "venues" not in path.read_text("utf-8")
    # what the file may not say is refused before it is written
    before = path.read_text("utf-8")
    with pytest.raises(TemplateInvalid):
        set_venues(workspace, "conf-2027", [ICLR, "ICLR 2027"])
    assert path.read_text("utf-8") == before
    # a template of the project is shared with others: nothing is written there
    shared = workspace.root / ".orange/templates/shared"
    shutil.copytree(path.parent, shared)
    spec = (shared / "template.toml").read_text("utf-8").replace('id = "conf-2027"', 'id = "shared"')
    (shared / "template.toml").write_text(spec, encoding="utf-8")
    for name in ("article-en", "gone", "shared"):
        with pytest.raises(TemplateNotFound):
            set_venues(workspace, name, [ICLR])
    assert (shared / "template.toml").read_text("utf-8") == spec
    assert {t.id for t in list_templates(workspace)} >= {"article-en", "conf-2026"}


# --- events -----------------------------------------------------------------------------------------------


def test_old_events_and_the_shape_of_the_new_ones(draft: Callable[..., Draft]) -> None:
    from orange_core.papers.event_payloads import PaperReviewAcceptedData, PaperUpdatedData

    d = draft()
    created = d.events("paper.created")[0]
    assert "format" not in created  # only when something is set: an older Orange reads the log as before
    assert pevents.build_record({"ok": True, "stage": "done"}).template_sha256 is None  # type: ignore[union-attr]
    d.built()
    d.reviewed()
    d.svc.set_format(d.id, {"page_limit": 8})
    updated = PaperUpdatedData.model_validate(d.events("paper.updated")[-1])
    assert updated.format is not None and updated.format.page_limit == 8
    assert PaperReviewAcceptedData.model_validate(d.events("paper.review_accepted")[0]).cause == "format_changed"
    d.toml.write_text(d.toml.read_text("utf-8").split("[format]")[0], encoding="utf-8")
    d.svc.read_toml(d.id)
    assert d.svc.get(d.id).format is None
    assert d.events("paper.updated")[-1]["changed"] == ["format.page_limit", "format.page_limit_counts"]


def test_settings_of_a_newer_orange_do_not_keep_the_paper_from_opening(draft: Callable[..., Draft]) -> None:
    d = draft(venue=ICLR)
    d.built()
    d.svc.set_format(d.id, {"page_limit": 8})
    newer = d.events("paper.updated")[-1] | {"format": {"page_limit": 8, "what": "is this"}}
    d.commit("paper.updated", newer)
    d.toml.write_text(d.toml.read_text("utf-8") + 'what = "is this"\n', encoding="utf-8")
    detail = d.svc.detail(d.id)
    assert detail["toml_error"]["code"] == "papers.config_invalid" and detail["format"]["verdict"] == "general_template"


def test_what_was_hashed_and_checked_is_what_is_built(draft: Callable[..., Draft]) -> None:
    from orange_core.papers.build import materialize

    style = _style_file(_user_template("conf"))
    d = draft(template="conf")
    prepared = d.svc._prepare(d.svc.get(d.id), d.svc.read_toml(d.id))
    sha = prepared.template.sha256
    style.write_text("% replaced while the build prepares\n", encoding="utf-8")
    assert (materialize(prepared) / "own.sty").read_text("utf-8") == "% one\n"
    assert prepared.template.sha256 == sha


# --- with TeX -----------------------------------------------------------------------------------------------


@needs_tex
def test_the_next_build_reopens_a_submittable_paper_when_its_class_file_changed(draft: Callable[..., Draft]) -> None:
    style = _style_file(_user_template("conf", venues=[ICLR]))
    d = draft(venue=ICLR, sections=["introduction", "ethics"])
    first = d.svc.build(d.id)
    assert first.ok and first.template_sha256 and first.format is not None
    assert first.format.pages.uncounted == ("ethics",)
    d.svc.accept_review(d.id, reason="read by a colleague")
    d.status("built")
    assert d.view()["verdict"] == "within"
    d.svc.mark(d.id, "submittable")
    assert d.svc.build(d.id).ok and d.svc.get(d.id).status == "submittable"  # nothing changed
    style.write_text("% two\n", encoding="utf-8")
    assert [g["gate"] for g in d.svc.detail(d.id)["failing_gates"]] == ["build_outdated"]
    again = d.svc.build(d.id)
    assert again.ok and again.sources_sha256 == first.sources_sha256 and again.template_sha256 != first.template_sha256
    assert d.svc.get(d.id).status != "submittable" and d.gates() == []


@needs_tex
def test_a_section_that_does_not_count_is_not_in_the_main_text(draft: Callable[..., Draft]) -> None:
    _user_template("conf", venues=[ICLR])
    d = draft(venue=ICLR, sections=["introduction", "ethics"])
    (d.folder / "sections/ethics.tex").write_text("\\clearpage\n\\section{Ethics}\nWords.\n", encoding="utf-8")
    pages = d.svc.build(d.id).format.pages  # type: ignore[union-attr]
    assert (pages.main, pages.with_references, pages.total) == (1, 2, 2)
    # the break at the end of the main text instead, and a table at the top of the next page
    with (d.folder / "sections/introduction.tex").open("a", encoding="utf-8") as intro:
        intro.write("\n\\clearpage\n")
    table = "\\begin{table}[t]\\centering x\\caption{T}\\end{table}"
    (d.folder / "sections/ethics.tex").write_text(f"\\section{{Ethics}}\nWords.\n{table}\n", encoding="utf-8")
    pages = d.svc.build(d.id).format.pages  # type: ignore[union-attr]
    assert (pages.main, pages.text_end, pages.with_references, pages.total) == (1, 1, 2, 2)
    d.svc.set_format(d.id, {"venue": "venue/neurips", "template": "conf"})
    pages = d.svc.build(d.id).format.pages  # type: ignore[union-attr]
    assert (pages.main, pages.uncounted) == (2, ())


# --- the jobs --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gate", "en", "zh"),
    [
        (
            {"gate": "pages_over_limit", "count": 11, "limit": 9, "counts": "main_text", "own": False, "items": ["ICLR"]},
            "the main text (with figures and tables) has 11 pages, ICLR allows 9",
            "ICLR 最多 9 页",
        ),
        (
            {"gate": "template_invalid", "items": ["conf"], "problem": {"reason": "file_missing", "file": "own.sty"}},
            "the template conf cannot be used: own.sty is listed in its template.toml",
            "template.toml 里列出的 own.sty 不存在",
        ),
        ({"gate": "template_language", "items": ["conf"], "detail": "zh-CN"}, "papers in Simplified Chinese", "不支持简体中文论文"),
        ({"gate": "authors"}, "no author", "作者"),
    ],
)
def test_the_reports_of_the_jobs_say_what_fails_in_the_format(gate: dict[str, Any], en: str, zh: str) -> None:
    from orange_core.papers.review_report import render_review_report
    from orange_core.papers.writing_report import render_write_report

    for locale, words in (("en", en), ("zh-CN", zh)):
        settings = {"paper_id": "W1", "locale": locale, "sections": [], "dir": "papers/W1"}
        for render in (render_write_report, render_review_report):
            (line,) = [x for x in render(settings, "job", {"checks": {"gates": [gate]}}).splitlines() if words in x]
            assert line.startswith("- ") and "{" not in line


async def ask_the_fixer(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the writing job asks a model after a build with these errors (the values of each prompt)."""
    from types import SimpleNamespace

    from orange_core.papers import writing

    asked: list[dict[str, Any]] = []
    settings = {"dir": "papers/W0001", "sections": [["method", "Method"]], "template_files": ["main.tex", "own.cls"]}

    async def nothing(*_a: Any, **_k: Any) -> None: ...

    async def step(name: str, *_a: Any, **_k: Any) -> Any:
        return {"ok": False, "errors": errors} if name.endswith(":build") else {"sections/method.tex": "x", "blocked": "test"}

    async def llm(_name: str, _role: str, _prompt: str, values: dict[str, Any], *_a: Any, **_k: Any) -> dict[str, Any]:
        asked.append(values)
        return {"error": {"code": "test"}}

    acc = SimpleNamespace(settings=settings, fix_round=0, builds=[], fixes=[])
    run: Any = SimpleNamespace(s=None, acc=acc, control=nothing, progress=nothing, step=step, llm=llm,
                               agent=lambda *_a, **_k: {}, idem=lambda *a: ":".join(a))  # fmt: skip

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writing, "_paper_block", lambda _st: "")
        patch.setattr(writing, "_evidence_block", lambda _e: "")
        patch.setattr(writing, "_references_block", lambda _e: "")
        await writing._build_phase(run, {})
    assert len(acc.builds) == 1
    return asked


@pytest.mark.parametrize(("broken", "asked"), [("own.cls", 0), ("papers/W0001/main.tex", 0), (None, 1)])
async def test_no_model_is_asked_to_repair_a_template(broken: str | None, asked: int) -> None:
    section = {"stage": "compile", "code": "undefined_command", "file": "papers/W0001/sections/method.tex", "line": 1}
    assert len(await ask_the_fixer([section, *([section | {"file": broken}] if broken else [])])) == asked
