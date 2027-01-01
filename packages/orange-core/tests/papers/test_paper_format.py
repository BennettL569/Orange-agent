"""Venue, template and page limit of a paper (docs/dev/WRITING.md §6a): ``set_format``, the gates and the
self-check that stays, official templates, a template that is gone or changed. Builds are recorded without TeX;
two tests at the end build."""

from __future__ import annotations

import json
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
    TemplateInvalid,
    TemplateLanguageMismatch,
    TemplateNotFound,
    TomlNotEditable,
)
from orange_core.papers.model import LayoutFacts, LayoutPages
from orange_core.papers.states import InvalidPaperTransition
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

    def built(self, main: int | None = 7, *, facts: bool = True, **extra: Any) -> None:
        """Record a successful build of the current sources: ``main`` pages of main text, 12 with references, 14."""
        prepared = self.svc._prepare(self.svc.get(self.id), self.svc.read_toml(self.id))
        pages = LayoutPages(total=14, main=main, with_references=12, text_end=main, used=0.4, uncounted=prepared.uncounted)
        data = {"ok": True, "stage": "done", "template": prepared.template.id, "pages": 14,
                "sources_sha256": prepared.sources_sha256, "template_sha256": prepared.template.sha256}  # fmt: skip
        if facts:
            data["format"] = LayoutFacts(pages=pages).model_dump(mode="json")
        self.commit("paper.built", data | extra)
        self.status("built")

    def status(self, to: str) -> None:
        self.commit("paper.status_changed", {"from": self.svc.get(self.id).status, "to": to, "action": "test"})

    def reviewed(self) -> None:
        prepared = self.svc._prepare(self.svc.get(self.id), self.svc.read_toml(self.id))
        self.commit("paper.reviewed", {"round": 1, "blockers": 0, "open_blockers": [], "sources_sha256": prepared.sources_sha256})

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
    # a figure that stands later than the text
    d.built(10, format=LayoutFacts(pages=LayoutPages(total=14, main=10, with_references=12, text_end=9)).model_dump())
    assert d.view()["text_within"] is True
    # an own limit for this paper, then within; the change of the limit alone asks for another build
    d.svc.set_format(d.id, {"page_limit": 10})
    assert d.gates() == ["build_outdated"]
    d.built(10)
    view = d.view()
    assert (view["state"], view["limit"], view["own_limit"], view["profile_limit"]) == ("passed", 10, True, 9)
    assert d.svc.mark(d.id, "submittable").status == "submittable"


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


def test_a_build_from_before_the_check_blocks_only_where_a_limit_can_be_compared(draft: Callable[..., Draft]) -> None:
    _user_template("conf", venues=[ICLR])
    linked, general = draft(venue=ICLR), draft(venue=ICLR, template="article-en")
    for d in (linked, general):
        d.built(facts=False, template_sha256=None)
        d.svc.accept_review(d.id, reason="read by a colleague")
        assert d.view()["verdict"] == "outdated"
    assert linked.gates() == ["format_unchecked"]
    assert general.gates() == []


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


def test_a_hand_edit_is_not_hidden_behind_a_change_of_the_format(draft: Callable[..., Draft]) -> None:
    d = draft()
    d.built()
    d.reviewed()
    d.toml.write_text(d.toml.read_text("utf-8").replace("On limits", "On other things"), encoding="utf-8")
    d.svc.set_format(d.id, {"page_limit": 8})
    assert "review_outdated" in d.gates() and not d.events("paper.review_accepted")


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
    assert detail["format"]["template_layer"] is None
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
    assert d.gates() == ["template_invalid"] and d.gate("template_invalid")["detail"]
    with pytest.raises(TemplateInvalid):
        d.svc.check_writable(d.id)
    (folder / "template.toml").write_text(spec.replace('languages = ["en"]', 'languages = ["zh-CN"]'), encoding="utf-8")
    assert d.gate("template_language") == {"gate": "template_language", "items": ["conf"], "detail": "en"}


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
    for name in ("article-en", "gone"):
        with pytest.raises(TemplateNotFound):
            set_venues(workspace, name, [ICLR])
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
    d.svc.set_format(d.id, {"venue": "venue/neurips", "template": "conf"})
    pages = d.svc.build(d.id).format.pages  # type: ignore[union-attr]
    assert (pages.main, pages.uncounted) == (2, ())


# --- the writing job ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("broken", "asked"), [("own.cls", 0), ("papers/W0001/main.tex", 0), (None, 1)])
async def test_no_model_is_asked_to_repair_a_template(broken: str | None, asked: int) -> None:
    from types import SimpleNamespace

    from orange_core.papers import writing

    calls: list[str] = []
    section = {"stage": "compile", "code": "undefined_command", "file": "papers/W0001/sections/method.tex", "line": 1}
    errors = [section, *([section | {"file": broken}] if broken else [])]
    settings = {"dir": "papers/W0001", "sections": [["method", "Method"]], "template_files": ["main.tex", "own.cls"]}

    async def nothing(*_a: Any, **_k: Any) -> None: ...

    async def step(name: str, *_a: Any, **_k: Any) -> Any:
        return {"ok": False, "errors": errors} if name.endswith(":build") else {"sections/method.tex": "x", "blocked": "test"}

    async def llm(name: str, *_a: Any, **_k: Any) -> dict[str, Any]:
        calls.append(name)
        return {"error": {"code": "test"}}

    acc = SimpleNamespace(settings=settings, fix_round=0, builds=[], fixes=[])
    run: Any = SimpleNamespace(s=None, acc=acc, control=nothing, progress=nothing, step=step, llm=llm,
                               agent=lambda *_a, **_k: {}, idem=lambda *a: ":".join(a))  # fmt: skip

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writing, "_paper_block", lambda _st: "")
        patch.setattr(writing, "_evidence_block", lambda _e: "")
        patch.setattr(writing, "_references_block", lambda _e: "")
        await writing._build_phase(run, {})
    assert len(calls) == asked and len(acc.builds) == 1
