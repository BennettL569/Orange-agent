"""Paper projects: creation, paper.toml (file authority, validation, sync), authors (never Orange or an
LLM), the papers slice, status actions and gates, the writing hooks and the AI-use ledger."""

from __future__ import annotations

import json
import tomllib
from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.experiments.errors import ExperimentNotFound, RunNotCitable, RunNotFound
from orange_core.i18n import t
from orange_core.papers import (
    AiAuthorForbidden,
    GeneratedFigureForbidden,
    InvalidPaperTransition,
    PaperConfigInvalid,
    PaperLanguageUnsupported,
    PaperNotFound,
    PaperPrefixInvalid,
    PaperService,
    SectionInvalid,
    TemplateLanguageMismatch,
    TemplateNotFound,
    ai_author_reason,
    normalize_paper_id,
)
from orange_core.papers.model import DEFAULT_SECTIONS, PaperType
from orange_core.points import PointNotFound
from orange_core.venues.errors import VenueNotFound
from orange_core.workspace import Workspace, open_workspace


@pytest.fixture
def svc(workspace: Workspace) -> PaperService:
    return PaperService(workspace)


def test_create_writes_the_project(svc: PaperService, workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    paper = svc.create(
        title="  Graph   transfer for molecules ",
        type="empirical",
        venue="venue/neurips",
        points=[paper_ws["point"].lower()],
        experiments=[paper_ws["experiment"]],
        authors=[
            {"name": "Ada Lovelace", "affiliation": "Analytical Engines Ltd", "corresponding": True},
            "Claude Shannon",
        ],
        keywords=["graphs", "transfer"],
        actor=Actor.user("cli"),
    )
    assert paper.id == "W0001" and paper.dir == "papers/W0001-neurips" and paper.status == "draft"
    assert (
        paper.title == "Graph transfer for molecules"
        and paper.template == "article-en"
        and paper.authors == 2
    )
    folder = workspace.root / paper.dir
    names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert names == sorted(
        ["paper.toml", "outline.md", "orange-values.tex", "values.json"]
        + [f"sections/{s}.tex" for s in DEFAULT_SECTIONS[PaperType.EMPIRICAL]]
    )
    data = tomllib.loads((folder / "paper.toml").read_text(encoding="utf-8"))
    assert (
        data["id"] == "W0001" and data["venue"] == "venue/neurips" and data["points"] == [paper_ws["point"]]
    )
    assert [a["name"] for a in data["authors"]] == ["Ada Lovelace", "Claude Shannon"]
    assert (folder / "paper.toml").read_text(encoding="utf-8").startswith("# ")  # localized header
    intro = (folder / "sections/introduction.tex").read_text(encoding="utf-8")
    assert (
        "\\section{Introduction}\\label{sec:introduction}" in intro
        and "[@citekey]" in intro
        and "\\todo{" in intro
    )
    assert "\\section" not in (folder / "sections/abstract.tex").read_text(encoding="utf-8")
    assert "confirm-outline" in (folder / "outline.md").read_text(encoding="utf-8")
    # the for-paper run of the point is already a value
    values = json.loads((folder / "values.json").read_text(encoding="utf-8"))
    assert {v["run"] for v in values["values"]} == {paper_ws["for_paper"]}
    # the build folder stays out of git; a second paper gets the next id
    assert "papers/*/build/" in workspace.paths.gitignore.read_text(encoding="utf-8")
    second = svc.create(title="Second", type="survey")
    assert second.id == "W0002" and second.dir == "papers/W0002"
    assert [p.id for p in svc.list()] == ["W0001", "W0002"]


def test_create_in_chinese_with_its_own_prefix(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="图神经网络迁移", type="theory", paper_language="zh", prefix="th")
    assert paper.id == "TH0001" and paper.paper_language == "zh-CN" and paper.template == "article-zh-cn"
    folder = workspace.root / paper.dir
    intro = (folder / "sections/introduction.tex").read_text(encoding="utf-8")
    assert "\\section{引言}" in intro and "用简体中文撰写" in intro
    assert [s.name for s in sorted((folder / "sections").iterdir())] == sorted(
        f"{s}.tex" for s in DEFAULT_SECTIONS[PaperType.THEORY]
    )
    assert svc.get("th1").id == "TH0001" and normalize_paper_id("w12") == "W0012"


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"prefix": "P"}, PaperPrefixInvalid),
        ({"prefix": "W1"}, PaperPrefixInvalid),
        ({"paper_language": "de"}, PaperLanguageUnsupported),
        ({"venue": "venue/nope"}, VenueNotFound),
        ({"template": "no-such-template"}, TemplateNotFound),
        ({"template": "article-zh-cn", "paper_language": "en"}, TemplateLanguageMismatch),
        ({"points": ["P0099"]}, PointNotFound),
        ({"experiments": ["E0099"]}, ExperimentNotFound),
        ({"runs": ["R0099"]}, RunNotFound),
    ],
)
def test_create_refusals(
    svc: PaperService, workspace: Workspace, kwargs: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        svc.create(title="T", **kwargs)
    assert not list(workspace.paths.papers.glob("W*")) and svc.list() == []


def test_void_runs_cannot_be_listed(svc: PaperService, paper_ws: dict[str, Any]) -> None:
    with pytest.raises(RunNotCitable):
        svc.create(title="T", runs=[paper_ws["void"]])


@pytest.mark.parametrize(
    "name",
    ["Orange", "orange agent", "Orange Research Agent", "ChatGPT", "GPT-4o", "claude", "Claude 3.5 Sonnet",
     "anthropic:claude-sonnet-4", "Gemini", "DeepSeek-V3", "Qwen2.5", "通义千问", "文心一言", "AI Assistant",
     "Research Agent", "LLM", "大语言模型", "豆包", "Claude Sonnet", "Claude Opus", "Gemini Pro", "Gemini Ultra",
     "Mistral Large", "Qwen Max", "Kimi Chat", "Llama Team", "Grok Beta", "GPT Turbo", "DeepSeek Coder"],
)  # fmt: skip
def test_ai_systems_are_never_authors(svc: PaperService, name: str) -> None:
    assert ai_author_reason(name) is not None
    with pytest.raises(AiAuthorForbidden) as info:
        svc.create(title="T", authors=[name])
    assert info.value.details["name"]
    assert t("errors.papers.ai_author_forbidden", "zh-CN", name=name).startswith("“")


@pytest.mark.parametrize(
    "name",
    ["Claude Shannon", "Hannah Orange", "Grace Hopper", "张三", "Kimi Räikkönen", "Ada Lovelace", "Max Claude",
     "Mini Driver", "Phi Nguyen"],
)  # fmt: skip
def test_people_are_authors(name: str) -> None:
    assert ai_author_reason(name) is None


def test_hand_edits_of_paper_toml_are_synced_and_validated(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="Old title", authors=["Ada Lovelace"])
    path = workspace.root / paper.dir / "paper.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('title = "Old title"', 'title = "New title"'), encoding="utf-8")
    toml = svc.read_toml(paper.id)
    assert toml.title == "New title" and svc.get(paper.id).title == "New title"
    events = [e for e in workspace.events.read_all() if e.type == "paper.updated"]
    assert len(events) == 1 and events[0].data["changed"] == ["title"]
    svc.read_toml(paper.id)  # unchanged: no second event
    assert len([e for e in workspace.events.read_all() if e.type == "paper.updated"]) == 1
    # an AI author added by hand is refused on read
    path.write_text(text.replace('name = "Ada Lovelace"', 'name = "ChatGPT"'), encoding="utf-8")
    with pytest.raises(AiAuthorForbidden):
        svc.read_toml(paper.id)
    for broken in (
        text.replace('type = "empirical"', 'type = "novel"'),
        text + '\ntittle = "typo"\n',
        text.replace('id = "W0001"', 'id = "W0042"'),
    ):
        path.write_text(broken, encoding="utf-8")
        with pytest.raises(PaperConfigInvalid) as info:
            svc.read_toml(paper.id)
        assert info.value.details["path"] == f"{paper.dir}/paper.toml"
    path.write_text("not = [toml", encoding="utf-8")
    with pytest.raises(PaperConfigInvalid):
        svc.read_toml(paper.id)
    assert "toml_error" in svc.detail(paper.id)


def test_paper_updated_names_all_toml_keys_and_replays_older_events(
    svc: PaperService, workspace: Workspace
) -> None:
    from orange_core.events import Actor, NewEvent

    paper = svc.create(title="Paper", authors=["Ada Lovelace"])
    path = workspace.root / paper.dir / "paper.toml"
    base = path.read_text(encoding="utf-8")

    # 1. adding [disclosure] ai_text_rewritten_on and statement records both names and the date value
    path.write_text(
        base + '\n[disclosure]\nai_text_rewritten_on = 2026-12-29\nstatement = "Rewritten by authors."\n',
        encoding="utf-8",
    )
    svc.read_toml(paper.id)
    ev = [e for e in workspace.events.read_all() if e.type == "paper.updated"][-1]
    assert ev.data["changed"] == ["disclosure.ai_text_rewritten_on", "disclosure.statement"]
    assert ev.data["disclosure"]["ai_text_rewritten_on"] == "2026-12-29"
    assert ev.data["disclosure"]["statement"] == "Rewritten by authors."

    # 2. [review], keywords, appendix, values, and author details (without storing author names)
    edited = path.read_text(encoding="utf-8")
    edited = edited.replace('name = "Ada Lovelace"', 'name = "Grace Hopper"')
    edited = edited.replace("keywords = []", 'keywords = ["graphs"]')
    edited = edited.replace("appendix = []", 'appendix = ["extra"]')
    edited = edited.replace("max_rounds = 2", "max_rounds = 4")
    edited = edited.replace("panel = false", "panel = true")
    edited += '\n[values."R0001.acc"]\nprecision = 2\n'
    path.write_text(edited, encoding="utf-8")
    svc.read_toml(paper.id)
    ev = [e for e in workspace.events.read_all() if e.type == "paper.updated"][-1]
    assert set(ev.data["changed"]) == {
        "appendix",
        "authors",
        "keywords",
        "review.max_rounds",
        "review.panel",
        "values",
    }
    assert "Grace Hopper" not in str(ev.data)
    assert workspace.rebuild_state().papers[paper.id] == svc.get(paper.id)

    # 3. older paper.created event without the new fields still replays and detects new disclosure edits
    legacy_dir = workspace.root / "papers" / "W0099"
    legacy_dir.mkdir(parents=True)
    legacy_toml = base.replace(f'id = "{paper.id}"', 'id = "W0099"')
    (legacy_dir / "paper.toml").write_text(legacy_toml, encoding="utf-8")
    workspace.commit(
        NewEvent(
            type="paper.created",
            actor=Actor.user(),
            subject="W0099",
            data={
                "display_id": "W0099",
                "dir": "papers/W0099",
                "title": "Paper",
                "type": "empirical",
                "paper_language": "en",
                "venue": None,
                "template": paper.template,
                "points": [],
                "experiments": [],
                "runs": [],
                "authors": 1,
                "toml_sha256": "old-digest",
            },
        )
    )
    rebuilt = workspace.rebuild_state().papers["W0099"]
    assert rebuilt.id == "W0099"
    # settings the old event did not record cannot be compared: unchanged ones are not named
    (legacy_dir / "paper.toml").write_text(
        legacy_toml.replace("keywords = []", 'keywords = ["old"]').replace("max_rounds = 2", "max_rounds = 3")
        + "\n[disclosure]\nai_text_rewritten_on = 2026-12-29\nstatement = \"Kept.\"\n",
        encoding="utf-8",
    )
    svc.read_toml("W0099")
    ev = [e for e in workspace.events.read_all() if e.type == "paper.updated" and e.subject == "W0099"][-1]
    assert ev.data["changed"] == ["disclosure.ai_text_rewritten_on"]
    assert ev.data["disclosure"]["ai_text_rewritten_on"] == "2026-12-29"


def test_cancelled_and_archived_papers_omit_policy_failing_gates(
    svc: PaperService, workspace: Workspace
) -> None:
    """Cancelled and archived papers cannot be marked submittable, so detail() omits policy gates."""
    from datetime import date

    from orange_core.venues.own import save_profile

    save_profile(
        svc.venues,
        "workspace",
        {
            "id": "venue/strict",
            "kind": "venue",
            "name": "Strict",
            "venue_type": "journal",
            "scope": {"summary": "Strict."},
            "ai_policy": {"summary": "No AI text.", "ai_text_allowed": False},
        },
        expected_revision=None,
        today=date(2026, 12, 29),
    )
    svc.venues.reload()

    # (a) missing venue profile
    p_missing = svc.create(title="Missing profile", authors=["Ada Lovelace"])
    path = workspace.root / p_missing.dir / "paper.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            f'id = "{p_missing.id}"', f'id = "{p_missing.id}"\nvenue = "tier/nope"', 1
        ),
        encoding="utf-8",
    )
    assert svc.detail(p_missing.id)["failing_gates"] == [{"gate": "venue_profile_missing", "items": ["tier/nope"]}]
    svc.mark(p_missing.id, "cancel")
    assert "failing_gates" not in svc.detail(p_missing.id)
    svc.mark(p_missing.id, "archive")
    assert "failing_gates" not in svc.detail(p_missing.id)

    # (b) banning venue with AI-written section
    p_banned = svc.create(title="Banned venue", venue="venue/strict", authors=["Ada Lovelace"])
    svc.record_ai_use(p_banned.id, target="section", ref="sections/introduction.tex", model="demo")
    assert svc.detail(p_banned.id)["failing_gates"] == [{"gate": "ai_text_prohibited", "items": ["introduction"]}]
    svc.mark(p_banned.id, "cancel")
    assert "failing_gates" not in svc.detail(p_banned.id)
    svc.mark(p_banned.id, "archive")
    assert "failing_gates" not in svc.detail(p_banned.id)


def _own_outline(workspace: Workspace, paper: Any) -> None:
    """The author's own outline.md (the untouched scaffold cannot be confirmed)."""
    (workspace.root / paper.dir / "outline.md").write_text("# Outline\n- one point\n", encoding="utf-8")


def test_slice_survives_a_rebuild(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    _own_outline(workspace, paper)
    svc.mark(paper.id, "confirm-outline")
    svc.mark(paper.id, "cancel", reason="wrong venue")
    before = svc.get(paper.id)
    assert before.status == "cancelled" and before.status_before == "outline_confirmed"
    state = workspace.rebuild_state()
    assert state.papers[paper.id] == before
    rows = workspace.query_entities("paper")
    assert [r["id"] for r in rows] == [paper.id]
    reopened = open_workspace(workspace.root)
    try:
        assert reopened.state.papers[paper.id].status == "cancelled"
    finally:
        reopened.close()
    assert svc.mark(paper.id, "resume").status == "outline_confirmed"


def test_marks_and_gates(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T")
    with pytest.raises(InvalidPaperTransition) as info:
        svc.mark(paper.id, "submittable")
    assert info.value.details["reason"] == "gates_failed"
    gates = {g["gate"] for g in info.value.details["failing"]}
    assert {"authors", "todos", "build"} <= gates
    with pytest.raises(InvalidPaperTransition) as info:
        svc.mark(paper.id, "write_section")  # not a user action
    assert info.value.details["reason"] == "not_a_user_action"
    # the untouched scaffold of create is no outline (also with Windows line ends)
    scaffold = (workspace.root / paper.dir / "outline.md").read_text(encoding="utf-8")
    for text in (scaffold, scaffold.replace("\n", "\r\n") + "\n"):
        (workspace.root / paper.dir / "outline.md").write_bytes(text.encode("utf-8"))
        with pytest.raises(InvalidPaperTransition) as info:
            svc.mark(paper.id, "confirm_outline")
        assert info.value.details["reason"] == "no_outline"
    assert svc.get(paper.id).status == "draft"
    (workspace.root / paper.dir / "outline.md").write_text("   \n", encoding="utf-8")
    with pytest.raises(InvalidPaperTransition) as info:
        svc.mark(paper.id, "confirm_outline")
    assert info.value.details["reason"] == "no_outline"
    (workspace.root / paper.dir / "outline.md").write_text("# Outline\n- one\n", encoding="utf-8")
    assert svc.mark(paper.id, "confirm_outline").status == "outline_confirmed"
    assert svc.get(paper.id).outline_sha256
    with pytest.raises(Exception) as conflict:
        svc.mark(paper.id, "archive", expected_revision=0)
    assert getattr(conflict.value, "code", "") == "conflict"
    archived = svc.mark(paper.id, "archive")
    assert (
        archived.status == "archived"
        and svc.list() == []
        and [p.id for p in svc.list(include_archived=True)] == [paper.id]
    )
    assert svc.mark(paper.id, "restore").status == "outline_confirmed"
    with pytest.raises(PaperNotFound):
        svc.get("W0042")


def test_writing_hooks_follow_the_state_machine(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    with pytest.raises(InvalidPaperTransition):
        svc.write_section(
            paper.id, "introduction", "Text.", actor=Actor.agent("writer")
        )  # outline not confirmed
    assert (
        svc.propose_outline(paper.id, "# Outline\n", actor=Actor.agent("writer")).status == "outline_pending"
    )
    with pytest.raises(InvalidPaperTransition) as info:
        svc.mark(paper.id, "confirm_outline", actor=Actor.agent("writer"))
    assert info.value.details["reason"] == "user_only"
    svc.mark(paper.id, "confirm_outline")
    with pytest.raises(SectionInvalid):
        svc.write_section(paper.id, "nope", "x", actor=Actor.agent("writer"))
    done = svc.write_section(
        paper.id,
        "introduction",
        "\\section{Introduction}\nNew text.",
        actor=Actor.agent("writer"),
        ai_use={"model": "anthropic:claude-x", "prompt_id": "writer.section", "prompt_version": "1"},
    )
    assert (
        done.status == "drafting" and done.sections_written == ("introduction",) and done.ai_use_entries == 1
    )
    text = (workspace.root / paper.dir / "sections/introduction.tex").read_text(encoding="utf-8")
    assert text == "\\section{Introduction}\nNew text.\n"
    entries = svc.ai_use(paper.id)
    assert [(e.target, e.ref, e.model, e.action) for e in entries] == [
        ("section", "sections/introduction.tex", "anthropic:claude-x", "generated")
    ]


def test_figures_are_never_recorded_as_generated(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T")
    with pytest.raises(GeneratedFigureForbidden):
        svc.record_ai_use(paper.id, target="figure", ref="figures/acc.png", model="openai:gpt-image-1")
    entry = svc.record_ai_use(
        paper.id,
        target="figure",
        ref="figures/acc.pdf",
        model="anthropic:claude-x",
        script="analysis/plot.py",
        action="revised",
    )
    assert entry.script == "analysis/plot.py"
    lines = (workspace.root / paper.dir / "ai-use.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["target"] == "figure"
    from orange_core.papers import AiUseInvalid

    with pytest.raises(AiUseInvalid):
        svc.record_ai_use(paper.id, target="section", ref="", model="x")


def test_review_rounds_are_bounded(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T")
    path = workspace.root / paper.dir / "paper.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("max_rounds = 2", "max_rounds = 1"), encoding="utf-8"
    )
    with pytest.raises(InvalidPaperTransition):
        svc.start_review(paper.id, actor=Actor.agent("reviewer"))  # not built yet
    # pretend a successful build happened (the build itself is tested with TeX in test_tex_build.py)
    from orange_core.events import NewEvent

    with workspace.transaction():
        workspace.commit(
            [
                NewEvent(
                    type="paper.built",
                    actor=Actor.user(),
                    subject=paper.id,
                    data={"ok": True, "stage": "done"},
                ),
                NewEvent(
                    type="paper.status_changed",
                    actor=Actor.user(),
                    subject=paper.id,
                    data={"from": "draft", "to": "built", "action": "build"},
                ),
            ]
        )
    reviewing = svc.start_review(paper.id, actor=Actor.agent("reviewer"))
    assert reviewing.status == "reviewing" and reviewing.review_round == 1
    revising = svc.finish_review(paper.id, actor=Actor.agent("reviewer"))
    assert revising.status == "revising"
    with pytest.raises(InvalidPaperTransition) as info:
        svc.start_review(paper.id, actor=Actor.agent("reviewer"))
    assert info.value.details["reason"] == "rounds_exhausted"


def test_archiving_a_cancelled_paper_keeps_what_resume_returns_to(
    svc: PaperService, workspace: Workspace
) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    _own_outline(workspace, paper)
    svc.mark(paper.id, "confirm-outline")
    svc.mark(paper.id, "cancel")
    archived = svc.mark(paper.id, "archive")
    assert (archived.status, archived.status_before, archived.status_before_cancel) == (
        "archived",
        "cancelled",
        "outline_confirmed",
    )
    restored = svc.mark(paper.id, "restore")
    assert (restored.status, restored.status_before) == ("cancelled", "outline_confirmed")
    assert svc.mark(paper.id, "resume").status == "outline_confirmed"
    assert workspace.rebuild_state().papers[paper.id] == svc.get(paper.id)


def test_disclosure_statement_in_paper_toml(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    path = workspace.root / paper.dir / "paper.toml"
    text = path.read_text(encoding="utf-8")
    assert "[disclosure]" not in text  # an empty table is not written
    path.write_text(
        text + '\n[disclosure]\nstatement = "We used no tool beyond a spell checker."\n', encoding="utf-8"
    )
    assert svc.read_toml(paper.id).disclosure.statement == "We used no tool beyond a spell checker."
    path.write_text(text + '\n[disclosure]\nstatment = "typo"\n', encoding="utf-8")
    with pytest.raises(PaperConfigInvalid):
        svc.read_toml(paper.id)


def test_disclosure_placement_counts_only_code(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"], venue="venue/neurips")  # methods placement
    folder = workspace.root / paper.dir
    method = folder / "sections" / "method.tex"
    method.write_text(
        "\\section{Method}\n% \\orangedisclosure\n\\verb|\\orangedisclosure|\n", encoding="utf-8"
    )
    gates = {g["gate"] for g in svc.gates(paper.id)}
    assert {"disclosure_not_placed", "disclosure_missing"} <= gates  # nothing recorded, no own statement
    method.write_text("\\section{Method}\n\\orangedisclosure\n", encoding="utf-8")
    path = folder / "paper.toml"
    path.write_text(
        path.read_text(encoding="utf-8") + '\n[disclosure]\nstatement = "No AI tool was used."\n',
        encoding="utf-8",
    )
    gates = {g["gate"] for g in svc.gates(paper.id)}
    assert not gates & {"disclosure_not_placed", "disclosure_missing"}


def test_empty_disclosure_table_does_not_change_sources_fingerprint(
    svc: PaperService, workspace: Workspace
) -> None:
    """All four variants (no table / empty [disclosure] table, before / after adding
    ``ai_text_rewritten_on`` — also with a trailing comment or in the middle of paper.toml)
    give one ``sources_sha256``; adding ``statement`` changes it."""
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    path = workspace.root / paper.dir / "paper.toml"
    base = path.read_text(encoding="utf-8")
    assert "[disclosure]" not in base
    assert "\n[review]\n" in base

    def fp(text: str) -> str:
        path.write_text(text, encoding="utf-8")
        toml = svc.read_toml(paper.id, sync=False)
        return svc._prepare(svc.get(paper.id), toml).sources_sha256

    base_fp = fp(base)
    # 1. no table -> add table + date at end
    assert fp(base + "\n[disclosure]\nai_text_rewritten_on = 2026-12-29\n") == base_fp
    # 2. empty table at end (before and after date, and with trailing comment)
    assert fp(base + "\n[disclosure]\n") == base_fp
    assert fp(base + "\n[disclosure] # author disclosure\n") == base_fp
    assert fp(base + "\n[disclosure] # author disclosure\nai_text_rewritten_on = 2026-12-29\n") == base_fp
    # 3. dotted key at top level without [disclosure] table
    assert (
        fp(base.replace('title = "T"\n', 'title = "T"\ndisclosure.ai_text_rewritten_on = 2026-12-29\n', 1))
        == base_fp
    )
    # 4. empty table in the middle of the file (before and after date)
    mid_empty = base.replace("\n[review]\n", "\n[disclosure]\n\n[review]\n", 1)
    mid_dated = base.replace("\n[review]\n", "\n[disclosure]\nai_text_rewritten_on = 2026-12-29\n\n[review]\n", 1)
    assert fp(mid_empty) == base_fp
    assert fp(mid_dated) == base_fp
    # 5. adding a statement changes the fingerprint
    with_stmt = fp(base + '\n[disclosure]\nstatement = "We wrote the paper ourselves."\n')
    assert with_stmt != base_fp
    # adding the rewrite date alongside the statement keeps that fingerprint
    assert (
        fp(base + '\n[disclosure]\nai_text_rewritten_on = 2026-12-29\nstatement = "We wrote the paper ourselves."\n')
        == with_stmt
    )


def test_inline_disclosure_table_does_not_change_sources_fingerprint(
    svc: PaperService, workspace: Workspace
) -> None:
    """Inline ``disclosure = {...}`` forms (empty, date-only, or alongside ``statement`` in any
    key order) match the file without them; files without these forms keep their exact manifest
    bytes unchanged."""
    from orange_core.papers.build import _source_manifest

    paper = svc.create(title="T", authors=["Ada Lovelace"])
    path = workspace.root / paper.dir / "paper.toml"
    base = path.read_text(encoding="utf-8")
    assert "[disclosure]" not in base

    def fp(text: str) -> str:
        path.write_text(text, encoding="utf-8")
        toml = svc.read_toml(paper.id, sync=False)
        return svc._prepare(svc.get(paper.id), toml).sources_sha256

    base_fp = fp(base)
    # bytes without inline/empty disclosure stay identical
    assert _source_manifest(base.encode("utf-8"), svc.read_toml(paper.id, sync=False)) == base.encode("utf-8")

    # 1. empty inline table at top level (directly after a key, with blank line, with comment)
    assert fp(base.replace('title = "T"\n', 'title = "T"\ndisclosure = {}\n', 1)) == base_fp
    assert fp(base.replace('title = "T"\n', 'title = "T"\ndisclosure = { } # note\n', 1)) == base_fp
    assert fp(base.replace("\n[review]\n", "\ndisclosure = {}\n\n[review]\n", 1)) == base_fp

    # 2. date-only inline table
    assert (
        fp(base.replace('title = "T"\n', 'title = "T"\ndisclosure = { ai_text_rewritten_on = 2026-12-29 }\n', 1))
        == base_fp
    )
    assert (
        fp(base.replace("\n[review]\n", "\ndisclosure = { ai_text_rewritten_on = 2026-12-29 }\n\n[review]\n", 1))
        == base_fp
    )

    # 3. inline table with statement: adding ai_text_rewritten_on (either side) matches without it
    inline_stmt = base.replace('title = "T"\n', 'title = "T"\ndisclosure = { statement = "x" }\n', 1)
    inline_stmt_fp = fp(inline_stmt)
    assert inline_stmt_fp != base_fp
    # file with only statement in inline table keeps exact manifest bytes
    assert _source_manifest(inline_stmt.encode("utf-8"), svc.read_toml(paper.id, sync=False)) == inline_stmt.encode("utf-8")
    assert (
        fp(
            base.replace(
                'title = "T"\n',
                'title = "T"\ndisclosure = { statement = "x", ai_text_rewritten_on = 2026-12-29 }\n',
                1,
            )
        )
        == inline_stmt_fp
    )
    assert (
        fp(
            base.replace(
                'title = "T"\n',
                'title = "T"\ndisclosure = { ai_text_rewritten_on = 2026-12-29, statement = "x" }\n',
                1,
            )
        )
        == inline_stmt_fp
    )

    # 4. compact spacing and statement containing commas, quotes, braces, and the key name
    tricky = base.replace(
        'title = "T"\n',
        'title = "T"\ndisclosure = {statement = "a, \\"b\\", } ai_text_rewritten_on = 2026-01-01"}\n',
        1,
    )
    tricky_fp = fp(tricky)
    assert (
        fp(
            base.replace(
                'title = "T"\n',
                'title = "T"\ndisclosure = {statement = "a, \\"b\\", } ai_text_rewritten_on = 2026-01-01", ai_text_rewritten_on = 2026-12-29}\n',
                1,
            )
        )
        == tricky_fp
    )


def test_detail_and_list_reflect_hand_edited_paper_toml_without_recording(
    svc: PaperService, workspace: Workspace
) -> None:
    """``detail()`` and ``list()`` return settings from ``paper.toml`` as it is now without
    recording ``paper.updated``; status, history, revision and ``toml_sha256`` stay as recorded,
    and one broken ``paper.toml`` does not fail ``list()``."""
    p1 = svc.create(title="Paper A", venue="venue/neurips", authors=["Ada Lovelace"])
    p2 = svc.create(title="Paper B", venue="venue/iclr", authors=["Grace Hopper"])
    events_before = len(workspace.events.read_all())
    rev_before = p1.revision
    sha_before = p1.toml_sha256

    path1 = workspace.root / p1.dir / "paper.toml"
    text = path1.read_text(encoding="utf-8")
    edited = (
        text.replace('title = "Paper A"', 'title = "Paper A Revised"')
        .replace('venue = "venue/neurips"', 'venue = "venue/iclr"')
        .replace('type = "empirical"', 'type = "survey"')
        .replace('paper_language = "en"', 'paper_language = "zh-CN"')
        .replace('template = "article-en"', 'template = "article-zh-cn"')
        .replace("keywords = []", 'keywords = ["ml", "eval"]')
        .replace("appendix = []", 'appendix = ["extra"]')
        .replace(
            '{ name = "Ada Lovelace", corresponding = false },',
            '{ name = "Ada Lovelace", corresponding = false },\n    { name = "Alan Turing", corresponding = false },',
        )
    )
    path1.write_text(edited, encoding="utf-8")
    # Break p2's paper.toml
    (workspace.root / p2.dir / "paper.toml").write_text("not = [valid toml", encoding="utf-8")

    detail = svc.detail(p1.id)
    assert detail["title"] == "Paper A Revised"
    assert detail["venue"] == "venue/iclr"
    assert detail["toml"]["venue"] == "venue/iclr"
    assert detail["type"] == "survey"
    assert detail["paper_language"] == "zh-CN"
    assert detail["authors"] == 2
    assert detail["status"] == "draft"
    assert detail["revision"] == rev_before
    assert detail["toml_sha256"] == sha_before
    assert len(detail["history"]) == 1  # only paper.created

    listed = {p.id: p for p in svc.list()}
    assert listed[p1.id].title == "Paper A Revised"
    assert listed[p1.id].venue == "venue/iclr"
    assert listed[p1.id].type.value == "survey"
    assert listed[p1.id].paper_language == "zh-CN"
    assert listed[p1.id].authors == 2
    assert listed[p1.id].keywords == ("ml", "eval")
    assert listed[p1.id].appendix == ("extra",)
    assert listed[p1.id].revision == rev_before
    assert listed[p1.id].toml_sha256 == sha_before
    # Broken p2 still listed with its recorded metadata
    assert listed[p2.id].title == "Paper B" and listed[p2.id].venue == "venue/iclr"
    detail2 = svc.detail(p2.id)
    assert detail2["venue"] == "venue/iclr" and "toml_error" in detail2

    # Nothing was recorded
    assert len(workspace.events.read_all()) == events_before

    # mark with expected_revision from detail still works
    _own_outline(workspace, p1)
    marked = svc.mark(p1.id, "confirm_outline", expected_revision=detail["revision"])
    assert marked.status == "outline_confirmed"


def test_source_manifest_preserves_disclosure_patterns_in_multiline_strings(
    svc: PaperService, workspace: Workspace
) -> None:
    """G5: [disclosure], disclosure = {} and ai_text_rewritten_on lines inside multi-line TOML
    strings (\"\"\"...\"\"\" and '''...''') are kept in the hashed manifest bytes; quotes inside
    comments and single-line strings do not start a multi-line string."""
    from orange_core.papers.build import _source_manifest

    paper = svc.create(title="T", authors=["Ada Lovelace"])
    toml_path = workspace.root / paper.dir / "paper.toml"
    base = toml_path.read_text(encoding="utf-8")

    def manifest(text: str) -> bytes:
        toml_path.write_text(text, encoding="utf-8")
        return _source_manifest(text.encode("utf-8"), svc.read_toml(paper.id, sync=False))

    # Multi-line basic string title containing lines that look like disclosure table / keys
    ml1 = (
        base.replace(
            'title = "T"\n',
            (
                'title = """\n'
                "A study of\n"
                "[disclosure]\n"
                "disclosure = {}\n"
                "ai_text_rewritten_on = 2026-01-01\n"
                '"""\n'
            ),
            1,
        )
        + "\n[disclosure]\nai_text_rewritten_on = 2026-12-29\n"
    )
    ml2 = ml1.replace("ai_text_rewritten_on = 2026-01-01", "ai_text_rewritten_on = 2026-02-02")
    m1 = manifest(ml1)
    m2 = manifest(ml2)
    assert b"[disclosure]" in m1
    assert b"disclosure = {}" in m1
    assert b"ai_text_rewritten_on = 2026-01-01" in m1
    assert b"ai_text_rewritten_on = 2026-12-29" not in m1
    assert m1 != m2

    # Multi-line literal string '''...''' (backslash is not an escape)
    lit = base.replace(
        'title = "T"\n',
        (
            "title = '''\n"
            "[disclosure]\n"
            "disclosure = {}\n"
            "ai_text_rewritten_on = 2026-01-01\n"
            "trailing\\\n"
            "'''\n"
        ),
        1,
    )
    m_lit = manifest(lit)
    assert m_lit == lit.encode("utf-8")

    # Quotes inside comments and single-line strings must NOT start a multi-line string
    quoted = (
        base.replace(
            'title = "T"\n',
            '# comment with """ and \'\'\'\ntitle = "A \\"\\"\\" and \'\'\' title"\n',
            1,
        )
        + "\n[disclosure]\nai_text_rewritten_on = 2026-12-29\n"
    )
    expected_stripped = base.replace(
        'title = "T"\n',
        '# comment with """ and \'\'\'\ntitle = "A \\"\\"\\" and \'\'\' title"\n',
        1,
    )
    assert manifest(quoted) == expected_stripped.encode("utf-8")
