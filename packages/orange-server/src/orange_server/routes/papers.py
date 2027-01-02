"""Writing packages (plan M1a node 2) and paper projects (``docs/dev/WRITING.md``).

Paper projects (``orange_core.papers.PaperService``):

* ``GET …/papers?all=`` → ``{items: [Paper]}`` (archived papers only with ``all``);
* ``POST …/papers`` ``{title, type?, paper_language?, venue?, template?, points?, experiments?, runs?,
  authors?: [{name, affiliation?, email?, orcid?, corresponding?}], keywords?, prefix?}`` → 201 the
  paper; an author that names Orange or a language model → 422 ``papers.ai_author_forbidden``;
* ``GET …/papers:templates?venue=&language=`` → ``{items: [template]}`` (project, user and built-in templates;
  ``venues``: whose official template it is; with ``venue``: ``official`` says whether it is one of this venue
  for papers in ``language``, those first, the automatic choice at the top; ``imported``; ``state``: ``ready |
  failed | changed``, only a ready one can be used; ``open_places``: ``[{code, items}]``, what Orange leaves empty
  in every paper; ``short_title``: it has a place for one; ``hides_user_template``; ``papers``: the ids of those
  of this project that use it);
* ``POST …/papers:templates`` ``{name, content_base64 | files: [{path, content_base64: str | null}], venue?, title?,
  sample?, replace?}`` → 201 ``{template, report}``: an official template as its publisher offers it, a zip or the
  files of a folder (``null``: a file that is only named), added to the user's own folder and tried (some seconds of
  TeX). Nothing of it is kept on an error: 409 ``papers.template_choose_sample`` (``details.candidates``: ask again
  with ``sample``), 409 ``papers.template_exists`` (``details.papers``; ``replace`` only for one of the user's own),
  422 ``papers.template_*``, 424 ``papers.tex_not_found``. A template whose sample does not build is kept and not
  ``ready``. No path on this computer is taken;
* ``GET …/papers:templates/{tid}`` → ``{template, report}``; ``report`` (``null`` for one made by hand): ``{imported_at,
  source, sample, licence, supported, main, pdf, notes: [{code, items}], unused: [{why, count, files}], trial: {ok,
  pages, columns, found, missing, errors, sample_text, …}}``; ``POST …/papers:templates/{tid}/trial`` → the same after
  another build of the sample; ``GET …/papers:templates/{tid}/sample`` → its PDF, inline;
  ``DELETE …/papers:templates/{tid}`` → ``{papers: [id]}``, those of this project that used it (one of the user's own
  templates, else 404 ``papers.template_not_found``, ``details.layer``: where the one of this id is);
* ``PATCH …/papers:templates/{tid}`` ``{venues: [id]}`` → the template: whose official template it is (only one
  in the user's own folder, else 404 ``papers.template_not_found``; a venue that is added needs a profile, else
  404 ``venues.not_found``);
* ``GET …/papers/{pid}`` → the paper plus ``toml`` (paper.toml), ``toml_file_sha256`` (of that file), ``page_limit``
  (``{pages, counts, own}``; ``own``: set for this paper, not by the venue's profile), ``files``, ``actions``
  and ``format``: what the last build looks like (``{verdict, state: passed | failed | not_compared, venue:
  {id, name, url}, limit, own_limit, profile_limit, counts, counted, template, template_name,
  template_layer, open_places, short_title, text_within, uncounted: [section title], pages: {total, main, with_references, text_end, used,
  columns}, issues: [{code, kind, number?, what?, file?, line?, …}], more, unchecked}``; ``null`` before the
  first build; without ``pages``, ``issues``, ``counted`` … when the last build has no such facts; when no build can
  use the template, also before the first one, ``verdict`` is ``template_missing | template_invalid |
  template_language | template_not_ready``, and ``problem`` (``{reason, file?, line?, …}``) or ``detail`` (the language) says why);
  ``author_names`` (also in ``format``): ``{setting: auto | print | omit, venue, blind, case: printed | omitted_venue |
  omitted_own | printed_blind | hidden | not_written, accepted, outdated, acknowledgements_left_out, switches?, main?}``;
  when they are left out, ``format.places`` (``[{code, file?, line?, page?, name?, count?, host?, blocking, accepted, hash}]``,
  and ``more_places``) says where the paper still shows who the authors are;
* ``PUT …/papers/{pid}/format`` ``{venue?, template?, page_limit?, page_limit_counts?, short_title?, names?: auto | print |
  omit, toml_sha256?}`` → the paper: changes only these lines of paper.toml (``null`` removes one, a missing key stays as it is).
  ``toml_sha256`` is the file the client saw (a changed one → 409 ``conflict``); a file that Orange cannot
  change safely → 422 ``papers.toml_not_editable`` with the line to write by hand;
* ``POST …/papers/{pid}/format/accept`` ``{gate: names_printed | not_anonymous, reason, revision?}`` → the paper: the user
  accepts this open gate (``not_anonymous``: every place of ``format.places`` that blocks, and as many more as were only counted); not open → 409
  ``papers.format_nothing_to_accept``; ``revision``: of the paper the client saw (a changed one → 409 ``conflict``);
* ``POST …/papers/{pid}/values`` → regenerates ``orange-values.tex`` → ``{values, runs, excluded}``;
* ``GET …/papers/{pid}/values`` → the same shape read-only (nothing written, no event) plus
  ``keys_used`` (sorted ``\\ov`` / ``\\ovn`` keys the body uses), ``unknown_keys`` (used but no value of
  this paper) and, when the body cannot be read (a linked section, a broken template), ``keys_used:
  null``, ``unknown_keys: null`` and ``keys_error: {code, message, details}``;
* ``POST …/papers/{pid}/lint-numbers`` → ``{ok, files, findings, raw, keys_used}``;
* ``POST …/papers/{pid}/cite-check`` ``{recheck_retractions?: true}`` → ``{ok, submittable, cited,
  bib_keys, findings, …, retractions, retractions_error?}`` (writes ``library.bib``). First the retraction
  status of the cited library entries not checked within a day is asked again (only their DOIs are sent;
  ``retractions`` is the re-check report, ``null`` when nothing needed it; a re-check that cannot run is
  reported in ``retractions_error`` and never fails the cite-check — the submittable gate
  ``retractions_unchecked`` decides; ``routes/references.py``);
* ``POST …/papers/{pid}/build`` ``{engine?: auto|texlive|docker|tectonic, timeout_s?}`` → the build
  result (synchronous; ``ok: false`` with ``stage`` and ``errors`` when it fails; no TeX → 424
  ``papers.tex_not_found``; a build of the same paper running → 409 ``papers.build_running``);
* ``POST …/papers/{pid}/word`` ``{csl?, reference_doc?, timeout_s?}`` → the one-way Word result
  (a failing export is a result; missing/old/Lua-less pandoc → 424, invalid options → 422, a parallel
  export → 409); ``GET …/word`` → the last report; ``GET …/word/file`` → the DOCX bytes whose hash
  the last successful export recorded (attachment, ``nosniff``);
* ``GET …/papers/{pid}/gates`` → ``{items: [failing gate]}`` of the submittable state;
* ``POST …/papers/{pid}/mark`` ``{action, reason?, revision?}`` → the paper (``confirm_outline`` — an
  empty ``outline.md`` or the untouched scaffold is refused, 409 ``papers.invalid_transition`` with
  ``details.reason = no_outline`` —, ``mark_submittable`` — only when every gate passes, else 409
  ``papers.invalid_transition`` with ``details.failing``; the cited entries' retraction status is
  re-checked first, like ``cite-check`` —, ``reopen``, ``cancel``, ``resume``,
  ``archive``, ``restore``);
* ``GET …/papers/{pid}/pdf`` → the PDF of the last successful build (a download; ``?inline=true``
  serves the same bytes for the browser's own PDF viewer in a same-origin iframe: ``inline``
  disposition, ``X-Frame-Options: SAMEORIGIN``, ``Content-Security-Policy: frame-ancestors 'self'``,
  ``nosniff``, ``no-store`` — no ``sandbox``, no ``object-src``; other query parameters are ignored);
* read-only views for the web paper page: ``GET …/papers/{pid}/build/log`` → ``{log, bytes, truncated,
  stage, ok, file, running}`` (the end of ``build/main.log`` of the last build; ``log: null`` when that
  build stopped before TeX ran, and while a build of the paper runs — ``running: true``); ``GET …/papers/{pid}/sections`` → ``{items: [{name, kind, file, exists,
  link, written_by_orange, bytes, sha256}]}``; ``GET …/papers/{pid}/sections/{name}`` → ``{name, kind, file,
  exists, text, bytes, truncated, sha256}`` (a name that is not a section of the paper → 422
  ``papers.section_invalid``); ``GET …/papers/{pid}/ai-use`` → ``{items: [ledger entry], disclosure:
  {include, required, placements, in_paper, outside, recorded, needs_statement, text}, file,
  submission_file}``.

The paper (``GET …/papers/{pid}`` and every response that returns it) carries ``history`` (its
timeline) and ``last_build.issues`` (the first errors and warnings of the last build, with file and line).

The writing job (``docs/dev/WRITING.md`` part 2):

* ``POST …/papers/{pid}/write`` ``{sections?, engine?, timeout_s?, budget?}`` → 202 the job (kind
  ``write``; follow it with the workspace SSE stream like an exploration). Refused before a job
  exists: unknown paper 404, a cancelled / archived / reviewed paper 409 ``papers.invalid_transition``,
  a venue whose AI-use policy prohibits AI-generated text 422 ``papers.ai_text_prohibited``, a second
  writing job of the paper 409 ``papers.writing_running``, an active review job of the paper 409
  ``papers.review_running``;
* ``GET …/papers/{pid}/outline`` → ``{markdown, outline, status, confirmed, scaffold, question_id, …}``
  (``scaffold``: still the template ``create`` wrote, nothing to confirm yet);
* ``POST …/papers/{pid}/outline`` ``{action: confirm|revise, note?}`` → answers the writing job's
  blocking outline question (the job continues at once) — or, with no question open, ``confirm`` is the
  ``confirm_outline`` action (409 ``papers.outline_not_pending`` when nothing waits for it). A
  confirmation of an empty or untouched outline is refused before the question is answered (409
  ``papers.invalid_transition``, ``no_outline``): the question stays open. The answer
  is read as the inbox reads it (``outline_answer_action``): ``confirm`` with a note that is not a plain
  confirmation word ("confirm, but drop C1") is a change request — the outline stays unconfirmed and
  the job revises it with the note; with no question open such a request is refused like ``revise``;
* ``GET …/papers/{pid}/references?all=`` → proposed references (verified candidates for citations a
  section asked for); ``POST …/papers/{pid}/references/{rid}/accept`` ``{candidate?}`` adds one to the
  library (a later revision may cite it); ``POST …/references/{rid}/dismiss``.

* ``PUT …/papers/{pid}/outline`` ``{markdown, sha256}`` → the outline view: the user's own edit of
  ``outline.md`` before it is confirmed (``draft`` / ``outline_pending``; else 409
  ``papers.outline_not_pending``); ``sha256`` is the one of the text the edit was based on (stale → 409
  ``conflict``). A waiting writing job reads the file back when the outline is confirmed; a writing job
  whose outliner was running when the edit was saved does not write its proposal over it (it starts
  the outliner again from the user's text).

``mark`` with ``confirm_outline`` while a writing job waits for the outline also answers its question.

The review stage (``docs/dev/WRITING.md`` part 3; every review is a pre-submission self-check):

* ``POST …/papers/{pid}/review`` ``{rounds?, revise?, engine?, timeout_s?, budget?}`` → 202 the job (kind
  ``review``): build if needed → visible text of the PDF (hidden text stripped) → methods and citation
  reviewers → Orange's checks → revise → re-review, at most ``rounds`` rounds (default ``paper.toml``
  ``[review] max_rounds`` = 2). Refused before a job exists: unknown paper 404, a paper that cannot be
  reviewed now (no sections yet, submittable, cancelled, archived) 409 ``papers.invalid_transition``, a
  second review job of the paper 409 ``papers.review_running``, an active writing job of the paper 409
  ``papers.writing_running``;
* ``GET …/papers/{pid}/reviews`` → ``{items: [round summary], last_review, review_waived}``;
  ``GET …/papers/{pid}/reviews/{round}`` (1–6 ASCII digits or ``latest``) → the round's ``review.json`` plus
  ``markdown``, ``response`` (the item → change mapping of the revision that followed) and ``accepted``;
* ``POST …/papers/{pid}/review/accept`` ``{items?, reason}`` → the paper: the user accepts the open
  blockers of the latest round (all, or ``items``), recorded as ``paper.review_accepted``; without
  ``items`` a round of earlier sources is also accepted for the current ones (gate ``review_outdated``);
  without any round it waives the self-check. Unknown item 404 ``papers.review_item_not_found``, nothing
  open and nothing outdated 409 ``papers.review_nothing_to_accept``;
* ``GET …/papers:review-external`` → the preflight of an external review (no manuscript involved):
  ``{models: [{role, model, primary, locality}], needs_confirmation, remote_fallbacks, warning,
  default_dir}`` — the reviewer models exactly as the POST computes them (a role without a routed
  model → the routing error), whether a remote primary needs confirmation, whether only fallbacks are
  remote, the publishers' warning in the agent language and the default results folder (``~`` for the
  user's home);
* ``POST …/papers:review-external`` ``{path | name + content_base64, out?, confirm_remote?}`` → someone
  else's manuscript, synchronously, results only in a local folder (default
  ``~/.orange/reviews/external/<id>/``): refused with 409 ``papers.external_review_remote`` unless every
  reviewer role runs on this computer or the user's own server, or ``confirm_remote`` is true for this
  request; the response carries the publishers' ``warning`` and the round's ``items``. Exactly one of
  ``path`` (a PDF on this machine) and ``content_base64`` (an upload ≤ 10 MiB, ``name`` kept for
  ``review.md``); both or neither → 422 ``papers.pdf_unreadable`` ``details.reason = source``. An upload
  is validated and decoded first (``invalid_base64`` / ``empty`` / ``upload_too_large`` / ``not_pdf``),
  the models are checked before anything is written, then the bytes go to a private temporary folder
  outside every workspace (``<home>/reviews/external/.incoming/<random>/``, folders ``0700``, file
  ``0600``, the folder chain checked for links before it is created; copies older than six hours are
  cleaned up first) and are deleted after the review — also on refusal, failure or disconnect. A results folder
  inside the current or any registered workspace (by real path) is refused before the PDF is read: 409
  ``papers.external_review_in_workspace`` (a workspace's snapshots would commit the manuscript's text).
  Unreadable PDF 422 ``papers.pdf_unreadable``.

Citation support check (``docs/dev/WRITING.md`` part 5):

* ``GET …/papers/{pid}/cite-support?refresh=`` → ``{report | null, markdown | null, fresh: [item ids] | null,
  estimate | null, source_error?}``: read-only, no writes, no model or embedding call; when a section file
  cannot be read (``papers.source_unreadable``), still returns any intact report with ``fresh: null``,
  ``estimate: null`` and ``source_error: {code, message, details}``. ``estimate`` counts pairs, distinct open
  model calls, cached pairs, skipped pairs and ``cannot_check`` reasons (and by basis);
* ``POST …/papers/{pid}/cite-support`` ``{budget?, models?, refresh?}`` → 202 the job (kind
  ``cite_support``). Refused before a job exists: unknown paper 404, cancelled / archived paper 409
  ``papers.invalid_transition``, a linked ``cite-support/``, report file or cache folder 422
  ``papers.file_link``, an unreadable section file 422 ``papers.source_unreadable``, a second active
  check of the paper 409 ``papers.cite_support_running``. Runs independently of writing and review
  jobs.

Writing packages:

* ``POST …/papers:pack`` ``{points: [P0007, …], venue?, out?, zip?}`` → 201 ``{name, path, zip,
  files, bytes, in_workspace, download?, manifest, warnings}``. Builds the package of the points
  (``orange_core.papers``) and writes it to ``out`` — an absolute path on this machine chosen by the
  (authenticated) user; an existing folder receives the package inside it — or, by default, to
  ``papers/packs/`` in the workspace (git-ignored). Unknown points → 404 ``point.not_found``; points
  that did not pass verification are packed with a ``point_not_verified`` warning. Nothing is ever
  overwritten (409 ``papers.destination_exists``). ``download`` is the API path of a zip in
  ``papers/packs/`` (for the browser). ``relative_path`` is the package's path in the workspace as
  the user sees it (``papers/packs/<name>``), also when ``papers/`` or ``papers/packs/`` is a link to
  a folder elsewhere (another disk): the package is then written through the link, ``in_workspace``
  stays true and the download works, because that folder is the workspace's own packs folder.
* ``GET …/papers/packs/{name}`` → a zip from ``papers/packs/`` as a download (name checked, no links,
  real-path containment).

A file of the paper folder that is a link, or lies outside it, is never read or written through:
every route that would read or write it answers 422 ``papers.file_link`` (``details.file``;
``orange_core.papers.files``) — the section view, ``GET`` / ``PUT …/outline``, the confirmation, the
writing job's start, ``values``, ``cite-check`` and the build.

Warnings are codes (``papers.warning.<code>``); clients localize them.
"""

from __future__ import annotations

import inspect
import logging
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from orange_core.errors import ValidationFailed
from orange_core.papers import MAX_POINTS, export_writing_pack, find_pack, packs_dir, templatestore
from orange_core.papers import files as paper_files
from orange_core.papers.engine import DEFAULT_TIMEOUT_S, MAX_TIMEOUT_S
from orange_core.papers.errors import TemplateFileType, TemplateNotFound
from orange_core.papers.templatefiles import (
    MAX_MEMBERS,
    MAX_UPLOAD_BYTES,
    Source,
    read_files,
    read_zip,
    too_big,
)
from orange_core.papers.templates import SAMPLE_PDF, Template, get_template
from orange_core.shared_types import PageCount
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, LocalPath, StateDep, WorkspaceDep, items
from orange_server.routes.points import MAX_PDF_BASE64_CHARS, decode_base64
from orange_server.routes.references import recheck_cited

router = APIRouter(tags=["papers"])
log = logging.getLogger(__name__)


class PackRequest(BaseModel):
    points: list[Annotated[str, Field(min_length=1, max_length=16)]] = Field(
        min_length=1, max_length=MAX_POINTS, description="Research points (P0007 …)"
    )
    venue: str | None = Field(default=None, max_length=128, description="Venue or tier profile id")
    out: LocalPath | None = Field(
        default=None, description="Absolute destination (folder or file); default papers/packs/"
    )
    zip: bool = Field(default=False, description="Write one .zip file instead of a folder")


@router.post("/workspaces/{ws}/papers:pack", status_code=201)
def create_pack(ow: WorkspaceDep, body: Annotated[PackRequest, Body()]) -> dict[str, Any]:
    """Export a writing package (see the module docstring)."""
    pack, result = export_writing_pack(
        ow.workspace, body.points, venue=body.venue or None, out=body.out, as_zip=body.zip, venues=ow.venues
    )
    packs = packs_dir(ow.workspace)
    in_workspace = result.path.parent == packs.resolve()
    out: dict[str, Any] = {
        "name": result.path.name,
        "path": str(result.path),
        "zip": result.zip,
        "files": result.files,
        "bytes": result.bytes,
        "in_workspace": in_workspace,
        "manifest": pack.manifest.model_dump(mode="json", exclude_none=True),
        "warnings": [w.model_dump(mode="json", exclude_none=True) for w in pack.manifest.warnings],
    }
    if in_workspace:
        # the logical path (``papers/packs/<name>``), not the resolved one: a linked packs folder
        # resolves outside the workspace root
        try:
            out["relative_path"] = (packs.relative_to(ow.workspace.root) / result.path.name).as_posix()
        except ValueError:
            pass
        if result.zip:
            out["download"] = f"/api/workspaces/{ow.id}/papers/packs/{result.path.name}"
    return out


@router.get("/workspaces/{ws}/papers/packs/{name}")
def download_pack(ow: WorkspaceDep, name: str) -> FileResponse:
    """A zip writing package of ``papers/packs/`` (404 ``papers.pack_not_found`` otherwise)."""
    path = find_pack(ow.workspace, name)
    return FileResponse(path, media_type="application/zip", filename=path.name)


# ============================================================================================
# paper projects
# ============================================================================================

_ID = Annotated[str, Field(min_length=1, max_length=16)]


class AuthorBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    affiliation: str | None = Field(default=None, max_length=300)
    email: str | None = Field(default=None, max_length=254)
    orcid: str | None = Field(default=None, max_length=40)
    corresponding: bool = False


class CreatePaperRequest(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    type: Literal["empirical", "survey", "theory", "position"] = "empirical"
    paper_language: str | None = Field(default=None, max_length=16)
    venue: str | None = Field(default=None, max_length=128)
    template: str | None = Field(default=None, max_length=64)
    points: list[_ID] = Field(default_factory=list, max_length=50)
    experiments: list[_ID] = Field(default_factory=list, max_length=200)
    runs: list[_ID] = Field(default_factory=list, max_length=2000)
    authors: list[AuthorBody] = Field(default_factory=list, max_length=100)
    keywords: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=30)
    prefix: str = Field(default="W", min_length=1, max_length=3)


class BuildRequest(BaseModel):
    engine: Literal["auto", "texlive", "docker", "tectonic"] = "auto"
    timeout_s: int = Field(default=DEFAULT_TIMEOUT_S, ge=10, le=MAX_TIMEOUT_S)


class WordRequest(BaseModel):
    csl: str | None = Field(default=None, max_length=1024)
    reference_doc: str | None = Field(default=None, max_length=1024)
    timeout_s: int = Field(default=120, ge=10, le=600)


class MarkPaperRequest(BaseModel):
    action: str = Field(min_length=1, max_length=32)
    reason: str | None = Field(default=None, max_length=2_000)
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")


@router.get("/workspaces/{ws}/papers")
def list_papers(
    ow: WorkspaceDep, all: Annotated[bool, Query(description="Include archived papers")] = False
) -> dict[str, Any]:
    return items([p.as_json() for p in ow.papers.list(include_archived=all)])


@router.post("/workspaces/{ws}/papers", status_code=201)
def create_paper(
    ow: WorkspaceDep, actor: ActorDep, body: Annotated[CreatePaperRequest, Body()]
) -> dict[str, Any]:
    paper = ow.papers.create(
        title=body.title,
        type=body.type,
        paper_language=body.paper_language,
        venue=body.venue,
        template=body.template,
        points=body.points,
        experiments=body.experiments,
        runs=body.runs,
        authors=[a.model_dump(exclude_none=True) for a in body.authors],
        keywords=body.keywords,
        prefix=body.prefix,
        actor=actor,
    )
    return ow.papers.detail(paper.id)


@router.get("/workspaces/{ws}/papers:templates")
def paper_templates(
    ow: WorkspaceDep,
    venue: Annotated[str | None, Query(max_length=128, description="Mark and list first its official ones")] = None,
    language: Annotated[str, Query(max_length=16)] = "en",
) -> dict[str, Any]:
    templates = ow.papers.templates(ow.workspace.config.locale.ui_locale)
    if not venue:
        return items(templates)
    official = [t.id for t in ow.papers.venue_templates(venue, language)]
    templates.sort(key=lambda t: official.index(t["id"]) if t["id"] in official else len(official))
    return items([{**t, "official": t["id"] in official} for t in templates])


def _with_report(ow: WorkspaceDep, template: Template) -> dict[str, Any]:
    return {
        "template": template.as_json(ow.workspace.config.locale.ui_locale),
        "report": templatestore.describe(template),
    }


class TemplateFile(BaseModel):
    path: str = Field(min_length=1, max_length=1024, description="From the chosen folder, with /")
    content_base64: str | None = Field(description="null: a file that is only named")


class AddTemplateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255, description="Of the zip file or the folder")
    content_base64: str | None = Field(default=None, description="The zip (at most 10 MB)")
    files: list[TemplateFile] | None = Field(default=None, max_length=MAX_MEMBERS, description="The files of a folder")
    venue: str | None = Field(default=None, max_length=128, description="Whose official template it is")
    title: str | None = Field(default=None, max_length=80, description="Name of the template, with the year")
    sample: str | None = Field(default=None, max_length=1024, description="Path of the sample paper to use")
    replace: bool = False


def _decoded(content: str, name: str) -> bytes:
    try:
        return decode_base64(content, TemplateFileType, name)
    except TemplateFileType as exc:
        raise TemplateFileType(exc.message, details={"file": name, "kind": "damaged"}) from exc


def _template_source(body: AddTemplateRequest) -> Source:
    """What the client sent, decoded. The sizes are checked here: nothing larger is a template."""
    if (body.files is None) == (body.content_base64 is None):
        raise ValidationFailed("give exactly one of content_base64 and files", details={"fields": ["content_base64", "files"]})
    if body.files is not None:
        files = [(f.path, None if f.content_base64 is None else _decoded(f.content_base64, f.path)) for f in body.files]
        if sum(len(data or b"") for _, data in files) > MAX_UPLOAD_BYTES:
            raise too_big(MAX_UPLOAD_BYTES)
        return read_files(files, body.name)
    data = _decoded(body.content_base64 or "", body.name)
    if len(data) > MAX_UPLOAD_BYTES:
        raise too_big(MAX_UPLOAD_BYTES)
    return read_zip(data, body.name)


@router.post("/workspaces/{ws}/papers:templates", status_code=201)
def add_paper_template(ow: WorkspaceDep, body: Annotated[AddTemplateRequest, Body()]) -> dict[str, Any]:
    """Add an official template and try it (see the module docstring)."""
    template = ow.papers.add_template(
        _template_source(body), name=body.title, venue=body.venue, sample=body.sample, replace=body.replace
    )
    return _with_report(ow, template)


@router.get("/workspaces/{ws}/papers:templates/{tid}")
def paper_template(ow: WorkspaceDep, tid: str) -> dict[str, Any]:
    return _with_report(ow, get_template(ow.workspace, tid))


@router.post("/workspaces/{ws}/papers:templates/{tid}/trial")
def try_paper_template(ow: WorkspaceDep, tid: str) -> dict[str, Any]:
    return _with_report(ow, ow.papers.try_template(tid))


@router.get("/workspaces/{ws}/papers:templates/{tid}/sample")
def paper_template_sample(ow: WorkspaceDep, tid: str) -> Response:
    """The PDF of the last trial that TeX finished."""
    template = get_template(ow.workspace, tid)
    try:
        data = paper_files.read_bytes(template.root, template.root / SAMPLE_PDF)
    except OSError as exc:
        raise TemplateNotFound(f"template {tid} has no sample PDF", details={"template": tid, "layer": "none"}) from exc
    return _inline_pdf(data, tid)


@router.delete("/workspaces/{ws}/papers:templates/{tid}")
def remove_paper_template(ow: WorkspaceDep, tid: str) -> dict[str, Any]:
    return {"papers": ow.papers.remove_template(tid)}


class TemplateVenuesRequest(BaseModel):
    venues: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        max_length=50, description="The venues whose official template this is"
    )


@router.patch("/workspaces/{ws}/papers:templates/{tid}")
def paper_template_venues(
    ow: WorkspaceDep, tid: str, body: Annotated[TemplateVenuesRequest, Body()]
) -> dict[str, Any]:
    template = ow.papers.set_template_venues(tid, body.venues)
    return template.as_json(ow.workspace.config.locale.ui_locale)


@router.get("/workspaces/{ws}/papers/{pid}")
def get_paper(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    return ow.papers.detail(pid)


class PaperFormatRequest(BaseModel):
    venue: str | None = Field(default=None, max_length=128)
    template: str | None = Field(default=None, max_length=64, description="null: the template is chosen by Orange")
    page_limit: int | None = Field(default=None, ge=1, le=1000, description="null: as the venue's profile says")
    page_limit_counts: PageCount | None = None
    short_title: str | None = Field(default=None, max_length=100, description="For the page head, where the template has one")
    names: Literal["auto", "print", "omit"] | None = Field(
        default=None, description="Author names in the PDF; auto and null: left out when the venue reviews blind"
    )
    toml_sha256: str | None = Field(
        default=None, min_length=64, max_length=64, description="Of the paper.toml the client saw (stale → 409)"
    )


@router.put("/workspaces/{ws}/papers/{pid}/format")
def set_paper_format(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[PaperFormatRequest, Body()]
) -> dict[str, Any]:
    """Venue, template, page limit and author names of the paper (see the module docstring)."""
    changes = body.model_dump(include=body.model_fields_set - {"toml_sha256"})
    ow.papers.set_format(pid, changes, toml_sha256=body.toml_sha256, actor=actor)
    return ow.papers.detail(pid)


class AcceptFormatRequest(BaseModel):
    gate: Literal["names_printed", "not_anonymous"]
    reason: str = Field(min_length=1, max_length=2_000, description="Why the gate is accepted")
    revision: int | None = Field(default=None, ge=0, description="Of the paper the client saw (stale → 409)")


@router.post("/workspaces/{ws}/papers/{pid}/format/accept")
def accept_paper_format(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[AcceptFormatRequest, Body()]
) -> dict[str, Any]:
    ow.papers.accept_format(pid, body.gate, reason=body.reason, expected_revision=body.revision, actor=actor)
    return ow.papers.detail(pid)


@router.post("/workspaces/{ws}/papers/{pid}/values")
def paper_values(ow: WorkspaceDep, actor: ActorDep, pid: str) -> dict[str, Any]:
    result = ow.papers.values(pid, actor=actor)
    paper = ow.papers.get(pid)
    return {
        "paper": paper.id,
        "file": f"{paper.dir}/orange-values.tex",
        "values": [v.as_json() for v in result.values],
        "runs": result.runs,
        "excluded": result.excluded,
        "unused_formats": result.unused_formats,
    }


@router.get("/workspaces/{ws}/papers/{pid}/values")
def paper_values_view(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    """The paper's ledger values, read-only: nothing is written and no event is appended (the web's
    "Numbers from the ledger" panel; see the module docstring)."""
    return ow.papers.values_view(pid)


@router.post("/workspaces/{ws}/papers/{pid}/lint-numbers")
def paper_lint_numbers(ow: WorkspaceDep, actor: ActorDep, pid: str) -> dict[str, Any]:
    return ow.papers.lint_numbers(pid, actor=actor).as_json()


class CiteCheckRequest(BaseModel):
    recheck_retractions: bool = Field(
        default=True, description="Ask again whether the cited works were retracted (DOIs only)"
    )


@router.post("/workspaces/{ws}/papers/{pid}/cite-check")
async def paper_cite_check(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    pid: str,
    body: Annotated[CiteCheckRequest | None, Body()] = None,
) -> dict[str, Any]:
    req = body or CiteCheckRequest()
    retractions: dict[str, Any] | None = None
    retraction_error: dict[str, Any] | None = None
    if req.recheck_retractions:
        cited = await run_in_threadpool(ow.papers.cited_keys, pid)
        retractions, retraction_error = await recheck_cited(state, ow, cited, actor)

    def run() -> dict[str, Any]:
        report = ow.papers.cite_check(pid, actor=actor)
        paper = ow.papers.get(pid)
        return {**report.as_json(), "bib": f"{paper.dir}/library.bib"}

    out = await run_in_threadpool(run)
    out["retractions"] = retractions
    if retraction_error is not None:
        out["retractions_error"] = retraction_error
    return out


@router.post("/workspaces/{ws}/papers/{pid}/build")
def paper_build(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[BuildRequest | None, Body()] = None
) -> dict[str, Any]:
    """Build synchronously (up to ``timeout_s``); a failing build is a result, not an HTTP error.
    ``format`` is what the PDF looks like, as in ``GET …/papers/{pid}``."""
    req = body or BuildRequest()
    result = ow.papers.build(pid, engine=req.engine, timeout_s=req.timeout_s, actor=actor).as_json()
    return {**result, "format": ow.papers.format_view(pid)}


@router.post("/workspaces/{ws}/papers/{pid}/word")
def paper_export_word(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[WordRequest | None, Body()] = None
) -> dict[str, Any]:
    """Export one way to Word; a gate or pandoc failure is a result, not an HTTP error."""
    req = body or WordRequest()
    return ow.papers.export_word(
        pid, csl=req.csl, reference_doc=req.reference_doc, timeout_s=req.timeout_s, actor=actor
    ).as_json()


@router.get("/workspaces/{ws}/papers/{pid}/word")
def paper_word_report(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    from orange_core.papers.errors import PaperNotFound

    report = ow.papers.word_report(pid)
    if report is None:
        raise PaperNotFound(f"paper {pid} has no Word report", details={"paper": pid, "reason": "no_word"})
    return report


@router.get("/workspaces/{ws}/papers/{pid}/word/file")
def paper_word_file(ow: WorkspaceDep, pid: str) -> Response:
    data = ow.papers.word_bytes(pid)
    name = ow.papers.get(pid).id
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.docx"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/workspaces/{ws}/papers/{pid}/gates")
def paper_gates(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    return items(ow.papers.gates(pid))


@router.post("/workspaces/{ws}/papers/{pid}/mark")
async def mark_paper(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[MarkPaperRequest, Body()]
) -> dict[str, Any]:
    from orange_core.papers.service import outline_question, parse_action
    from orange_core.papers.states import PaperAction, PaperStatus

    action = parse_action(body.action)  # the same spellings PaperService.mark accepts (aliases, spaces)
    if action is PaperAction.MARK_SUBMITTABLE:
        # the gate retractions_unchecked wants a recent check of every cited work: make it now
        cited = await run_in_threadpool(ow.papers.cited_keys, pid)
        await recheck_cited(state, ow, cited, actor)
    if action is PaperAction.CONFIRM_OUTLINE:
        # a waiting writing job must not be resumed when the venue policy forbids writing (refuse
        # before confirming the paper, so the question stays open and the job keeps waiting)
        def _check_waiting() -> None:
            current = ow.papers.get(pid)
            if (
                current.status in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING)
                and outline_question(ow.questions, current.id) is not None
            ):
                ow.papers.check_writing_policy(current.id)

        await run_in_threadpool(_check_waiting)
    paper = await run_in_threadpool(
        lambda: ow.papers.mark(pid, body.action, reason=body.reason, expected_revision=body.revision, actor=actor)
    )
    if action is PaperAction.CONFIRM_OUTLINE:
        # a writing job waiting for this confirmation continues now
        await _answer_outline(state, ow, paper.id, 0, "", actor)
    return await run_in_threadpool(ow.papers.detail, paper.id)


def _inline_pdf(data: bytes, name: str) -> Response:
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{name}.pdf"',
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": "frame-ancestors 'self'",
            "Cache-Control": "no-store",
        },
    )


@router.get("/workspaces/{ws}/papers/{pid}/pdf")
def paper_pdf(
    ow: WorkspaceDep,
    pid: str,
    inline: Annotated[bool, Query(description="Serve for the browser's own PDF viewer (same-origin iframe)")] = False,
) -> Response:
    """The PDF of the last successful build: the very bytes whose SHA-256 was checked (a file response
    would open the file again, after a build may have replaced it).

    ``inline=true`` serves the same bytes for the web's preview: ``Content-Disposition: inline``,
    ``X-Frame-Options: SAMEORIGIN`` and ``Content-Security-Policy: frame-ancestors 'self'`` (the
    middleware only adds headers that are not present, so these win over its ``DENY``). This is safe:
    the bytes are Orange's own build of the sanitized sources, served as ``application/pdf`` with
    ``nosniff`` — no HTML is served, and the document can only be framed by the same origin. There is
    deliberately no ``sandbox`` directive and no ``default-src`` / ``object-src`` on this response:
    Chrome refuses to render a PDF in a sandboxed document or under ``object-src 'none'``. The app's
    HTML CSP is unchanged (its ``frame-src`` falls back to ``default-src 'self'``, so a same-origin
    frame is already allowed; ``object-src 'none'`` does not apply to iframes). Other query parameters
    (the web's cache-busting ``v``) are ignored. Without ``inline`` the response is a download as before."""
    data = ow.papers.pdf_bytes(pid)
    name = ow.papers.get(pid).id
    if inline:
        return _inline_pdf(data, name)
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'},
    )


@router.get("/workspaces/{ws}/papers/{pid}/build/log")
def paper_build_log(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    """The TeX log of the last build (its end; ``log: null`` when TeX did not run)."""
    return ow.papers.build_log(pid)


@router.get("/workspaces/{ws}/papers/{pid}/sections")
def paper_sections(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    return items(ow.papers.sections(pid))


@router.get("/workspaces/{ws}/papers/{pid}/sections/{name}")
def paper_section_source(ow: WorkspaceDep, pid: str, name: str) -> dict[str, Any]:
    """The LaTeX source of one section, read-only (the files are edited in the paper folder)."""
    return ow.papers.section_source(pid, name)


@router.get("/workspaces/{ws}/papers/{pid}/ai-use")
def paper_ai_use(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    """The AI-use ledger and the statement the next build typesets (read-only)."""
    return ow.papers.ai_use_view(pid)


# ============================================================================================
# the writing job: start, outline, proposed references
# ============================================================================================


class WriteRequest(BaseModel):
    sections: list[Annotated[str, Field(min_length=1, max_length=40)]] | None = Field(
        default=None, max_length=60, description="Sections to (re)write; default every section"
    )
    engine: Literal["auto", "texlive", "docker", "tectonic"] = "auto"
    timeout_s: int = Field(default=DEFAULT_TIMEOUT_S, ge=10, le=MAX_TIMEOUT_S)
    budget: float | None = Field(default=None, ge=0, description="Job budget (display currency)")
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", a panel role (judge, review_panel) -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )


class OutlineRequest(BaseModel):
    action: Literal["confirm", "revise"]
    note: str = Field(
        default="",
        max_length=4_000,
        description=(
            "What to change. With confirm, a note that is not a plain confirmation word makes the answer "
            "a change request: the outline is not confirmed, the writing job revises it"
        ),
    )


class OutlineSaveRequest(BaseModel):
    markdown: str = Field(max_length=200_000, description="The new text of outline.md")
    sha256: str = Field(min_length=64, max_length=64, description="SHA-256 of the text the edit was based on")


class AcceptRequest(BaseModel):
    candidate: int = Field(default=1, ge=1, le=10, description="1-based candidate of the proposal")


@router.post("/workspaces/{ws}/papers/{pid}/write", status_code=202)
async def start_writing(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[WriteRequest | None, Body()] = None
) -> dict[str, Any]:
    """Start the writing job of the paper (see the module docstring)."""
    from orange_server.jobs.runner import start_job
    from orange_server.routes.jobs import job_json

    req = body or WriteRequest()
    paper = await run_in_threadpool(ow.papers.get, pid)
    params: dict[str, Any] = {"paper_id": paper.id, "engine": req.engine, "timeout_s": req.timeout_s}
    if req.sections:
        params["sections"] = list(dict.fromkeys(req.sections))
    if req.budget is not None:
        params["budget"] = req.budget
    if req.models:
        params["models"] = req.models
    job = await start_job(state, ow, "write", params, actor=actor)
    return job_json(job)


class ReviewRequest(BaseModel):
    panel: bool | None = Field(
        default=None, description="Review with the panel and area chair (default paper.toml [review] panel)"
    )
    rounds: int | None = Field(default=None, ge=1, le=10, description="Review rounds (default paper.toml)")
    revise: bool = Field(default=True, description="Revise the sections between the rounds")
    engine: Literal["auto", "texlive", "docker", "tectonic"] = "auto"
    timeout_s: int = Field(default=DEFAULT_TIMEOUT_S, ge=10, le=MAX_TIMEOUT_S)
    budget: float | None = Field(default=None, ge=0, description="Job budget (display currency)")
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", a panel role (judge, review_panel) -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )


class AcceptReviewRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=2_000, description="Why the remaining blockers are accepted")
    items: list[Annotated[str, Field(min_length=1, max_length=12)]] | None = Field(
        default=None, max_length=100, description="Blocker ids (default: every open blocker)"
    )


class ExternalReviewRequest(BaseModel):
    path: LocalPath | None = Field(
        default=None, description="Absolute path of the manuscript PDF on this machine (or an upload)"
    )
    name: str | None = Field(default=None, max_length=255, description="File name (with content_base64)")
    content_base64: str | None = Field(
        default=None,
        max_length=MAX_PDF_BASE64_CHARS,
        description="The manuscript PDF uploaded from the browser (≤ 10 MiB)",
    )
    out: LocalPath | None = Field(default=None, description="Absolute results folder (new or empty)")
    confirm_remote: bool = Field(
        default=False, description="Use remote reviewer models for this run (the user confirmed the warning)"
    )


class CiteSupportRequest(BaseModel):
    budget: float | None = Field(default=None, ge=0, description="Job budget (display currency)")
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", a panel role (judge, review_panel) -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )
    refresh: bool = Field(
        default=False,
        description="Ignore cached verdicts of earlier runs and re-check every checkable pair",
    )


def _cite_support_context(state: Any, ow: Any) -> tuple[Any, bool]:
    """The prompt registry matching what a ``cite_support`` job runs with (a fresh one only when
    services cannot be built), and whether its knowledge base can search by vector (assumed when
    unknown, so that the estimate never names too few calls)."""
    from orange_core.papers.cite_support import can_search_by_vector

    try:
        from orange_server.jobs.runtime_select import job_services

        services = job_services(state, ow)
    except Exception:
        services = None
    registry = getattr(services, "prompts", None)
    if registry is None:
        from orange_core.prompts import PromptRegistry

        registry = PromptRegistry.for_workspace(ow.workspace.paths.prompts_dir)
    return registry, services is None or can_search_by_vector(getattr(services, "kb", None))


@router.get("/workspaces/{ws}/papers/{pid}/cite-support")
def get_cite_support(
    state: StateDep,
    ow: WorkspaceDep,
    pid: str,
    refresh: bool = Query(default=False, description="Estimate as if ignoring cached verdicts of earlier runs"),
) -> dict[str, Any]:
    """Current citation-support report, Markdown, fresh item ids and call estimate (read-only)."""
    from orange_core.papers.cite_support import (
        PROMPT_ID,
        fresh_items,
        plan_support,
        read_report,
        read_report_markdown,
    )
    from orange_core.papers.errors import PaperSourceUnreadable

    paper = ow.papers.get(pid)
    report = read_report(ow.papers, paper)
    markdown = read_report_markdown(ow.papers, paper) if report is not None else None
    prompts, vector_search = _cite_support_context(state, ow)
    prompt_ref = prompts.get(PROMPT_ID).ref
    try:
        plan = plan_support(ow.papers, paper.id, prompt_ref, refresh=refresh, vector_search=vector_search)
        fresh: list[str] | None = (
            [item.id for item in fresh_items(ow.papers, paper.id, prompt_ref)] if report is not None else []
        )
        estimate: dict[str, Any] | None = plan.estimate
        source_error: dict[str, Any] | None = None
    except PaperSourceUnreadable as exc:
        fresh = None
        estimate = None
        source_error = {"code": exc.code, "message": exc.message, "details": exc.details}
    out: dict[str, Any] = {
        "report": report.model_dump(mode="json") if report is not None else None,
        "markdown": markdown,
        "fresh": fresh,
        "estimate": estimate,
    }
    if source_error is not None:
        out["source_error"] = source_error
    return out


@router.post("/workspaces/{ws}/papers/{pid}/cite-support", status_code=202)
async def start_cite_support(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    pid: str,
    body: Annotated[CiteSupportRequest | None, Body()] = None,
) -> dict[str, Any]:
    """Start the citation-support check job of the paper (see the module docstring)."""
    from orange_server.jobs.runner import start_job
    from orange_server.routes.jobs import job_json

    req = body or CiteSupportRequest()
    paper = await run_in_threadpool(ow.papers.get, pid)
    params: dict[str, Any] = {"paper_id": paper.id, "refresh": req.refresh}
    if req.budget is not None:
        params["budget"] = req.budget
    if req.models:
        params["models"] = req.models
    job = await start_job(state, ow, "cite_support", params, actor=actor)
    return job_json(job)


@router.post("/workspaces/{ws}/papers/{pid}/review", status_code=202)
async def start_review(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[ReviewRequest | None, Body()] = None
) -> dict[str, Any]:
    """Start the review job of the paper (see the module docstring). With the review panel (``panel``, or
    paper.toml ``[review] panel``), an incomplete configuration is refused (422) before a job exists."""
    from orange_server.jobs.runner import start_job
    from orange_server.routes.jobs import job_json

    req = body or ReviewRequest()
    paper = await run_in_threadpool(ow.papers.get, pid)
    params: dict[str, Any] = {"paper_id": paper.id, "revise": req.revise, "engine": req.engine, "timeout_s": req.timeout_s}
    if req.rounds is not None:
        params["rounds"] = req.rounds
    if req.budget is not None:
        params["budget"] = req.budget
    if req.models:
        params["models"] = req.models
    if req.panel is not None:
        params["panel"] = req.panel
    job = await start_job(state, ow, "review", params, actor=actor)
    return job_json(job)


@router.get("/workspaces/{ws}/papers/{pid}/reviews")
def list_reviews(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    paper = ow.papers.get(pid)
    return {
        **items(ow.papers.review_rounds(paper.id)),
        "last_review": paper.last_review,
        "review_waived": paper.review_waived,
    }


#: A review round number in a path: 1–6 ASCII digits.
_ROUND_RE = re.compile(r"[0-9]{1,6}")


@router.get("/workspaces/{ws}/papers/{pid}/reviews/{round_no}")
def get_review(ow: WorkspaceDep, pid: str, round_no: str) -> dict[str, Any]:
    from orange_core.papers.errors import ReviewNotFound

    if round_no == "latest":
        return ow.papers.review_round(pid)
    # ASCII digits only: str.isdigit() also accepts "²" (int() then fails: a 500) and "١" (read as 1)
    if not _ROUND_RE.fullmatch(round_no):
        raise ReviewNotFound(f"no review round {round_no[:20]!r}", details={"round": round_no[:20]})
    return ow.papers.review_round(pid, int(round_no))


@router.post("/workspaces/{ws}/papers/{pid}/review/accept")
def accept_review(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[AcceptReviewRequest, Body()]
) -> dict[str, Any]:
    paper = ow.papers.accept_review(pid, reason=body.reason, items=body.items, actor=actor)
    return {**ow.papers.detail(paper.id), "gates": ow.papers.gates(paper.id)}


def _external_out(body: ExternalReviewRequest) -> Any:
    """The results folder, refused when not absolute (before the manuscript is read or written)."""
    from pathlib import Path

    from orange_core.papers.errors import PackDestinationInvalid

    out = Path(body.out).expanduser() if body.out else None
    if out is not None and not out.is_absolute():
        raise PackDestinationInvalid("give an absolute folder", details={"reason": "not_absolute"})
    return out


def _sanitize_upload_name(name: str) -> str:
    """Base name only, control and path characters removed, NFC, ≤ 200 characters, forced ``.pdf``."""
    import re
    import unicodedata

    base = unicodedata.normalize("NFC", name.replace("\\", "/").rsplit("/", 1)[-1])
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    if base.lower().endswith(".pdf"):
        base = base[:-4].strip()
    return (base[:196].strip() or "manuscript") + ".pdf"


def _write_upload(home: Any, name: str, data: bytes) -> Any:
    """Write the uploaded manuscript to a private temporary folder outside every workspace:
    ``<home>/reviews/external/.incoming/<random>/`` (folders ``0700``, file ``0600``, created with
    ``O_CREAT | O_EXCL | O_NOFOLLOW``). The folder chain is checked for links before anything is
    created and each missing level is made ``0700``; stale copies older than six hours (a crashed
    review) are removed first, never following links. Returns ``(folder, pdf path)``; the caller
    deletes the folder in a ``finally`` (also on refusal, failure or client disconnect)."""
    import logging
    import os
    import secrets
    import shutil
    import time
    from pathlib import Path

    from orange_core.papers import files as paper_files
    from orange_core.papers.review_external import EXTERNAL_DIR

    log = logging.getLogger(__name__)
    home_path = Path(home)
    base = home_path / EXTERNAL_DIR / ".incoming"
    # refuse any link on the way before creating anything (check_folder accepts missing folders)
    paper_files.check_folder(home_path, base)
    for level in (home_path / "reviews", home_path / EXTERNAL_DIR, base):
        try:
            level.mkdir(mode=0o700)
        except FileExistsError:
            pass
    paper_files.check_folder(home_path, base)
    os.chmod(home_path / EXTERNAL_DIR, 0o700)
    os.chmod(base, 0o700)
    # stale copies (a crashed review must not keep someone else's manuscript): remove entries older
    # than six hours; a younger entry may belong to a review still running
    cutoff = time.time() - 6 * 3600
    try:
        entries = list(base.iterdir())
    except OSError:
        entries = []
    for entry in entries:
        try:
            if entry.lstat().st_mtime >= cutoff:
                continue
            if entry.is_symlink() or not entry.is_dir():
                os.unlink(entry)
            else:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError as exc:
            log.debug("could not remove stale upload %s: %s", entry, exc)
    folder = base / secrets.token_hex(16)
    folder.mkdir(mode=0o700)
    os.chmod(folder, 0o700)
    pdf = folder / _sanitize_upload_name(name)
    fd = os.open(pdf, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder, pdf


@router.get("/workspaces/{ws}/papers:review-external")
async def external_review_plan(state: StateDep, ow: WorkspaceDep) -> dict[str, Any]:
    """Preflight of an external review (no manuscript involved): the reviewer models with where they
    run, whether a remote primary needs the user's confirmation, the publishers' warning and the
    default results folder (see the module docstring)."""
    from pathlib import Path

    from orange_core.i18n import t
    from orange_core.papers.review_external import EXTERNAL_DIR, external_review_models

    from orange_server.jobs.runtime_select import job_services

    services = await run_in_threadpool(job_services, state, ow)
    models = await run_in_threadpool(external_review_models, services)
    remote = [m for m in models if m["locality"] == "remote"]
    folder = Path(state.settings.home) / EXTERNAL_DIR
    try:  # show the user's home as ~
        shown = Path("~") / folder.relative_to(Path.home())
    except ValueError:
        shown = folder
    return {
        "models": models,
        "needs_confirmation": any(m["primary"] for m in remote),
        "remote_fallbacks": any(not m["primary"] for m in remote),
        "warning": t("papers.review.external.warning", services.agent_language),
        "default_dir": f"{shown}/",
    }


@router.post("/workspaces/{ws}/papers:review-external")
async def review_external_manuscript(
    state: StateDep, ow: WorkspaceDep, body: Annotated[ExternalReviewRequest, Body()]
) -> dict[str, Any]:
    """Review someone else's manuscript on this machine (see the module docstring). The manuscript is
    a path on this machine or an upload (``name`` + ``content_base64``, exactly one of the two). An
    upload is validated and decoded, the reviewer models are checked (a remote primary without
    confirmation is refused before anything is written), then the bytes go to a private temporary
    folder outside every workspace and are deleted after the review — also on failure."""
    import shutil
    from pathlib import Path

    from orange_core.explore.references import MAX_UPLOAD_PDF_BYTES
    from orange_core.papers.errors import PdfUnreadable
    from orange_core.papers.review_external import (
        check_external_models,
        external_review_models,
        review_external,
    )

    from orange_server.jobs.runtime_select import job_services

    if (body.path is None) == (body.content_base64 is None):
        raise PdfUnreadable("send one of path or content_base64 (with name)", details={"reason": "source"})
    upload: tuple[str, bytes] | None = None
    if body.content_base64 is not None:
        name = body.name or "manuscript.pdf"
        data = decode_base64(body.content_base64, PdfUnreadable, name)
        if not data:
            raise PdfUnreadable(f"{name}: the file is empty", details={"reason": "empty", "name": name})
        if len(data) > MAX_UPLOAD_PDF_BYTES:
            raise PdfUnreadable(
                f"{name} is larger than {MAX_UPLOAD_PDF_BYTES} bytes",
                details={"reason": "upload_too_large", "name": name, "max": MAX_UPLOAD_PDF_BYTES},
            )
        if not data.startswith(b"%PDF-"):
            raise PdfUnreadable(f"{name}: not a PDF", details={"reason": "not_pdf", "name": name})
        upload = (name, data)

    services = await run_in_threadpool(job_services, state, ow)
    home = Path(state.settings.home)
    if upload is not None:
        # the models are checked before the manuscript touches the disk
        models = await run_in_threadpool(external_review_models, services)
        check_external_models(models, body.confirm_remote, services.agent_language)
        out = _external_out(body)
        folder, pdf = await run_in_threadpool(_write_upload, home, upload[0], upload[1])
        try:
            return await review_external(
                services, pdf, home=home, out=out, confirm_remote=body.confirm_remote
            )
        finally:
            await run_in_threadpool(shutil.rmtree, folder, ignore_errors=True)

    def path_source() -> Path:
        pdf = Path(body.path).expanduser()
        if not pdf.is_absolute():
            raise PdfUnreadable("give the absolute path of the PDF", details={"reason": "not_absolute"})
        return pdf

    pdf = await run_in_threadpool(path_source)
    out = _external_out(body)
    return await review_external(services, pdf, home=home, out=out, confirm_remote=body.confirm_remote)


@router.get("/workspaces/{ws}/papers/{pid}/outline")
def get_outline(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    return ow.papers.outline_view(pid)


async def _answer_outline(state: Any, ow: Any, pid: str, option: int, note: str, actor: Any) -> Any:
    """Answer the open outline question of ``pid`` (``None`` when there is none), apply a
    confirmation, then deliver the answer to the waiting writing job (which applies it again,
    idempotently). Whether the answer confirms is decided as for an inbox answer
    (``outline_answer_action``): the confirm option with a change note is a change request. A
    confirmation of an outline that cannot be confirmed (empty, the scaffold, a link) is refused
    before the answer is stored (``check_outline_answer``): the question stays open."""
    from orange_core.papers.errors import PaperFileLink
    from orange_core.papers.service import outline_question
    from orange_core.papers.states import InvalidPaperTransition
    from orange_core.papers.writing import check_outline_answer, outline_answer_action
    from orange_core.questions.service import compose_option_answer

    question = await run_in_threadpool(outline_question, ow.questions, pid)
    if question is None:
        return None
    text = compose_option_answer(question.options[option], note) if note else question.options[option]
    answered = await run_in_threadpool(
        lambda: ow.questions.answer(
            question.id,
            text,
            option_index=option,
            actor=actor,
            check=lambda q, a, i: check_outline_answer(ow.papers, q, a, i),
        )
    )
    action, _ = outline_answer_action(answered.answer, answered.option_index)
    if action == "confirm":
        try:
            await run_in_threadpool(lambda: ow.papers.confirm_outline_answer(pid, actor=actor))
        except (InvalidPaperTransition, PaperFileLink) as exc:
            # outline.md changed between the check and the confirmation: the answer is stored, and the
            # waiting job reads it as a change request (no_outline) or stops at the link
            log.warning("the outline of %s could not be confirmed after the answer: %s", pid, exc.code)
    try:
        result = state.on_answer(ow.id, answered)
        if inspect.isawaitable(result):
            await result
    except Exception:
        log.exception("delivering the outline answer %s to the writing job failed", answered.id)
    return answered


@router.post("/workspaces/{ws}/papers/{pid}/outline")
async def outline_action(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[OutlineRequest, Body()]
) -> dict[str, Any]:
    """Confirm the outline or ask for changes (see the module docstring)."""
    from orange_core.papers.errors import OutlineNotPending
    from orange_core.papers.writing import outline_answer_action

    paper = await run_in_threadpool(ow.papers.get, pid)
    option = 0 if body.action == "confirm" else 1
    note = body.note.strip()
    answered = await _answer_outline(state, ow, paper.id, option, note, actor)
    # a confirmation with a change note asks for changes: with no job to revise it, refused like revise
    confirm = option == 0 and (not note or outline_answer_action(note, None)[0] == "confirm")
    if answered is not None:
        pass
    elif confirm and paper.status in ("draft", "outline_pending"):
        await run_in_threadpool(lambda: ow.papers.mark(paper.id, "confirm_outline", actor=actor))
    else:
        raise OutlineNotPending(
            "no outline waits for confirmation (start a writing job to revise it)",
            details={"paper": paper.id, "status": paper.status},
        )
    view = await run_in_threadpool(ow.papers.outline_view, paper.id)
    view["answered_question"] = answered.id if answered is not None else None
    return view


@router.put("/workspaces/{ws}/papers/{pid}/outline")
def save_outline(ow: WorkspaceDep, pid: str, body: Annotated[OutlineSaveRequest, Body()]) -> dict[str, Any]:
    """The user's edit of outline.md before confirming it (see the module docstring)."""
    return ow.papers.save_outline(pid, body.markdown, expected_sha256=body.sha256)


@router.get("/workspaces/{ws}/papers/{pid}/references")
def list_proposed_references(
    ow: WorkspaceDep, pid: str, all: Annotated[bool, Query(description="Include accepted / dismissed")] = False
) -> dict[str, Any]:
    return items(ow.papers.reference_proposals(pid, include_closed=all))


@router.post("/workspaces/{ws}/papers/{pid}/references/{rid}/accept")
def accept_reference(
    ow: WorkspaceDep, actor: ActorDep, pid: str, rid: str, body: Annotated[AcceptRequest | None, Body()] = None
) -> dict[str, Any]:
    return ow.papers.accept_reference(pid, rid, candidate=(body or AcceptRequest()).candidate, actor=actor)


@router.post("/workspaces/{ws}/papers/{pid}/references/{rid}/dismiss")
def dismiss_reference(ow: WorkspaceDep, actor: ActorDep, pid: str, rid: str) -> dict[str, Any]:
    return ow.papers.dismiss_reference(pid, rid, actor=actor)
