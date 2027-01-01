"""``GET /doctor`` — health checks (plan §5.19 ``orange doctor``).

Each check is ``{id, status: ok|warn|error|info, message, message_key, args, code, details}``:

* ``id`` — stable check id (label key ``server.doctor.<id>``; the CLI uses ``cli.doctor.check.<id>``);
* ``message`` — localized for ``?locale=`` (default: the app's ``ui_locale``);
* ``message_key`` / ``args`` — every message is a catalog message: ``message_key`` rendered with
  ``args`` (the scalar details) gives ``message`` in any locale, ``ok`` checks included;
* ``code`` — set on every check that is not ``ok``: the message key is ``errors.<code>`` and every
  placeholder of that message is a scalar in ``details``, so a client can localize it itself;
* ``details`` — machine-readable facts (lists included).

Machine checks: secret store (keyring), web assets, telemetry switches, the LLM request cache (only
listed, as a warning, when ``ORANGE_LLM_CACHE`` turned it on), knowledge index of the user /
built-in layers, orphaned jobs (every job waiting for a resume / cancel decision: the undecided
entries of the home-level registry ``~/.orange/jobs_orphaned.json`` - workspace unreachable - plus
the ``orphaned`` jobs of the open workspaces; ``details.orphans`` lists them, ``details.ids`` names
them in the message), the TeX engine a paper build would use (``tex``: a warning when none can build; ``tex_biber``,
``tex_tectonic``), informational MATLAB detection, optional components (installed ones;
a warning for a failed or outdated installation), overridden builtin skills (``skill_overrides``:
a warning when a copied builtin changed or was removed in this Orange version). Workspace checks run for
``?workspace=<id>`` or for every workspace the server has open: schema version, state mirror vs.
event log, project knowledge index, overridden builtin skills (project layer), orphaned jobs (of that
workspace), storage location.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from orange_core import __version__ as core_version
from orange_core.components import LOCAL_PROVIDER_ID
from orange_core.config import SUPPORTED_SCHEMA_VERSION
from orange_core.events.envelope import ENVELOPE_VERSION
from orange_core.i18n import t
from orange_core.kb import KbLayer, KnowledgeBase
from orange_core.paths import home_paths
from orange_core.secrets import UnavailableBackend

from orange_server import API_VERSION, __version__
from orange_server.routes import StateDep
from orange_server.routes.components import component_manager
from orange_server.settings import PRIVACY_ENV_DEFAULTS
from orange_server.state import AppState
from orange_server.webui import build_outdated
from orange_server.workspaces import OpenWorkspace, optional_import

router = APIRouter(tags=["doctor"])
log = logging.getLogger(__name__)

#: Seconds the TeX engine report is reused (its probes start TeX, biber and Docker).
TEX_REPORT_TTL_S = 60.0
_tex_report_cache: tuple[float, dict[str, Any]] | None = None
MATLAB_TOOLS = ("matlab",)
_ORPHANS_MODULE = "orange_server.jobs.orphans"

Status = Literal["ok", "warn", "error", "info"]


def _scalars(details: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in details.items() if isinstance(v, str | int | float) and not isinstance(v, bool)}


def _check(
    check_id: str,
    status: Status,
    locale: str,
    *,
    code: str | None = None,
    key: str | None = None,
    **details: Any,
) -> dict[str, Any]:
    """One check; the message is ``errors.<code>`` (not-ok checks) or ``server.doctor.msg.<key>``."""
    message_key = f"errors.{code}" if code is not None else f"server.doctor.msg.{key or check_id}"
    args = _scalars(details)
    return {
        "id": check_id,
        "status": status,
        "message": t(message_key, locale, **args),
        "message_key": message_key,
        "args": args,
        "code": code,
        "details": details,
    }


def _error_name(exc: BaseException) -> str:
    return type(exc).__name__


# --- machine ----------------------------------------------------------------------------------
def _keyring_check(state: AppState, locale: str) -> dict[str, Any]:
    try:
        backend = state.secrets.backend
    except Exception as exc:
        return _check("keyring", "error", locale, code="doctor.keyring_error", error=_error_name(exc))
    name = str(getattr(backend, "name", type(backend).__name__))
    if isinstance(backend, UnavailableBackend):
        return _check("keyring", "warn", locale, code="doctor.keyring_unavailable", backend=name)
    return _check("keyring", "ok", locale, key="keyring_ok", backend=name)


def _index_check(kb: KnowledgeBase, layers: list[KbLayer], locale: str, **base: Any) -> dict[str, Any]:
    """Knowledge-index health of ``layers``: ``warn`` when one needs a rebuild."""
    try:
        statuses = [kb.retriever(layer).status() for layer in layers]
    except Exception as exc:
        log.warning("knowledge index status failed", exc_info=True)
        return _check("index", "warn", locale, code="doctor.index_unreadable", error=_error_name(exc), **base)
    stale = [s for s in statuses if s.needs_rebuild]
    info = [
        {
            "layer": s.layer.value,
            "exists": s.exists,
            "docs": s.docs,
            "chunks": s.chunks,
            "needs_rebuild": s.needs_rebuild,
            "reasons": list(s.reasons),
        }
        for s in statuses
    ]
    if stale:
        names = ", ".join(s.layer.value for s in stale)
        return _check(
            "index",
            "warn",
            locale,
            code="doctor.index_rebuild",
            layers=names,
            count=len(stale),
            indexes=info,
            **base,
        )
    return _check("index", "ok", locale, key="index_ok", indexes=info, **base)


def _home_kb(state: AppState) -> KnowledgeBase:
    """The user + built-in layers with the app-level embedder (their index folder depends on it)."""
    try:
        from orange_server.knowledge import home_knowledge_base

        return home_knowledge_base(state)
    except Exception:
        log.warning("knowledge base wiring failed; checking the keyword-only index", exc_info=True)
        return KnowledgeBase(None)


def _workspace_kb(ow: OpenWorkspace) -> KnowledgeBase:
    """The workspace's knowledge base as the agents use it (its embedder decides what is stale)."""
    try:
        return ow.kb.current()
    except Exception:
        log.warning("knowledge base wiring failed; checking without an embedder", exc_info=True)
        return KnowledgeBase(ow.workspace)


def _pending_orphans(state: AppState) -> list[dict[str, Any]] | None:
    """Undecided entries of the home-level orphan registry, or ``None`` without server-jobs."""
    registry_cls = optional_import(_ORPHANS_MODULE, "OrphanRegistry")
    if registry_cls is None:
        return None
    entries = registry_cls(state.settings.home).list()
    return [
        {
            "workspace_id": e.workspace_id,
            "job_id": e.job_id,
            "workspace_path": e.workspace_path,
            "kind": e.kind,
            "since": e.since,
            "source": "registry",
        }
        for e in entries
        if e.decision is None
    ]


def _orphaned_in(ow: OpenWorkspace) -> list[dict[str, Any]]:
    """The ``orphaned`` jobs of an open workspace (``[]`` without job tracking)."""
    jobs = ow.jobs
    if jobs is None:
        return []
    out = []
    for job in jobs.list(state="orphaned"):
        kind = getattr(job, "kind", None)
        since = getattr(job, "updated_at", None)
        out.append(
            {
                "workspace_id": ow.id,
                "job_id": job.id,
                "workspace_path": str(ow.root),
                "kind": str(getattr(kind, "value", kind) or ""),
                "since": since.isoformat() if since is not None else None,
                "source": "workspace",
            }
        )
    return out


def all_orphans(state: AppState, registry: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Every job waiting for a resume / cancel decision: undecided registry entries plus the
    ``orphaned`` jobs of the open workspaces (each job once; the registry entry wins)."""
    rows = list(registry or [])
    seen = {(o["workspace_id"], o["job_id"]) for o in rows}
    for ow in state.workspaces.opened():
        try:
            listed = _orphaned_in(ow)
        except Exception:
            log.warning("the jobs of %s cannot be listed", ow.id, exc_info=True)
            continue
        for row in listed:
            if (row["workspace_id"], row["job_id"]) not in seen:
                seen.add((row["workspace_id"], row["job_id"]))
                rows.append(row)
    return rows


def _orphan_ids(rows: list[dict[str, Any]]) -> str:
    """``J0003 (folder), J0007 (folder)`` for the message of the home-level check."""
    names = []
    for row in rows:
        folder = os.path.basename(str(row.get("workspace_path") or "").rstrip("/\\")) or row["workspace_id"]
        names.append(f"{row['job_id']} ({folder})")
    return ", ".join(names)


def _venue_profiles_check(locale: str) -> dict[str, Any]:
    """Built-in venue profiles match ``content/kb-venues/SHA256SUMS.json`` (plan §5.8) and the user's
    own profiles in ``~/.orange/venues/`` are readable. The number of profiles with expired data
    (§5.21, "data may be outdated") is reported as ``stale`` / ``stale_profiles``; it never changes
    the status (stale data is a hint, the profiles still work)."""
    from orange_core.clock import utcnow
    from orange_core.errors import OrangeError
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.schema import expired_fields

    registry = VenueRegistry()
    try:
        entries = registry.entries()
    except (OrangeError, OSError) as exc:
        return _check(
            "venue_profiles", "error", locale, code="doctor.venue_profiles_broken", error=_error_name(exc)
        )
    now = utcnow()
    stale = {e.profile.id: fields for e in entries if (fields := expired_fields(e.profile, now))}
    extra: dict[str, Any] = {"stale": len(stale), "stale_profiles": stale}
    report = registry.integrity
    if report is not None and not report.manifest:
        return _check("venue_profiles", "warn", locale, code="doctor.venue_profiles_unverified", **extra)
    if report is not None and not report.ok:
        bad = [*report.modified, *report.unlisted, *report.missing]
        return _check(
            "venue_profiles",
            "error",
            locale,
            code="doctor.venue_profiles_modified",
            count=len(bad),
            files=", ".join(bad[:5]) + (" …" if len(bad) > 5 else ""),
            paths=bad,
            **extra,
        )
    if registry.problems:
        from orange_core.venues.reader import field_error_text

        lines = [
            f"{b.path}: "
            + "; ".join(f"{e.field or '-'}: {field_error_text(e, locale)}" for e in b.errors)
            for b in registry.broken
        ] or list(registry.problems)
        return _check(
            "venue_profiles",
            "warn",
            locale,
            code="doctor.venue_profiles_invalid",
            count=len(registry.problems),
            files="; ".join(lines[:3]) + (" …" if len(lines) > 3 else ""),
            problems=list(registry.problems),
            **extra,
        )
    key = "venue_profiles_ok_stale" if stale else "venue_profiles_ok"
    return _check("venue_profiles", "ok", locale, key=key, count=len(entries), **extra)


def machine_checks(
    state: AppState, locale: str = "en", *, orphans: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    out = [
        _check(
            "server",
            "info",
            locale,
            code="doctor.server",
            version=__version__,
            core_version=core_version,
            api_version=API_VERSION,
            runtime_mode=state.settings.runtime_mode,
            jobs_enabled=state.jobs_enabled,
            dbos_enabled=state.settings.dbos_enabled,
            started_at=state.started_at.isoformat(),
            open_workspaces=len(state.workspaces.opened()),
        ),
        _keyring_check(state, locale),
    ]
    web_root = state.settings.effective_web_root
    if (web_root / "index.html").is_file() and build_outdated(web_root):
        out.append(_check("web_assets", "warn", locale, code="doctor.web_assets_outdated", path=str(web_root)))
    elif (web_root / "index.html").is_file():
        out.append(_check("web_assets", "ok", locale, key="web_assets_ok", path=str(web_root)))
    else:
        out.append(_check("web_assets", "warn", locale, code="doctor.web_assets_missing", path=str(web_root)))
    off = {k: os.environ.get(k) for k in PRIVACY_ENV_DEFAULTS}
    changed = sorted(k for k, v in off.items() if v != PRIVACY_ENV_DEFAULTS[k])
    if changed:
        out.append(
            _check(
                "telemetry",
                "warn",
                locale,
                code="doctor.telemetry_changed",
                names=", ".join(changed),
                variables=changed,
            )
        )
    else:
        out.append(_check("telemetry", "ok", locale, key="telemetry_ok"))
    cache_mode = getattr(state.settings, "llm_cache", "off")
    if cache_mode != "off":
        cache_dir = getattr(state.settings, "llm_cache_dir", None)
        out.append(
            _check(
                "llm_cache",
                "warn",
                locale,
                code="doctor.llm_cache_on",
                mode=cache_mode,
                path=str(cache_dir) if cache_dir else "<workspace>/.orange-cache/llm",
            )
        )
    out.append(_index_check(_home_kb(state), [KbLayer.USER, KbLayer.BUILTIN], locale, scope="home"))
    out.append(_venue_profiles_check(locale))
    if orphans is not None:
        waiting = all_orphans(state, orphans)
        if waiting:
            out.append(
                _check(
                    "orphaned_jobs",
                    "warn",
                    locale,
                    code="doctor.orphans_waiting",
                    count=len(waiting),
                    ids=_orphan_ids(waiting),
                    scope="home",
                    orphans=waiting,
                )
            )
        else:
            out.append(_check("orphaned_jobs", "ok", locale, key="orphans_none", scope="home"))
    out.extend(tex_checks(locale))
    out.extend(pandoc_checks(locale))
    matlab = {tool: shutil.which(tool) for tool in MATLAB_TOOLS}
    found_matlab = {k: v for k, v in matlab.items() if v}
    if found_matlab:
        out.append(_check("matlab", "info", locale, code="doctor.matlab_found", tools=found_matlab))
    else:
        out.append(_check("matlab", "info", locale, code="doctor.matlab_missing", tools={}))
    out.append(_components_check(state, locale))
    reserved = _reserved_provider_check(state, locale)
    if reserved is not None:
        out.append(reserved)
    out.append(_skill_overrides_check(None, locale))
    out.extend(_own_prompts_check(home_paths(create=False).prompts, locale))
    return out


def tex_report() -> dict[str, Any]:
    """:func:`orange_core.papers.engine.engine_report`, reused for :data:`TEX_REPORT_TTL_S` seconds."""
    global _tex_report_cache
    from orange_core.papers.engine import engine_report

    now = time.monotonic()
    if _tex_report_cache is not None and now - _tex_report_cache[0] < TEX_REPORT_TTL_S:
        return _tex_report_cache[1]
    report = engine_report()
    _tex_report_cache = (now, report)
    return report


def tex_checks(locale: str, report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The TeX engine a paper build would use (plan D10: TeX Live, then the TeX Live Docker image, then
    Tectonic), found as a build finds it (``PATH`` plus the usual TeX Live folders). ``tex`` is ``info``
    when TeX Live or the Docker image can build, ``warn`` with a hint when nothing can; ``tex_biber``
    (biber installed but not running) and ``tex_tectonic`` (Tectonic found: its builds are refused) are
    added when they apply. ``details.engines`` / ``details.auto`` hold the whole report."""
    report = report if report is not None else tex_report()
    engines = {str(e.get("kind")): e for e in report.get("engines") or [] if isinstance(e, dict)}
    texlive = engines.get("texlive") or {}
    docker = engines.get("docker") or {}
    tectonic = engines.get("tectonic") or {}
    auto = report.get("auto") or {}
    usable = list(report.get("usable") or [])
    facts = {"engines": report.get("engines") or [], "auto": auto, "usable": usable}
    programs = ", ".join(usable) or "-"
    out: list[dict[str, Any]] = []
    if "texlive" in auto.values():
        found = texlive.get("programs") if isinstance(texlive.get("programs"), dict) else {}
        out.append(
            _check(
                "tex", "info", locale, code="doctor.tex_texlive", version=str(texlive.get("version") or "?"),
                path=str(texlive.get("bin_dir") or "-"), programs=programs, names=", ".join(sorted(found)), **facts,
            )
        )  # fmt: skip
    elif usable:
        out.append(
            _check(
                "tex", "info", locale, code="doctor.tex_docker", image=str(docker.get("image") or "-"),
                digest=str(docker.get("image_digest") or "-"), programs=programs, **facts,
            )
        )  # fmt: skip
    elif docker.get("daemon"):
        image = str(docker.get("image"))
        out.append(
            _check("tex", "warn", locale, code="doctor.tex_docker_image_missing", image=image, **facts)
        )
    elif tectonic.get("available"):
        path = str(tectonic.get("path"))
        out.append(_check("tex", "warn", locale, code="doctor.tex_tectonic_only", path=path, **facts))
    else:
        out.append(_check("tex", "warn", locale, code="doctor.tex_missing", **facts))
    if texlive.get("biber") == "broken":
        found = texlive.get("programs") if isinstance(texlive.get("programs"), dict) else {}
        path = str(found.get("biber") or "biber")
        out.append(_check("tex_biber", "info", locale, code="doctor.tex_biber_broken", path=path))
    if tectonic.get("available") and (usable or docker.get("daemon")):
        path = str(tectonic.get("path"))
        out.append(_check("tex_tectonic", "info", locale, code="doctor.tex_tectonic_refused", path=path))
    return out


def pandoc_checks(locale: str, report: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Pandoc for the optional one-way Word export (never installed by Orange)."""
    if report is None:
        from orange_core.papers.word import pandoc_report

        report = pandoc_report()
    facts = dict(report)
    reason = str(report.get("reason") or "")
    version = str(report.get("version") or "-")
    minimum = str(report.get("minimum") or "3.1")
    path = str(report.get("path") or "-")
    if report.get("available"):
        facts.update(version=version, path=path, figure_converter=str(report.get("figure_converter") or "-"))
        return [_check("pandoc", "info", locale, code="doctor.pandoc_ok", **facts)]
    facts.update(reason=reason or "missing", version=version, minimum=minimum, path=path)
    if reason in ("too_old", "no_lua"):
        code = "doctor.pandoc_too_old" if reason == "too_old" else "doctor.pandoc_no_lua"
        return [_check("pandoc", "warn", locale, code=code, **facts)]
    return [_check("pandoc", "info", locale, code="doctor.pandoc_missing", **facts)]


def _reserved_provider_check(state: AppState, locale: str) -> dict[str, Any] | None:
    """A provider configured under the id ``local``, which now names Orange's own local models (optional
    components): its catalog models are hidden and ``local:…`` routes mean Orange's models. Only shown
    when there is such a provider."""
    cfg = state.app_config.providers.get(LOCAL_PROVIDER_ID)
    if cfg is None:
        return None
    return _check(
        "reserved_provider",
        "warn",
        locale,
        code="doctor.reserved_provider_local",
        provider=LOCAL_PROVIDER_ID,
        kind=cfg.kind,
        base_url=cfg.base_url or "-",
        path=str(state.config_path),
    )


def _components_check(state: AppState, locale: str) -> dict[str, Any]:
    """Installed optional components; a warning for failed / outdated ones (no check is run)."""
    try:
        views = component_manager(state).list()
    except Exception as exc:
        log.warning("cannot list the optional components", exc_info=True)
        return _check(
            "components", "warn", locale, code="doctor.components_unreadable", error=_error_name(exc)
        )
    rows = [
        {"id": v.id, "state": v.state, "code": v.error.code if v.error is not None else None}
        for v in views
        if v.state in ("installed", "outdated", "failed", "installing")
    ]
    attention = [r for r in rows if r["state"] in ("failed", "outdated")]
    if attention:
        names = ", ".join(r["id"] for r in attention)
        return _check(
            "components", "warn", locale, code="doctor.components_attention", names=names, components=rows
        )
    if not rows:
        return _check("components", "info", locale, code="doctor.components_none", components=[])
    names = ", ".join(r["id"] for r in rows)
    return _check("components", "ok", locale, key="components_ok", names=names, components=rows)


def _skill_overrides_check(
    workspace: Any, locale: str, *, project_only: bool = False, **base: Any
) -> dict[str, Any]:
    """Overridden builtins whose builtin changed or was removed (plan §5.8): a warning naming them.

    ``workspace=None`` checks the user layer; with a workspace, ``project_only`` keeps just its
    project copies (the user layer is the machine-level check). Reading skills never fails the check.
    """
    from orange_core.skills import SkillScope, builtin_override_status

    try:
        statuses = builtin_override_status(workspace)
    except Exception as exc:
        log.warning("cannot read the builtin skill overrides", exc_info=True)
        return _check(
            "skill_overrides",
            "warn",
            locale,
            code="doctor.skill_overrides_unreadable",
            error=_error_name(exc),
            **base,
        )
    scoped = [s for s in statuses if not project_only or s.scope is SkillScope.PROJECT]
    # "Needs review" means the builtin changed and still ships; a removed builtin cannot be followed
    # (the copy stays in use), so it is only an informational note, not a permanent warning.
    changed = [s for s in scoped if s.builtin_changed and not s.builtin_removed]
    removed = [s for s in scoped if s.builtin_removed]
    if changed:
        names = ", ".join(s.name for s in changed)
        return _check(
            "skill_overrides",
            "warn",
            locale,
            code="doctor.skill_overrides_changed",
            names=names,
            count=len(changed),
            **base,
        )
    if removed:
        names = ", ".join(s.name for s in removed)
        return _check(
            "skill_overrides",
            "info",
            locale,
            code="doctor.skill_overrides_removed",
            names=names,
            count=len(removed),
            **base,
        )
    return _check("skill_overrides", "ok", locale, key="skill_overrides_ok", **base)


def _own_prompts_check(folder: Path, locale: str, *, project: bool = False, **base: Any) -> list[dict[str, Any]]:
    """Own prompts in ``folder`` that Orange does not use, mostly because its own text has got another variable since
    (the built-in one is used then); nothing when there are none."""
    from orange_core.prompts import PromptRegistry

    registry = PromptRegistry.for_workspace(folder) if project else PromptRegistry(user_root=folder)
    registry.ids()
    lines = []
    for problem in registry.refused:
        path = Path(str(problem.details.get("path") or folder))
        if not path.is_relative_to(folder):
            continue  # the same prompt for every project: the check of this computer names it
        keys = ("variables", "expected_variables", "declared", "used")
        given, wanted, declared, used = (set(problem.details.get(k) or ()) for k in keys)
        why = [
            t(f"server.doctor.prompt.{key}", locale, names=", ".join(sorted(names)))
            for key, names in (("missing", wanted - given), ("unknown", given - wanted), ("half", declared ^ used))
            if names
        ]
        name = path.relative_to(folder).as_posix()
        lines.append(f"{name}: {'; '.join(why) or t('server.doctor.prompt.unreadable', locale)}")
    if not lines:
        return []
    return [_check("own_prompts", "warn", locale, code="doctor.own_prompts_ignored", count=len(lines),
                   folder=str(folder), files="; ".join(lines), problems=lines, **base)]


# --- workspaces -------------------------------------------------------------------------------
def _state_mirror_check(ow: OpenWorkspace, locale: str, base: dict[str, Any]) -> dict[str, Any]:
    ws = ow.workspace
    started = time.perf_counter()
    try:
        log_seq = ws.events.last_seq
        projected = ws.state.last_seq
        mirror_ok = ws.read_only or ws.paths.state_db.is_file()
        if not ws.read_only:  # read-only workspaces keep no state.db mirror
            ws.query_entities("point")
    except Exception as exc:
        return _check(
            "state_mirror",
            "error",
            locale,
            code="doctor.state_mirror_unreadable",
            error=_error_name(exc),
            **base,
        )
    details = {
        "event_log_seq": log_seq,
        "projected_seq": projected,
        "state_db": str(ws.paths.state_db),
        **base,
    }
    if projected > log_seq:
        return _check("state_mirror", "error", locale, code="doctor.state_mirror_ahead", **details)
    if not mirror_ok:
        return _check("state_mirror", "warn", locale, code="doctor.state_mirror_missing", **details)
    if projected < log_seq:
        return _check("state_mirror", "info", locale, code="doctor.state_mirror_behind", **details)
    elapsed = round((time.perf_counter() - started) * 1000)
    return _check("state_mirror", "ok", locale, key="state_mirror_ok", elapsed_ms=elapsed, **details)


def _orphaned_jobs_check(
    ow: OpenWorkspace, locale: str, base: dict[str, Any], orphans: list[dict[str, Any]] | None
) -> dict[str, Any]:
    waiting = [o["job_id"] for o in orphans or [] if o["workspace_id"] == ow.id]
    jobs = ow.jobs
    orphaned: list[str] = []
    if jobs is None:
        if not waiting:
            return _check("orphaned_jobs", "info", locale, code="doctor.jobs_unavailable", **base)
    else:
        try:
            orphaned = [j.id for j in jobs.list(state="orphaned")]
        except Exception as exc:
            return _check(
                "orphaned_jobs", "warn", locale, code="doctor.jobs_unlisted", error=_error_name(exc), **base
            )
    ids = sorted(set(orphaned) | set(waiting))
    if ids:
        return _check(
            "orphaned_jobs",
            "warn",
            locale,
            code="doctor.orphaned_jobs",
            count=len(ids),
            ids=", ".join(ids),
            jobs=ids,
            **base,
        )
    return _check("orphaned_jobs", "ok", locale, key="orphaned_jobs_ok", **base)


def workspace_checks(
    ow: OpenWorkspace, locale: str = "en", *, orphans: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    ws = ow.workspace
    base = {"workspace_id": ws.id, "path": str(ws.root), "workspace_name": ws.name}
    out: list[dict[str, Any]] = []
    version = ws.config.schema_version
    versions = {"schema_version": version, "supported": SUPPORTED_SCHEMA_VERSION}
    if version < SUPPORTED_SCHEMA_VERSION:
        out.append(_check("schema", "warn", locale, code="workspace.needs_migration", **versions, **base))
    elif ws.read_only and ws.read_only_reason == "events":
        out.append(
            _check(
                "events",
                "error",
                locale,
                code="doctor.events_newer",
                event_version=ws.read_only_event_version,
                supported_event_version=ENVELOPE_VERSION,
                **base,
            )
        )
    elif ws.read_only:
        out.append(_check("schema", "error", locale, code="doctor.schema_newer", **versions, **base))
    else:
        out.append(_check("schema", "ok", locale, key="schema_ok", **versions, **base))
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.own import workspace_uses
    from orange_core.venues.reader import field_error_text

    registry = VenueRegistry.for_workspace(ws).load()
    broken = [b for b in registry.broken if b.layer == "workspace"]
    if broken:
        lines = [
            f"{b.file}: "
            + "; ".join(f"{e.field or '-'}: {field_error_text(e, locale)}" for e in b.errors)
            for b in broken
        ]
        out.append(_check("venue_profiles", "warn", locale, code="doctor.venue_profiles_invalid",
                          count=len(lines), files="; ".join(lines), problems=lines, **base))
    missing = sorted(
        ref
        for ref, uses in workspace_uses(ws, registry).items()
        if (uses["targets"] or uses["papers"]) and not registry.has(ref)
    )
    if missing:
        out.append(_check("venue_profiles", "warn", locale, code="doctor.venue_profiles_missing",
                          ids=", ".join(missing), missing_venue_profiles=missing, **base))
    out.append(_state_mirror_check(ow, locale, base))
    out.append(_index_check(_workspace_kb(ow), [KbLayer.PROJECT], locale, **base))
    out.append(_skill_overrides_check(ow.workspace, locale, project_only=True, **base))
    out.extend(_own_prompts_check(ws.paths.prompts_dir, locale, project=True, **base))
    out.append(_orphaned_jobs_check(ow, locale, base, orphans))
    warnings = list(ws.storage_warnings)
    if warnings:
        out.append(
            _check(
                "storage",
                "warn",
                locale,
                code="doctor.storage_unsafe",
                warnings=warnings,
                **base,
            )
        )
    else:
        out.append(_check("storage", "ok", locale, key="storage_ok", **base))
    cache = {"cache_path": str(ws.paths.cache_dir), **base}
    if ws.paths.cache_relocated:
        out.append(_check("cache", "ok", locale, key="cache_home", **cache))
    elif warnings:
        # the cache shares the risky drive: offer to keep it on this computer (orange cache move)
        out.append(_check("cache", "warn", locale, code="doctor.cache_risky", **cache))
    else:
        out.append(_check("cache", "ok", locale, key="cache_workspace", **cache))
    return out


@router.get("/doctor")
def doctor(
    state: StateDep,
    workspace: Annotated[str | None, Query(description="Check only this workspace")] = None,
    locale: Annotated[
        Literal["en", "zh-CN"] | None, Query(description="Message language (default: the app ui_locale)")
    ] = None,
) -> dict[str, Any]:
    loc = locale or state.app_config.locale.ui_locale
    try:
        orphans = _pending_orphans(state)
    except Exception:
        log.warning("the orphaned-job registry cannot be read", exc_info=True)
        orphans = None
    checks = machine_checks(state, loc, orphans=orphans)
    targets = [state.workspaces.get(workspace)] if workspace else state.workspaces.opened()
    for ow in targets:
        checks.extend(workspace_checks(ow, loc, orphans=orphans))
    statuses = {c["status"] for c in checks}
    overall = "error" if "error" in statuses else ("warn" if "warn" in statuses else "ok")
    return {"status": overall, "ok": overall != "error", "checks": checks}
