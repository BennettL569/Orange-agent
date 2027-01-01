from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from orange_core.papers import service as service_mod
from orange_core.papers.errors import PaperNotFound, WordRunning
from orange_core.papers.service import PaperService
from orange_core.papers.templates import get_template
from orange_core.papers.word import PandocInfo, WordResult
from orange_core.papers.worddoc import docx_text
from orange_core.papers.wordtex import flatten
from orange_core.workspace import PAPER_EXPORT_GITIGNORE_LINE, Workspace


def fake_pandoc(monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod

    monkeypatch.setattr(service_mod, "find_pandoc", lambda: PandocInfo("/fake/pandoc", (3, 9), "3.9", True))


def fake_export(monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod

    def run(prepared, **kwargs):
        data = b"docx-" + prepared.sources_sha256.encode()
        style = kwargs["csl"]
        result = WordResult(
            ok=True,
            stage="done",
            paper=prepared.paper_id,
            file=f"{prepared.rel_dir}/export/{prepared.paper_id}.docx",
            sha256=hashlib.sha256(data).hexdigest(),
            bytes=len(data),
            pandoc_version="3.9",
            csl=style.id,
            reference_doc="custom" if kwargs.get("reference_doc") is not None else "default",
            sources_sha256=prepared.sources_sha256,
            equations=2,
            figures=1,
            tables=1,
            cited=list(prepared.cite.bib_keys),
            warnings=[issue for issue in prepared.issues if issue.severity == "warning"],
            duration_ms=10,
        )
        return result, data

    monkeypatch.setattr(service_mod, "run_word_export", run)


def make_paper(svc: PaperService, **kwargs):
    return svc.create(title="Word export test", authors=["Ada Lovelace"], **kwargs)


def write_section(workspace: Workspace, svc: PaperService, paper_id: str, text: str, section: str = "introduction") -> None:
    paper = svc.get(paper_id)
    (svc.paper_dir(paper) / "sections" / f"{section}.tex").write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("body", "stage", "code"),
    [
        ("[@lovelace2024raw]\n", "citations", "unverified_citekey"),
        ("\\ov{unknown.key}\n", "prepare", "unknown_value_key"),
        ("\\input{/etc/passwd}\n", "sanitize", "unsafe_path"),
    ],
)
def test_word_export_uses_the_build_gates(workspace: Workspace, paper_ws: dict, monkeypatch: pytest.MonkeyPatch, body: str, stage: str, code: str) -> None:
    fake_pandoc(monkeypatch)
    svc = PaperService(workspace)
    paper = make_paper(svc, points=[paper_ws["point"]])
    write_section(workspace, svc, paper.id, body)
    result = svc.export_word(paper.id)
    assert result.ok is False
    assert result.stage == stage
    assert [issue.code for issue in result.errors] == [code]
    assert not (svc.paper_dir(paper) / "export" / f"{paper.id}.docx").exists()
    built = svc.build(paper.id)
    assert built.ok is False
    assert built.stage == result.stage
    assert [issue.code for issue in built.errors] == [issue.code for issue in result.errors]


@pytest.mark.parametrize(("config", "shown"), [("\\anontrue % \\anonfalse\n", ["Ada", "Anonymous"]), ("\\newcommand{\\x}{} % \\anontrue\n", ["Ada"])])
def test_word_export_reads_the_files_of_the_template(workspace: Workspace, monkeypatch: pytest.MonkeyPatch, config: str, shown: list[str]) -> None:
    """What they may set is not taken for what the main file alone says: LaTeX prints ``Anonymous`` here."""
    fake_pandoc(monkeypatch)
    fake_export(monkeypatch)
    seen = []
    run = service_mod.run_word_export
    monkeypatch.setattr(service_mod, "run_word_export", lambda prepared, **kwargs: seen.append(flatten(prepared)) or run(prepared, **kwargs))
    standard = get_template(None, "article-en")
    folder = workspace.root / ".orange" / "templates" / "own"
    shutil.copytree(standard.root, folder)
    text = (folder / "template.toml").read_text(encoding="utf-8").replace('id = "article-en"', 'id = "own"')
    (folder / "template.toml").write_text(text.replace("files = []", 'files = ["config.tex"]'), encoding="utf-8")
    (folder / "config.tex").write_text(config, encoding="utf-8")
    main = (folder / "main.tex").read_text(encoding="utf-8").replace("\\begin{document}", "\\newif\\ifanon\\input{config}\\begin{document}")
    (folder / "main.tex").write_text(main, encoding="utf-8")
    svc = PaperService(workspace)
    paper = make_paper(svc, template="own")
    write_section(workspace, svc, paper.id, "By \\ifanon Anonymous\\else Ada\\fi.\n")
    svc.export_word(paper.id)
    assert [name for name in ("Ada", "Anonymous") if name in seen[0].tex.partition("By ")[2]] == shown
    assert [issue.token for issue in seen[0].issues if issue.code == "condition_undecided"] == ["\\ifanon"] * (len(shown) - 1)


def test_word_export_figure_gate_and_build_warnings(workspace: Workspace, paper_ws: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pandoc(monkeypatch)
    fake_export(monkeypatch)
    svc = PaperService(workspace)
    paper = make_paper(svc, venue="venue/neurips", points=[paper_ws["point"]])
    write_section(workspace, svc, paper.id, "\\includegraphics{figures/missing.png}\n")
    (svc.paper_dir(paper) / "figures").mkdir()
    (svc.paper_dir(paper) / "figures" / "missing.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    result = svc.export_word(paper.id)
    assert result.ok is False
    assert result.stage == "figures"
    assert [issue.code for issue in result.errors] == ["figure_provenance_missing"]
    built = svc.build(paper.id)
    assert built.stage == "figures"
    assert [issue.code for issue in built.errors] == ["figure_provenance_missing"]

    write_section(workspace, svc, paper.id, "Accuracy 95.3 is asserted by the authors.\n")
    successful = svc.export_word(paper.id)
    assert successful.ok
    warning_codes = {issue.code for issue in successful.warnings}
    assert "unsourced_number" in warning_codes
    assert "disclosure_missing" in warning_codes
    report = svc.word_report(paper.id)
    assert report is not None
    assert {issue["code"] for issue in report["warnings"]} >= {"unsourced_number", "disclosure_missing"}


def test_word_event_replay_idem_history_and_file_integrity(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pandoc(monkeypatch)
    fake_export(monkeypatch)
    svc = PaperService(workspace)
    paper = make_paper(svc)
    build = svc.paper_dir(paper) / "build"
    build.mkdir()
    (build / "main.pdf").write_bytes(b"unchanged")
    status = paper.status
    key = "J0001:a0:step:word"
    first = svc.export_word(paper.id, idem=key)
    second = svc.export_word(paper.id, idem=key)
    assert first.sha256 == second.sha256
    events = [event for event in workspace.events.read_all() if event.type == "paper.word_exported"]
    assert len(events) == 1
    assert events[0].idem == key
    current = svc.get(paper.id)
    assert current.last_word is not None
    assert current.last_word.sha256 == first.sha256
    assert current.last_word.equations == 2
    assert current.history[-1]["type"] == "word_exported"
    assert current.history[-1]["data"]["csl"] == "chicago-author-date"
    assert current.status == status
    assert (build / "main.pdf").read_bytes() == b"unchanged"
    assert workspace.rebuild_state().papers[paper.id] == current
    assert svc.word_bytes(paper.id).startswith(b"docx-")
    assert svc.word_report(paper.id)["sha256"] == first.sha256
    assert PAPER_EXPORT_GITIGNORE_LINE in (workspace.paths.gitignore).read_text()
    path = svc.paper_dir(current) / "export" / f"{paper.id}.docx"
    path.write_bytes(b"edited")
    with pytest.raises(PaperNotFound) as caught:
        svc.word_bytes(paper.id)
    assert caught.value.details["reason"] == "no_word"


def test_word_idem_records_a_changed_result_under_a_revision_key(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pandoc(monkeypatch)
    fake_export(monkeypatch)
    svc = PaperService(workspace)
    paper = make_paper(svc)
    key = "J0001:a0:step:word"
    svc.export_word(paper.id, idem=key)
    write_section(workspace, svc, paper.id, "Changed prose without numbers.\n")
    svc.export_word(paper.id, idem=key)
    events = [event for event in workspace.events.read_all() if event.type == "paper.word_exported"]
    assert len(events) == 2
    assert events[0].idem == key
    assert events[1].idem.startswith(key + ":rev")
    svc.export_word(paper.id, idem=key)
    assert len([event for event in workspace.events.read_all() if event.type == "paper.word_exported"]) == 2


def test_word_lock_and_custom_paths_never_reach_report_or_event(workspace: Workspace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_pandoc(monkeypatch)
    fake_export(monkeypatch)
    svc = PaperService(workspace)
    paper = make_paper(svc)
    style = tmp_path / "style.csl"
    style.write_text('<style xmlns="http://purl.org/net/xbiblio/csl"><info/></style>', encoding="utf-8")
    reference = tmp_path / "reference.docx"
    import zipfile

    with zipfile.ZipFile(reference, "w") as archive:
        archive.writestr("word/document.xml", "<document/>")
        archive.writestr("word/styles.xml", "<styles/>")
    result = svc.export_word(paper.id, csl=str(style), reference_doc=str(reference))
    assert result.csl == "custom"
    assert result.reference_doc == "custom"
    event = next(event for event in workspace.events.read_all() if event.type == "paper.word_exported")
    serialized = json.dumps(event.data) + json.dumps(svc.word_report(paper.id))
    assert str(style) not in serialized
    assert str(reference) not in serialized
    lock = svc._lock(paper.id, timeout=0, purpose="word")
    lock.acquire()
    try:
        with pytest.raises(WordRunning):
            svc.export_word(paper.id)
    finally:
        lock.release()


def test_export_gitignore_is_in_new_workspaces(workspace: Workspace) -> None:
    assert PAPER_EXPORT_GITIGNORE_LINE in workspace.paths.gitignore.read_text()


def test_export_ignores_the_folder_in_an_existing_workspace(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pandoc(monkeypatch)
    fake_export(monkeypatch)
    svc = PaperService(workspace)
    paper = make_paper(svc)
    ignore = workspace.paths.gitignore
    ignore.write_text("\n".join(x for x in ignore.read_text().splitlines() if x != PAPER_EXPORT_GITIGNORE_LINE) + "\n")
    assert PAPER_EXPORT_GITIGNORE_LINE not in ignore.read_text()
    svc.export_word(paper.id)
    assert PAPER_EXPORT_GITIGNORE_LINE in ignore.read_text().splitlines()


@pytest.mark.needs_pandoc
def test_real_export_of_a_paper_project(workspace: Workspace, paper_ws: dict) -> None:
    svc = PaperService(workspace)
    paper = make_paper(svc, points=[paper_ws["point"]])
    values = svc.values(paper.id)
    key = next((value.key for value in values.values if "acc" in value.key), None)
    assert key, [value.key for value in values.values]
    shown = next(value.number + value.unit for value in values.values if value.key == key).replace("\\", "")
    write_section(
        workspace,
        svc,
        paper.id,
        f"\\section{{Introduction}}\nThe accuracy is \\ov{{{key}}}, as in [@{paper_ws['good']}].\n",
    )
    result = svc.export_word(paper.id)
    assert result.ok, [issue.model_dump() for issue in result.errors]
    text = "\n".join(docx_text(svc.word_bytes(paper.id)))
    assert f"The accuracy is {shown}, as in" in text
    assert "(Lovelace 2024)" in text
    assert "Good Work" in text
    assert result.cited == [paper_ws["good"]]
    assert not [issue for issue in result.warnings if issue.code == "text_missing"]
