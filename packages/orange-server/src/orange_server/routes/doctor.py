"""``GET /doctor`` — health checks (plan §5.19 ``orange doctor``).

Each check is ``{id, status: ok|warn|error|info, message, details}`` (``message`` in English; ``id``
is the stable key ``doctor.<id>`` for localized UIs). Workspace checks run for ``?workspace=<id>`` or
for every workspace the server has open: schema version, state mirror vs. event log, orphaned jobs,
storage location. Machine checks: secret store (keyring), web assets, telemetry switches, and
informational TeX / MATLAB detection.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Annotated, Any

from fastapi import APIRouter, Query
from orange_core import __version__ as core_version
from orange_core.config import SUPPORTED_SCHEMA_VERSION
from orange_core.secrets import UnavailableBackend

from orange_server import API_VERSION, __version__
from orange_server.routes import StateDep
from orange_server.settings import PRIVACY_ENV_DEFAULTS
from orange_server.state import AppState
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["doctor"])

TEX_TOOLS = ("latexmk", "xelatex", "lualatex", "pdflatex", "tectonic", "bibtex", "biber")
MATLAB_TOOLS = ("matlab",)


def _check(check_id: str, status: str, message: str, **details: Any) -> dict[str, Any]:
    return {"id": check_id, "status": status, "message": message, "details": details}


def machine_checks(state: AppState) -> list[dict[str, Any]]:
    out = [
        _check(
            "server",
            "info",
            f"Orange server {__version__} (API {API_VERSION}), runtime {state.settings.runtime_mode}",
            version=__version__,
            core_version=core_version,
            api_version=API_VERSION,
            runtime_mode=state.settings.runtime_mode,
            jobs_enabled=state.jobs_enabled,
            dbos_enabled=state.settings.dbos_enabled,
            started_at=state.started_at.isoformat(),
            open_workspaces=len(state.workspaces.opened()),
        )
    ]
    try:
        backend = state.secrets.backend
    except Exception as exc:
        out.append(_check("keyring", "error", f"The secret store cannot be used: {type(exc).__name__}"))
    else:
        name = getattr(backend, "name", type(backend).__name__)
        if isinstance(backend, UnavailableBackend):
            out.append(
                _check(
                    "keyring",
                    "warn",
                    "No secure key storage is available; set keys with ORANGE_SECRET_* variables or install a keyring backend",
                    backend=name,
                )
            )
        else:
            out.append(_check("keyring", "ok", f"API keys are stored in: {name}", backend=name))
    web_root = state.settings.effective_web_root
    if (web_root / "index.html").is_file():
        out.append(_check("web_assets", "ok", "The web UI is installed", path=str(web_root)))
    else:
        out.append(
            _check(
                "web_assets", "warn", "The web UI is not built: run scripts/build_web.sh", path=str(web_root)
            )
        )
    off = {k: os.environ.get(k) for k in PRIVACY_ENV_DEFAULTS}
    changed = sorted(k for k, v in off.items() if v != PRIVACY_ENV_DEFAULTS[k])
    if changed:
        out.append(
            _check(
                "telemetry",
                "warn",
                "Some telemetry / banner switches were changed in the environment",
                variables=changed,
            )
        )
    else:
        out.append(_check("telemetry", "ok", "Telemetry of all dependencies is switched off"))
    tex = {tool: shutil.which(tool) for tool in TEX_TOOLS}
    found_tex = {k: v for k, v in tex.items() if v}
    out.append(
        _check(
            "tex",
            "info",
            "TeX tools found: "
            + (", ".join(sorted(found_tex)) if found_tex else "none (needed for papers, M2)"),
            tools=found_tex,
        )
    )
    matlab = {tool: shutil.which(tool) for tool in MATLAB_TOOLS}
    found_matlab = {k: v for k, v in matlab.items() if v}
    out.append(
        _check(
            "matlab",
            "info",
            "MATLAB found" if found_matlab else "MATLAB not found on PATH (optional)",
            tools=found_matlab,
        )
    )
    return out


def workspace_checks(ow: OpenWorkspace) -> list[dict[str, Any]]:
    ws = ow.workspace
    base = {"workspace_id": ws.id, "path": str(ws.root)}
    out: list[dict[str, Any]] = []
    version = ws.config.schema_version
    if ws.read_only:
        out.append(
            _check(
                "schema",
                "error",
                "This workspace was written by a newer Orange and is read-only; upgrade Orange",
                schema_version=version,
                supported=SUPPORTED_SCHEMA_VERSION,
                **base,
            )
        )
    else:
        out.append(
            _check(
                "schema",
                "ok",
                f"Schema version {version}",
                schema_version=version,
                supported=SUPPORTED_SCHEMA_VERSION,
                **base,
            )
        )
    started = time.perf_counter()
    try:
        log_seq = ws.events.last_seq
        projected = ws.state.last_seq
        mirror_ok = ws.read_only or ws.paths.state_db.is_file()
        if not ws.read_only:  # read-only workspaces keep no state.db mirror
            ws.query_entities("point")
    except Exception as exc:
        out.append(
            _check("state_mirror", "error", f"The state cache cannot be read: {type(exc).__name__}", **base)
        )
    else:
        details = {
            "event_log_seq": log_seq,
            "projected_seq": projected,
            "state_db": str(ws.paths.state_db),
            **base,
        }
        if projected > log_seq:
            out.append(
                _check(
                    "state_mirror",
                    "error",
                    "The state cache is ahead of the event log; run `orange doctor --rebuild`",
                    **details,
                )
            )
        elif not mirror_ok:
            out.append(
                _check(
                    "state_mirror", "warn", "The state cache file is missing; it will be rebuilt", **details
                )
            )
        elif projected < log_seq:
            out.append(
                _check(
                    "state_mirror", "info", "New events from another process are not projected yet", **details
                )
            )
        else:
            out.append(
                _check(
                    "state_mirror",
                    "ok",
                    "State cache matches the event log",
                    elapsed_ms=round((time.perf_counter() - started) * 1000),
                    **details,
                )
            )
    jobs = ow.jobs
    if jobs is None:
        out.append(
            _check("orphaned_jobs", "info", "Job tracking is not available in this installation", **base)
        )
    else:
        try:
            orphaned = [j.id for j in jobs.list(state="orphaned")]
        except Exception as exc:
            out.append(
                _check("orphaned_jobs", "warn", f"Jobs could not be listed: {type(exc).__name__}", **base)
            )
        else:
            if orphaned:
                out.append(
                    _check(
                        "orphaned_jobs",
                        "warn",
                        f"{len(orphaned)} orphaned job(s) need to be restarted",
                        jobs=orphaned,
                        **base,
                    )
                )
            else:
                out.append(_check("orphaned_jobs", "ok", "No orphaned jobs", **base))
    warnings = list(ws.storage_warnings)
    if warnings:
        out.append(
            _check(
                "storage",
                "warn",
                "The workspace is on a sync drive or network file system; keep it on a local disk",
                warnings=warnings,
                **base,
            )
        )
    else:
        out.append(_check("storage", "ok", "The workspace is on a local disk", **base))
    return out


@router.get("/doctor")
def doctor(
    state: StateDep, workspace: Annotated[str | None, Query(description="Check only this workspace")] = None
) -> dict[str, Any]:
    checks = machine_checks(state)
    targets = [state.workspaces.get(workspace)] if workspace else state.workspaces.opened()
    for ow in targets:
        checks.extend(workspace_checks(ow))
    statuses = {c["status"] for c in checks}
    overall = "error" if "error" in statuses else ("warn" if "warn" in statuses else "ok")
    return {"status": overall, "ok": overall != "error", "checks": checks}
