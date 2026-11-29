"""Reviewing someone else's manuscript (``orange_core.papers.review_external``; docs/dev/WRITING.md part 3
§6): refused unless every reviewer runs on this computer or the user's own server, or the user confirms
remote models for the run; hidden text stripped; results only in a local folder, nothing in the
workspace."""

from __future__ import annotations

import asyncio
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from orange_core.explore.demo import build_demo_runtime, demo_app_config, demo_literature
from orange_core.explore.services import build_services
from orange_core.papers.errors import ExternalReviewInWorkspace, ExternalReviewRemote, PackDestinationExists
from orange_core.papers.review_external import EXTERNAL_DIR, external_review_models, review_external
from orange_core.workspace import Workspace

from .test_visible_text import SECRET, _pdf

MANUSCRIPT = (
    b"BT /F1 12 Tf 72 700 Td (A manuscript under review) Tj 0 -20 Td (Our method beats every baseline.) Tj "
    b"1 1 1 rg 0 -20 Td (" + SECRET.encode() + b") Tj ET"
)


class _Capture:
    def __init__(self) -> None:
        self.inner = build_demo_runtime()
        self.calls: list[Any] = []

    async def run(self, call: Any) -> Any:
        self.calls.append(call)
        return await self.inner.run(call)

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()


def _services(ws: Workspace, roles: dict[str, str], fallbacks: dict[str, list[str]] | None = None) -> tuple[Any, _Capture]:
    app = demo_app_config()
    app.models.roles.update(roles)
    app.models.fallbacks.update(fallbacks or {})
    capture = _Capture()
    services = build_services(ws, runtime=capture, app_config=app, literature=demo_literature())
    services.demo = False  # the real locality rules
    return services, capture


REMOTE = {"methods_reviewer": "anthropic:claude-x-1", "citation_reviewer": "openai:gpt-x-1"}
LOCAL = {"methods_reviewer": "ollama:qwen3:32b", "citation_reviewer": "ollama:llama3.3:70b"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _check_modes(folder: Path) -> None:
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for name in ("review.json", "review.md", "visible-text.txt", "hidden-text.json"):
        assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600, name


def _paper(tmp_path: Path) -> Path:
    path = tmp_path / "manuscript.pdf"
    path.write_bytes(_pdf(MANUSCRIPT))
    return path


async def test_remote_reviewers_are_refused_without_confirmation(workspace: Workspace, tmp_path: Path) -> None:
    services, capture = _services(workspace, REMOTE)
    home = tmp_path / "home"
    before = len(workspace.events.read_all())
    with pytest.raises(ExternalReviewRemote) as info:
        await review_external(services, _paper(tmp_path), home=home)
    assert "anthropic:claude-x-1" in info.value.details["models"]
    assert {r["locality"] for r in info.value.details["roles"]} == {"remote"}
    assert "Springer Nature" in info.value.details["warning"]
    assert capture.calls == []  # nothing was sent
    assert not (home / EXTERNAL_DIR).exists()
    assert len(workspace.events.read_all()) == before


async def test_a_confirmed_run_may_use_remote_models(workspace: Workspace, tmp_path: Path) -> None:
    services, capture = _services(workspace, REMOTE)
    result = await review_external(services, _paper(tmp_path), home=tmp_path / "home", confirm_remote=True)
    assert result["remote_confirmed"] is True and len(capture.calls) == 2
    assert result["kind"] == "external_review_aid"


async def test_local_reviewers_run_and_results_stay_in_a_local_folder(workspace: Workspace, tmp_path: Path) -> None:
    services, capture = _services(workspace, LOCAL, {"methods_reviewer": ["anthropic:claude-x-1"]})
    models = {m["model"]: m["locality"] for m in external_review_models(services)}
    assert models["ollama:qwen3:32b"] == "this_machine" and models["anthropic:claude-x-1"] == "remote"
    home = tmp_path / "home"
    before = [e.type for e in workspace.events.read_all()]
    result = await review_external(services, _paper(tmp_path), home=home)
    folder = Path(result["dir"])
    assert folder.parent == home / EXTERNAL_DIR
    _check_modes(folder)
    # the remote fallback was dropped: an unconfirmed run never falls back to a cloud model
    assert len(capture.calls) == 2
    assert all(m.provider == "ollama" for c in capture.calls for m in [c.model, *c.fallback_models])
    # hidden text was stripped before the reviewers saw the manuscript, and it is reported
    assert all(SECRET not in c.instructions and "A manuscript under review" in c.instructions for c in capture.calls)
    assert result["hidden_text"]["pieces"] == {"low_contrast": 1}
    review = _read(folder / "review.md")
    assert "IEEE" in review or "Springer" in review
    # the workspace got no paper event and no file: only the budget ledger records the calls' cost
    after = [e.type for e in workspace.events.read_all()]
    assert all(t.startswith("budget.") for t in after[len(before):]), after[len(before):]
    assert not (workspace.root / "papers").exists() or not any((workspace.root / "papers").iterdir())


async def test_the_results_folder_is_never_overwritten(workspace: Workspace, tmp_path: Path) -> None:
    services, _capture = _services(workspace, LOCAL)
    out = tmp_path / "out"
    out.mkdir()
    (out / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(PackDestinationExists):
        await review_external(services, _paper(tmp_path), home=tmp_path / "home", out=out)
    empty = tmp_path / "empty"
    empty.mkdir()
    result = await review_external(services, _paper(tmp_path), home=tmp_path / "home", out=empty)
    assert Path(result["dir"]) == empty and (empty / "review.json").is_file()


async def test_the_results_never_go_into_a_workspace(workspace: Workspace, tmp_path: Path) -> None:
    """A workspace's snapshots (``git add -A``) would commit the confidential manuscript: a results folder
    in the current workspace, in another registered one, or reached through a link into one is refused
    before the manuscript is read; so is an Orange home inside a workspace."""
    from orange_core.workspace import init_workspace

    services, capture = _services(workspace, LOCAL)
    home = tmp_path / "home"
    other = init_workspace(tmp_path / "other", name="Other workspace", git=False)  # registered
    other.close()
    link = tmp_path / "link"
    link.symlink_to(workspace.root, target_is_directory=True)
    before = len(workspace.events.read_all())
    for out in (workspace.root / "my-review", workspace.root / "papers" / "deep" / "review", link / "review",
                tmp_path / "other" / "review"):  # fmt: skip
        with pytest.raises(ExternalReviewInWorkspace) as info:
            await review_external(services, _paper(tmp_path), home=home, out=out)
        assert info.value.code == "papers.external_review_in_workspace"
        assert info.value.details["path"] == str(out) and info.value.details["workspace"] in (
            str(workspace.root.resolve()), str((tmp_path / "other").resolve()))  # fmt: skip
        assert not out.exists()
    with pytest.raises(ExternalReviewInWorkspace):  # the default folder under a home inside the workspace
        await review_external(services, _paper(tmp_path), home=workspace.root / "orange-home")
    assert capture.calls == [] and len(workspace.events.read_all()) == before
    assert not (workspace.root / "orange-home").exists()
    # outside every workspace: the results folder keeps itself out of any git repository around it
    result = await review_external(services, _paper(tmp_path), home=home, out=tmp_path / "outside")
    assert _read(Path(result["dir"]) / ".gitignore") == "*\n"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
async def test_a_results_folder_inside_a_git_repository_is_ignored_by_it(workspace: Workspace, tmp_path: Path) -> None:
    services, _capture = _services(workspace, LOCAL)
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout

    await asyncio.to_thread(git, "init", "-q")
    await review_external(services, _paper(tmp_path), home=tmp_path / "home", out=repo / "review")
    await asyncio.to_thread(git, "add", "-A")
    staged = await asyncio.to_thread(git, "status", "--porcelain")
    assert staged.strip() == "", staged


async def test_text_orange_cannot_decode_reaches_no_reviewer_as_garbage(workspace: Workspace, tmp_path: Path) -> None:
    """A manuscript whose font has no Unicode mapping Orange can use (Adobe-Identity, no /ToUnicode): the
    reviewers get U+FFFD there instead of the code points pypdf would guess (some read as digits), and
    the user gets a warning — no blocker."""
    from .test_visible_cid import _pdf as _cid_pdf
    from .test_visible_cid import _show

    path = tmp_path / "manuscript.pdf"
    path.write_bytes(_cid_pdf(b"BT /F1 12 Tf 72 720 Td (A manuscript under review) Tj ET " + _show(bytes.fromhex("00390035")),
                              ordering="Identity", supplement=0, name="Opaque"))  # fmt: skip
    services, capture = _services(workspace, LOCAL)
    result = await review_external(services, path, home=tmp_path / "home")
    [font] = result["hidden_text"]["undecodable"]
    assert font["font"] == "Opaque-Identity-H" and font["glyphs"] == 2 and font["reason"] == "unknown_collection"
    assert all("A manuscript under review" in c.instructions and "\ufffd\ufffd" in c.instructions for c in capture.calls)
    assert result["blockers"] == 0
    import json

    items = json.loads(_read(Path(result["dir"]) / "review.json"))["items"]
    [check] = [i for i in items if i["origin"] == "check"]
    assert check["code"] == "undecodable_text_external" and check["severity"] == "minor"
    assert "Opaque-Identity-H" in _read(Path(result["dir"]) / "review.md")


def test_the_manuscript_language_is_detected() -> None:
    from orange_core.papers.review_external import manuscript_language

    assert manuscript_language(["A manuscript under review", "Our method beats every baseline."]) == "en"
    assert manuscript_language(["本文提出一种新的图神经网络方法", "在 GLUE 上的结果很好。"]) == "zh-CN"
    assert manuscript_language(["1 2 3", "4"], "zh-CN") == "zh-CN"  # no letters: the fallback


async def test_reviewers_quote_a_manuscript_in_its_own_language(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Chinese-speaking user reviews an English manuscript: the reviewers write in the manuscript's
    language (their quotes must be its own words); Orange's own files speak the user's language."""
    monkeypatch.setattr(workspace.config.locale, "agent_language", "zh-CN")
    services, capture = _services(workspace, LOCAL)
    result = await review_external(services, _paper(tmp_path), home=tmp_path / "home")
    assert result["language"] == "en"
    assert {c.output_language for c in capture.calls} == {"en"}
    review = _read(Path(result["dir"]) / "review.md")
    assert "审稿辅助" in review and "可能是在试图操纵" in review  # hidden text, worded for someone else's manuscript
    import json

    items = json.loads(_read(Path(result["dir"]) / "review.json"))["items"]
    assert [i["code"] for i in items if i["origin"] == "check"] == ["hidden_text_external"]
