"""Read-only views of a paper for clients (the web paper page): the timeline (``Paper.history``), the
issues of the last build (``last_build.issues``), the section sources, the AI-use ledger with the
statement, and the TeX log of the last build."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from orange_core.events import Actor, NewEvent
from orange_core.papers import PaperService, SectionInvalid
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.model import BUILD_ISSUES_KEPT, HISTORY_KEPT
from orange_core.workspace import Workspace


@pytest.fixture
def svc(workspace: Workspace) -> PaperService:
    return PaperService(workspace)


def test_history_is_the_papers_timeline(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"], actor=Actor.user("web"))
    svc.propose_outline(paper.id, "# Outline\n- one\n", actor=Actor.agent("outliner"))
    svc.mark(paper.id, "confirm_outline", actor=Actor.user("web"))
    svc.write_section(
        paper.id,
        "introduction",
        "\\section{Introduction}\nText.",
        actor=Actor.agent("section_writer"),
        ai_use={"model": "deepseek:deepseek-chat", "prompt_id": "section_writer.write", "prompt_version": "1"},
        job_id="J0003",
    )
    svc.mark(paper.id, "cancel", reason="wrong venue")
    history = svc.get(paper.id).history
    types = [h["type"] for h in history]
    assert types == [
        "created",
        "outline_proposed",
        "status_changed",  # → outline_pending
        "outline_confirmed",
        "status_changed",  # → outline_confirmed
        "section_written",
        "status_changed",  # → drafting
        "status_changed",  # → cancelled
    ]
    assert "ai_use_recorded" not in types  # the AI-use ledger lists those
    assert types[0] == "created" and history[0]["actor"] == {"kind": "user", "id": "web"}
    written = next(h for h in history if h["type"] == "section_written")
    assert written["data"] == {"section": "introduction", "job_id": "J0003"}
    assert written["actor"] == {"kind": "agent", "id": "section_writer"}
    cancel = history[-1]
    assert cancel["type"] == "status_changed" and cancel["data"]["to"] == "cancelled"
    assert cancel["data"]["reason"] == "wrong venue" and cancel["data"]["action"] == "cancel"
    assert all(isinstance(h["seq"], int) and h["ts"] for h in history)
    assert [h["seq"] for h in history] == sorted(h["seq"] for h in history)
    # a pure function of the log: a rebuild gives the same timeline
    assert workspace.rebuild_state().papers[paper.id].history == history


def test_history_is_capped(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T")
    batch = [
        NewEvent(type="paper.linted", actor=Actor.user(), subject=paper.id, data={"ok": n % 2 == 0, "findings": n})
        for n in range(HISTORY_KEPT + 5)
    ]
    workspace.commit(batch)
    history = svc.get(paper.id).history
    assert len(history) == HISTORY_KEPT
    assert history[-1]["data"] == {"ok": True, "findings": HISTORY_KEPT + 4}
    assert history[0]["type"] == "linted"  # the oldest entries (paper.created first) were dropped


def test_build_issues_are_kept_with_their_location(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    lines = "\n".join(f"\\input{{/etc/passwd{n}}}" for n in range(BUILD_ISSUES_KEPT + 7))
    (folder / "sections" / "method.tex").write_text(f"\\section{{Method}}\n{lines}\n", encoding="utf-8")
    result = svc.build(paper.id)  # refused before TeX: no engine needed
    assert not result.ok and result.stage == "sanitize" and len(result.errors) > BUILD_ISSUES_KEPT
    last = svc.get(paper.id).last_build
    assert last is not None and last.errors == len(result.errors)
    errors = [i for i in last.issues if i["severity"] == "error"]
    assert len(errors) == BUILD_ISSUES_KEPT
    first = errors[0]
    assert first["code"] == "unsafe_path" and first["file"] == f"{paper.dir}/sections/method.tex"
    assert first["line"] == 2 and first["stage"] == "sanitize"
    history = svc.get(paper.id).history
    assert history[-1]["type"] == "built" and history[-1]["data"]["ok"] is False
    assert history[-1]["data"]["errors"] == len(result.errors)
    # old events without issues still project
    workspace.commit(
        NewEvent(type="paper.built", actor=Actor.user(), subject=paper.id, data={"ok": False, "stage": "prepare"})
    )
    assert svc.get(paper.id).last_build.issues == ()  # type: ignore[union-attr]


def test_sections_and_their_sources(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", type="survey")
    folder = workspace.root / paper.dir
    listed = svc.sections(paper.id)
    toml = svc.read_toml(paper.id)
    assert [s["name"] for s in listed] == [*toml.sections, *toml.appendix]
    assert all(s["kind"] == "section" and s["exists"] and s["sha256"] for s in listed)
    first = listed[0]["name"]
    (folder / "sections" / f"{first}.tex").write_text("\\section{X}\nSee [@a2024b].\n", encoding="utf-8")
    source = svc.section_source(paper.id, first)
    assert source["text"] == "\\section{X}\nSee [@a2024b].\n" and source["exists"] and not source["truncated"]
    assert source["file"] == f"{paper.dir}/sections/{first}.tex" and source["bytes"] == len(source["text"])
    # a listed section without its file
    (folder / "sections" / f"{first}.tex").unlink()
    missing = svc.section_source(paper.id, first)
    assert missing["exists"] is False and missing["text"] == ""
    assert next(s for s in svc.sections(paper.id) if s["name"] == first)["exists"] is False
    # refusals: not a section, a path, a link out of the paper folder
    for name in ("nope", "../paper", "..%2Fpaper.toml", "a/b"):
        with pytest.raises(SectionInvalid):
            svc.section_source(paper.id, name)
    outside = workspace.root.parent / "secret.tex"
    outside.write_text("secret", encoding="utf-8")
    os.symlink(outside, folder / "sections" / f"{first}.tex")
    with pytest.raises(PaperFileLink) as info:  # its own code: the message says it is a link
        svc.section_source(paper.id, first)
    assert info.value.details == {"file": f"sections/{first}.tex", "reason": "link", "paper": paper.id}
    listed_link = next(s for s in svc.sections(paper.id) if s["name"] == first)
    assert listed_link["exists"] is False and listed_link["link"] is True and listed_link["sha256"] is None


def test_large_sections_are_cut(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T")
    name = svc.sections(paper.id)[0]["name"]
    path = workspace.root / paper.dir / "sections" / f"{name}.tex"
    path.write_text("x" * (PaperService.SECTION_VIEW_MAX + 10), encoding="utf-8")
    source = svc.section_source(paper.id, name)
    assert source["truncated"] and len(source["text"]) == PaperService.SECTION_VIEW_MAX
    assert source["bytes"] == PaperService.SECTION_VIEW_MAX + 10


def test_ai_use_view(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"], venue="venue/iclr")
    empty = svc.ai_use_view(paper.id)
    assert empty["items"] == [] and empty["file"] == f"{paper.dir}/ai-use.jsonl"
    svc.record_ai_use(
        paper.id, target="section", ref="sections/introduction.tex", model="deepseek:deepseek-chat"
    )
    view = svc.ai_use_view(paper.id)
    assert [(e["target"], e["ref"], e["model"]) for e in view["items"]] == [
        ("section", "sections/introduction.tex", "deepseek:deepseek-chat")
    ]
    disclosure = view["disclosure"]
    assert disclosure["include"] and disclosure["recorded"] and "deepseek:deepseek-chat" in disclosure["text"]
    assert "submission_form" in disclosure["outside"]  # ICLR: a section and the submission form
    assert view["submission_file"] == f"{paper.dir}/submission/ai-disclosure.txt"
    # read-only: nothing written
    assert not (workspace.root / paper.dir / "submission" / "ai-disclosure.txt").exists()
    # an invalid paper.toml is reported, not raised
    toml = workspace.root / paper.dir / "paper.toml"
    toml.write_text(toml.read_text(encoding="utf-8") + "\nunknown_key = 1\n", encoding="utf-8")
    broken = svc.ai_use_view(paper.id)
    assert broken["disclosure"] is None and broken["disclosure_error"]["code"] == "papers.config_invalid"
    assert len(broken["items"]) == 1


def _record_compile(workspace: Workspace, paper_id: str, *, ok: bool, stage: str) -> None:
    workspace.commit(
        NewEvent(type="paper.built", actor=Actor.user(), subject=paper_id, data={"ok": ok, "stage": stage})
    )


def test_build_log(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T")
    build = workspace.root / paper.dir / "build"
    assert svc.build_log(paper.id)["log"] is None  # never built
    build.mkdir(exist_ok=True)
    (build / "main.log").write_text("This is pdfTeX\n! Undefined control sequence.\nl.12 \\foo\n", encoding="utf-8")
    _record_compile(workspace, paper.id, ok=False, stage="sanitize")
    stopped = svc.build_log(paper.id)
    assert stopped["log"] is None and stopped["stage"] == "sanitize"  # that log is an older build's
    _record_compile(workspace, paper.id, ok=False, stage="compile")
    log = svc.build_log(paper.id)
    assert log["log"] is not None and "Undefined control sequence" in log["log"] and not log["truncated"]
    assert log["file"] == f"{paper.dir}/build/main.log" and log["ok"] is False
    big = "line\n" * (PaperService.BUILD_LOG_MAX // 5 + 100)
    (build / "main.log").write_text(big + "THE END\n", encoding="utf-8")
    tail = svc.build_log(paper.id)
    assert tail["truncated"] and tail["log"].endswith("THE END\n")
    assert len(tail["log"].encode()) == PaperService.BUILD_LOG_MAX and tail["bytes"] == len(big) + 8
    # a link is never followed
    (build / "main.log").unlink()
    secret = Path(workspace.root.parent / "elsewhere.log")
    secret.write_text("secret", encoding="utf-8")
    os.symlink(secret, build / "main.log")
    assert svc.build_log(paper.id)["log"] is None


def test_the_user_edits_the_outline_before_confirming_it(svc: PaperService, workspace: Workspace) -> None:
    from orange_core.errors import ConflictError
    from orange_core.papers.errors import OutlineNotPending

    paper = svc.create(title="T", authors=["Ada Lovelace"])
    svc.propose_outline(paper.id, "# Outline\n- one\n", actor=Actor.agent("outliner"))
    view = svc.outline_view(paper.id)
    saved = svc.save_outline(paper.id, "# Outline\r\n- one\r\n- two", expected_sha256=view["sha256"])
    assert saved["markdown"] == "# Outline\n- one\n- two\n" and saved["sha256"] != view["sha256"]
    path = workspace.root / paper.dir / "outline.md"
    assert path.read_text(encoding="utf-8") == "# Outline\n- one\n- two\n"
    with pytest.raises(ConflictError):  # based on the old text
        svc.save_outline(paper.id, "# Mine\n", expected_sha256=view["sha256"])
    assert svc.get(paper.id).status == "outline_pending"  # an edit records nothing
    svc.mark(paper.id, "confirm_outline")
    with pytest.raises(OutlineNotPending):
        svc.save_outline(paper.id, "# Late\n", expected_sha256=saved["sha256"])
    assert path.read_text(encoding="utf-8") == "# Outline\n- one\n- two\n"


def test_build_log_of_a_running_build_is_not_served(svc: PaperService, workspace: Workspace) -> None:
    """While a build holds the per-paper lock, build/main.log is that build's partial log, not yet
    checked by the recorder: it is not served (``running``)."""
    paper = svc.create(title="T")
    build = workspace.root / paper.dir / "build"
    build.mkdir(exist_ok=True)
    (build / "main.log").write_text("This is pdfTeX\n(./main.tex\n", encoding="utf-8")
    _record_compile(workspace, paper.id, ok=True, stage="done")
    held = svc._lock(paper.id, timeout=0)
    held.acquire()
    try:
        running = svc.build_log(paper.id)
    finally:
        held.release()
    assert running["running"] is True and running["log"] is None
    done = svc.build_log(paper.id)
    assert done["running"] is False and done["log"] is not None and "pdfTeX" in done["log"]


def test_the_scaffold_is_no_outline_to_confirm(svc: PaperService, workspace: Workspace) -> None:
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    view = svc.outline_view(paper.id)
    assert view["scaffold"] is True and view["markdown"].strip() and view["confirmed"] is False
    assert view["proposed_sha256"] is None
    svc.save_outline(paper.id, view["markdown"] + "- my first point\n", expected_sha256=view["sha256"])
    assert svc.outline_view(paper.id)["scaffold"] is False
    assert svc.mark(paper.id, "confirm_outline").status == "outline_confirmed"


@pytest.mark.parametrize("then", [["cancel"], ["archive"], ["cancel", "archive"]])
def test_a_set_aside_paper_keeps_whether_its_outline_was_confirmed(svc: PaperService, then: list[str]) -> None:
    pending = svc.create(title="Pending", authors=["Ada Lovelace"])
    svc.propose_outline(pending.id, "# Outline\n- one\n", actor=Actor.agent("outliner"))
    confirmed = svc.create(title="Confirmed", authors=["Ada Lovelace"])
    svc.propose_outline(confirmed.id, "# Outline\n- one\n", actor=Actor.agent("outliner"))
    svc.mark(confirmed.id, "confirm_outline")
    for action in then:
        svc.mark(pending.id, action)
        svc.mark(confirmed.id, action)
    assert svc.outline_view(pending.id)["confirmed"] is False
    assert svc.outline_view(confirmed.id)["confirmed"] is True


def test_a_proposal_never_overwrites_an_edit_saved_meanwhile(svc: PaperService, workspace: Workspace) -> None:
    from orange_core.errors import ConflictError

    paper = svc.create(title="T", authors=["Ada Lovelace"])
    path = workspace.root / paper.dir / "outline.md"
    read = svc.outline_view(paper.id)  # what the writing job read before its outliner call
    svc.save_outline(paper.id, "# Mine\n- my plan\n", expected_sha256=read["sha256"])
    with pytest.raises(ConflictError) as info:
        svc.propose_outline(paper.id, "# Proposal\n", actor=Actor.agent("outliner"), expected_sha256=read["sha256"])
    assert info.value.details["sha256"] == svc.outline_view(paper.id)["sha256"]
    assert path.read_text(encoding="utf-8") == "# Mine\n- my plan\n" and svc.get(paper.id).status == "draft"
    # unchanged since it was read: the proposal is written; a re-executed step that finds exactly its
    # own proposal in the file is not a change either
    mine = svc.outline_view(paper.id)["sha256"]
    svc.propose_outline(paper.id, "# Proposal\n", actor=Actor.agent("outliner"), expected_sha256=mine)
    assert path.read_text(encoding="utf-8") == "# Proposal\n" and svc.get(paper.id).status == "outline_pending"
    svc.propose_outline(paper.id, "# Proposal\n", actor=Actor.agent("outliner"), expected_sha256=mine)


# --- links in the paper folder (a cloned or shared workspace: git keeps symbolic links) -------------


def _outside(workspace: Workspace, name: str, text: str) -> Path:
    path = workspace.root.parent / name
    path.write_text(text, encoding="utf-8")
    return path


def test_a_linked_outline_is_never_shown_saved_or_confirmed(svc: PaperService, workspace: Workspace) -> None:
    """``outline.md`` linked to a file outside the workspace (``~/.ssh/id_ed25519``): the outline view,
    the user's save and the confirmation refuse it (``papers.file_link``); nothing of it is read."""
    from orange_core.papers.files import read_text

    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    secret = _outside(workspace, "id_ed25519", "-----BEGIN OPENSSH PRIVATE KEY----- SECRET\n")
    (folder / "outline.md").unlink()
    os.symlink(os.path.relpath(secret, folder), folder / "outline.md")  # relative, as a repository carries it
    for call in (
        lambda: svc.outline_view(paper.id),
        lambda: svc.save_outline(paper.id, "# Mine\n", expected_sha256="0" * 64),
        lambda: svc.mark(paper.id, "confirm_outline"),
        lambda: svc.check_writable(paper.id),
    ):
        with pytest.raises(PaperFileLink) as info:
            call()
        assert info.value.details["file"] == "outline.md" and info.value.code == "papers.file_link"
    assert svc.get(paper.id).status == "draft"
    assert secret.read_text(encoding="utf-8").endswith("SECRET\n") and (folder / "outline.md").is_symlink()
    # a linked parent folder leads outside the paper too, and a link inside the paper is refused as well
    (folder / "outline.md").unlink()
    (folder / "notes.md").write_text("mine\n", encoding="utf-8")
    os.symlink("notes.md", folder / "outline.md")
    with pytest.raises(PaperFileLink):
        svc.outline_view(paper.id)
    elsewhere = workspace.root.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "introduction.tex").write_text("SECRET", encoding="utf-8")
    shutil.rmtree(folder / "sections")
    os.symlink(elsewhere, folder / "sections", target_is_directory=True)
    with pytest.raises(PaperFileLink):
        read_text(folder, folder / "sections" / "introduction.tex")
    with pytest.raises(PaperFileLink):
        svc.section_source(paper.id, "introduction")


@pytest.mark.parametrize("target", ["outline.md", "library.bib", "orange-values.tex", "sections/introduction.tex"])
def test_writes_never_follow_a_planted_temporary_file_link(
    svc: PaperService, workspace: Workspace, target: str
) -> None:
    """A link planted at the name the old writer used for its temporary file (``.<name>.tmp``) is
    never written through: the outside file keeps its content and the written file is a regular file."""
    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    victim = _outside(workspace, "victim.txt", "precious user data\n")
    path = folder / target
    os.symlink(victim, path.with_name(f".{path.name}.tmp"))
    if target == "outline.md":
        view = svc.outline_view(paper.id)
        svc.save_outline(paper.id, "# My outline\n", expected_sha256=view["sha256"])
    elif target == "library.bib":
        path.unlink(missing_ok=True)  # written again
        svc.cite_check(paper.id)
    elif target == "orange-values.tex":
        path.unlink(missing_ok=True)
        svc.values(paper.id)
    else:  # the writing job's write (after the outline is confirmed)
        svc.propose_outline(paper.id, "# Outline\n- one\n", actor=Actor.agent("outliner"))
        svc.mark(paper.id, "confirm_outline")
        svc.write_section(paper.id, "introduction", "\\section{Introduction}\nNew.", actor=Actor.agent("section_writer"))
    assert victim.read_text(encoding="utf-8") == "precious user data\n"
    assert path.is_file() and not path.is_symlink()
    assert path.with_name(f".{path.name}.tmp").is_symlink()  # left alone, never followed


def test_writes_refuse_a_linked_target_or_folder(svc: PaperService, workspace: Workspace) -> None:
    """A generated file that is a link, or a folder of the paper linked outside it, is refused
    (``papers.file_link``): Orange neither writes through it nor creates files outside the paper."""
    from orange_core.papers.files import remove_file, write_text

    paper = svc.create(title="T", authors=["Ada Lovelace"])
    folder = workspace.root / paper.dir
    victim = _outside(workspace, "victim.bib", "precious\n")
    os.symlink(victim, folder / "library.bib")
    with pytest.raises(PaperFileLink):
        svc.cite_check(paper.id)
    assert victim.read_text(encoding="utf-8") == "precious\n" and (folder / "library.bib").is_symlink()
    outside_dir = workspace.root.parent / "outside-submission"
    outside_dir.mkdir()
    (outside_dir / "ai-disclosure.txt").write_text("theirs\n", encoding="utf-8")
    os.symlink(outside_dir, folder / "submission", target_is_directory=True)
    with pytest.raises(PaperFileLink):
        write_text(folder, folder / "submission" / "ai-disclosure.txt", "statement\n")
    with pytest.raises(PaperFileLink):
        write_text(folder, folder / "submission" / "new" / "file.txt", "x\n")
    assert not (outside_dir / "new").exists()
    assert remove_file(folder, folder / "submission" / "ai-disclosure.txt") is False
    assert (outside_dir / "ai-disclosure.txt").read_text(encoding="utf-8") == "theirs\n"
