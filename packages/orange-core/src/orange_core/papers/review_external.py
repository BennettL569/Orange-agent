"""Reviewing someone else's manuscript (``orange paper review-external FILE.pdf``; plan §5.12;
``docs/dev/WRITING.md`` part 3 §6).

IEEE, Springer Nature and other publishers forbid reviewers to upload a manuscript under review to an AI
service that does not comply with their rules. So :func:`review_external`

* refuses (:class:`~orange_core.papers.errors.ExternalReviewRemote`) unless the primary model of every
  reviewer role runs on this computer or on the user's own server (``provider_locality``:
  ``this_machine`` / ``own_server``, ``docs/dev/COMPUTE.md``), or the user confirms remote models for
  this one run (``confirm_remote``; nothing is remembered). Without the confirmation a remote fallback
  model is dropped from the calls, so a failing local model never falls back to a cloud one;
* strips hidden text from the PDF exactly like the self-check (the reviewers get the visible text only);
* runs the reviewers in the manuscript's language (:func:`manuscript_language`), like the self-check runs
  them in the paper's: their quotes must be the manuscript's own words, never a translation;
* never searches the literature (no reference of the manuscript leaves the machine) and writes nothing
  into the workspace: no event and no file. The result goes only to a local folder
  (default ``~/.orange/reviews/external/<id>/``, created ``0700``; or ``out``, which must not exist or
  be an empty folder) that lies outside every workspace — the current one and every registered one,
  compared by real path (:class:`~orange_core.papers.errors.ExternalReviewInWorkspace`: a workspace's
  snapshots would commit the manuscript's text). The folder also gets a ``.gitignore`` of ``*``, so no
  git repository around it takes the files in. The budget ledger records the calls' cost (stage
  ``review_external``) as for any call, without content.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from orange_core.clock import utcnow
from orange_core.explore.services import ExploreServices
from orange_core.i18n import t
from orange_core.ids import new_id
from orange_core.papers import files as paper_files
from orange_core.papers import review as rv
from orange_core.papers.errors import (
    ExternalReviewInWorkspace,
    ExternalReviewRemote,
    PackDestinationExists,
    PackDestinationInvalid,
)
from orange_core.papers.review_schemas import CitationReviewDraft, MethodsReviewDraft
from orange_core.papers.reviewing import REVIEW_ROLES, reviewer_vars, settle_round, write_round_files
from orange_core.runtime_api import RuntimeFailure

__all__ = ["EXTERNAL_DIR", "check_external_models", "external_review_models", "manuscript_language", "review_external"]

log = logging.getLogger(__name__)

#: Default results folder under the Orange home (never inside a workspace).
EXTERNAL_DIR = Path("reviews") / "external"
_PROMPTS = {"methods_reviewer": "methods_reviewer.review", "citation_reviewer": "citation_reviewer.review"}


def external_review_models(s: ExploreServices) -> list[dict[str, Any]]:
    """Every model of the reviewer roles with where it runs: ``[{role, model, primary, locality}]``
    (DEMO mode: the scripted runtime runs offline, ``this_machine``)."""
    from orange_core.models.presets import load_presets, provider_locality

    presets = load_presets()
    out: list[dict[str, Any]] = []
    for role in REVIEW_ROLES:
        plan = s.route(role)
        plan.require_primary()
        for k, ref in enumerate(plan.models):
            locality = "this_machine" if s.demo else provider_locality(ref.provider, s.app_config.providers, presets)
            out.append({"role": role, "model": ref.ref, "primary": k == 0, "locality": locality})
    return out


def check_external_models(models: list[dict[str, Any]], confirm_remote: bool, language: str) -> None:
    """Refuse (:class:`~orange_core.papers.errors.ExternalReviewRemote`) when a primary reviewer model
    is remote and the user did not confirm remote models for this run. Used by :func:`review_external`
    and by the server's upload route, which checks before the manuscript touches the disk."""
    remote = [m for m in models if m["locality"] == "remote"]
    if any(m["primary"] for m in remote) and not confirm_remote:
        raise ExternalReviewRemote(
            "reviewing someone else's manuscript needs local models, or your confirmation for this run",
            details={
                "models": ", ".join(m["model"] for m in remote if m["primary"]),
                "roles": [{"role": m["role"], "model": m["model"], "locality": m["locality"]} for m in remote],
                "warning": t("papers.review.external.warning", language),
            },
        )


def manuscript_language(lines: list[str], fallback: str = "en") -> str:
    """``zh-CN`` when Chinese characters make up a fifth or more of the letters of the text, else ``en``
    (``fallback`` for a text without letters)."""
    cjk = latin = 0
    for line in lines:
        for ch in line:
            if "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf":
                cjk += 1
            elif ch.isascii() and ch.isalpha():
                latin += 1
    if cjk + latin == 0:
        return fallback
    return "zh-CN" if cjk * 5 >= cjk + latin else "en"


def _workspace_roots(s: ExploreServices) -> list[Path]:
    """The real paths of the current workspace and of every registered one."""
    from orange_core.workspace import list_registered_workspaces

    roots: list[Path] = []
    candidates: list[Any] = [getattr(getattr(s, "workspace", None), "root", None)]
    try:
        candidates += [w.path for w in list_registered_workspaces()]
    except Exception as exc:  # an unreadable registry: the current workspace is still checked
        log.warning("workspace registry not read: %s", exc)
    for path in candidates:
        if path:
            try:
                roots.append(Path(os.path.realpath(path)))
            except (OSError, ValueError):
                continue
    return roots


def _refuse_workspace_folder(folder: Path, roots: list[Path]) -> None:
    """Refuse a results folder inside a workspace (by real path: a link into one is inside too)."""
    real = Path(os.path.realpath(folder))
    for root in roots:
        if real == root or root in real.parents:
            raise ExternalReviewInWorkspace(
                f"{folder} is inside the workspace {root}", details={"path": str(folder), "workspace": str(root)}
            )


def _destination(out: Path | None, home: Path, review_id: str, roots: list[Path]) -> Path:
    _refuse_workspace_folder(out if out is not None else home / EXTERNAL_DIR / review_id, roots)
    if out is None:
        folder = home / EXTERNAL_DIR / review_id
        folder.mkdir(parents=True, exist_ok=False, mode=0o700)
        os.chmod(home / EXTERNAL_DIR, 0o700)
        return folder
    if not out.is_absolute():
        raise PackDestinationInvalid("give an absolute folder", details={"reason": "not_absolute", "path": str(out)})
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise PackDestinationExists(f"{out} exists", details={"path": str(out)})
    if out.is_dir() and any(out.iterdir()):
        raise PackDestinationExists(f"{out} is not empty", details={"path": str(out)})
    if not out.parent.is_dir():
        raise PackDestinationInvalid("the parent folder does not exist", details={"reason": "parent_missing", "path": str(out)})
    out.mkdir(exist_ok=True, mode=0o700)
    return out


async def _call(
    s: ExploreServices, role: str, vars: dict[str, Any], output: Any, allowed: set[str], idem: str, language: str
) -> dict[str, Any]:
    """One reviewer call with only the ``allowed`` models (a remote fallback never runs unconfirmed)."""
    from orange_core.explore.pipelines import _result_payload

    attribution = s.attribution(role, stage="review_external")
    call = s.make_call(
        role, _PROMPTS[role], vars, output, attribution=attribution, metadata={"idem": idem}, language=language,
    )  # fmt: skip
    if call.model.ref not in allowed:
        raise ExternalReviewRemote("the reviewer model is not local", details={"models": call.model.ref})
    call = call.model_copy(update={"fallback_models": [m for m in call.fallback_models if m.ref in allowed]})
    try:
        result = await s.runtime.run(call)
    except RuntimeFailure as exc:
        return {"error": {"code": exc.code, "message": exc.message}, "model": call.model.ref}
    if result.output is None:
        return {"error": {"code": "runtime.empty_result", "message": "empty result"}, "model": call.model.ref}
    return _result_payload(s, result)


async def review_external(
    s: ExploreServices,
    pdf: Path,
    *,
    home: Path,
    out: Path | None = None,
    confirm_remote: bool = False,
) -> dict[str, Any]:
    """Review the manuscript ``pdf`` (module docstring); returns the summary and the folder."""
    from orange_core.papers.visible import extract_visible_text

    models = external_review_models(s)
    check_external_models(models, confirm_remote, s.agent_language)
    remote = [m for m in models if m["locality"] == "remote"]
    allowed = {m["model"] for m in models if confirm_remote or m["locality"] != "remote"}
    review_id = new_id("xrev")
    roots = _workspace_roots(s)
    # refused before the manuscript is read: its results never go into a workspace
    _refuse_workspace_folder(out if out is not None else home / EXTERNAL_DIR / review_id, roots)
    visible = await asyncio.to_thread(extract_visible_text, pdf)  # CPU-bound: not on the event loop
    numbered = visible.numbered()
    folder = _destination(out, home, review_id, roots)
    view = {
        "lines": [[p, line] for p, line in visible.lines()],
        "numbered": numbered[:300_000],
        "truncated": len(numbered) > 300_000,
        "pages": len(visible.pages),
        "report": visible.report.model_dump(mode="json"),
        "pdf_sha256": visible.pdf_sha256,
        "sources_sha256": None,
    }
    language = manuscript_language([line for _p, line in visible.lines()], s.agent_language)
    st = {"paper_id": "external", "title": "", "type": None, "language": language, "venue": None, "sections": [],
          "locale": s.agent_language}  # fmt: skip
    inputs = {"values": [], "runs": [], "lint": {}, "claims": [], "rigor": [], "citations": [], "citekeys": [],
              "citation_findings": [], "hidden": view["report"], "build": {}, "disclosure": {}}  # fmt: skip
    variables = reviewer_vars(st, inputs, view, external=True)
    try:
        methods = await _call(
            s, "methods_reviewer", variables["methods"], MethodsReviewDraft, allowed, f"{review_id}:methods", language
        )
        citations = await _call(
            s, "citation_reviewer", variables["citations"], CitationReviewDraft, allowed, f"{review_id}:citations",
            language,
        )
    except BaseException:
        if not any(folder.iterdir()):  # nothing was written: leave no empty folder behind
            folder.rmdir()
        raise
    rnd = settle_round(
        st, inputs, view, methods, citations, round_no=1, job_id=None, created_at=utcnow().isoformat(), external=True
    )
    write_round_files(folder, rnd, view, s.agent_language, pdf.name)  # never through a link
    paper_files.write_text(folder, folder / ".gitignore", "*\n")  # no repository around it takes the files in
    for child in folder.iterdir():
        if not child.is_symlink():  # a link put there meanwhile: its target's mode is not changed
            os.chmod(child, 0o600)
    counts = rv.severity_counts(rnd.items)
    return {
        "id": review_id,
        "kind": rnd.kind,
        "dir": str(folder),
        "file": pdf.name,
        "pages": view["pages"],
        "blockers": counts["blocker"],
        "majors": counts["major"],
        "minors": counts["minor"],
        "dropped": len(rnd.dropped),
        "hidden_text": rnd.hidden_text,
        "reviewers": rnd.reviewers,
        "models": [m for m in models if m["model"] in allowed],
        "remote_confirmed": bool(confirm_remote and remote),
        "language": language,
        "warning": t("papers.review.external.warning", s.agent_language),
        "items": [item.model_dump(mode="json") for item in rnd.items],
    }
