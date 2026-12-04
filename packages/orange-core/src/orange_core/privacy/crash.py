"""Local, scrubbed crash reports (plan §5.18: "崩溃报告默认关闭……不含提示词、研究点、论文、文献、路径").

Orange is zero-telemetry and has no endpoint to send reports to. With ``[telemetry] crash_reports =
true`` (off by default) an unexpected failure — an unhandled server error, a job that fails with an
internal error, an unexpected CLI error — writes one JSON file to ``~/.orange/crash-reports/`` (folder
0700, file 0600, at most :data:`MAX_REPORTS`, oldest removed). The user may attach one to a bug report
themselves (``orange privacy crash-reports``, Settings → Privacy).

A report is built from *types and code locations only*:

* versions: Orange, Python, OS name and machine architecture;
* the exception's qualified class name, Orange's stable error ``code`` when it is an
  :class:`~orange_core.errors.OrangeError`, and the class names of chained causes;
* where it happened: ``server_request`` with the HTTP method and the **route template**
  (``/api/workspaces/{ws}/points``, never the concrete path or query), ``job`` with the job kind, or
  ``cli`` with the command name;
* the stack as frames ``{module, function, line}`` (the module's ``__name__``; never a file path), at
  most :data:`MAX_FRAMES` innermost.

It never contains the exception message, arguments, local variables, request bodies, environment
variables, user or host names, or paths — so prompts, research points, papers and literature cannot
end up in it. Writing never raises: a failure is logged and ignored.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Literal

from pydantic import BaseModel, Field

from orange_core import __version__
from orange_core.errors import NotFoundError, OrangeError
from orange_core.paths import ensure_private_dir, home_paths

__all__ = [
    "MAX_FRAMES",
    "MAX_REPORTS",
    "CrashFrame",
    "CrashLocation",
    "CrashReport",
    "CrashReportNotFound",
    "build_crash_report",
    "clear_crash_reports",
    "crash_reports_dir",
    "list_crash_reports",
    "read_crash_report",
    "record_crash",
    "write_crash_report",
]

log = logging.getLogger(__name__)

MAX_FRAMES = 40
MAX_REPORTS = 50
FILE_MODE = 0o600
#: Report ids: 12 lower-case hex characters (also the end of the file name).
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
#: Identifier-like text only (module names, function names, route templates, job kinds, commands).
_SAFE_RE = re.compile(r"[^A-Za-z0-9_.:<>{}/\-]")


class CrashReportNotFound(NotFoundError):
    code = "privacy.crash_report_not_found"


def _safe(value: str | None, limit: int = 160) -> str | None:
    """Keep identifier characters only and bound the length (a route template, a module name …)."""
    if value is None:
        return None
    return _SAFE_RE.sub("_", value)[:limit]


class CrashFrame(BaseModel):
    module: str
    function: str
    line: int


class CrashLocation(BaseModel):
    kind: Literal["server_request", "job", "cli", "other"] = "other"
    method: str | None = None
    route: str | None = None
    """The route *template* (``/api/workspaces/{ws}/points``), never the requested path."""
    job_kind: str | None = None
    command: str | None = None


class CrashReport(BaseModel):
    """One crash, scrubbed (see the module docstring for what is and is not in it)."""

    id: str
    created_at: datetime
    orange_version: str
    python_version: str
    os: str
    machine: str
    exception_type: str
    error_code: str | None = None
    causes: list[str] = Field(default_factory=list)
    """Qualified class names of the chained causes (``__cause__`` / ``__context__``), outermost first."""
    where: CrashLocation = Field(default_factory=CrashLocation)
    frames: list[CrashFrame] = Field(default_factory=list)
    """Innermost last, at most :data:`MAX_FRAMES`."""


def _type_name(exc: BaseException) -> str:
    cls = type(exc)
    return _safe(f"{cls.__module__}.{cls.__qualname__}") or "unknown"


def _frames(tb: TracebackType | None) -> list[CrashFrame]:
    frames: list[CrashFrame] = []
    while tb is not None:
        frame = tb.tb_frame
        module = frame.f_globals.get("__name__")
        frames.append(
            CrashFrame(
                module=_safe(module if isinstance(module, str) else "?") or "?",
                function=_safe(frame.f_code.co_name) or "?",
                line=int(tb.tb_lineno or 0),
            )
        )
        tb = tb.tb_next
    return frames[-MAX_FRAMES:]


def build_crash_report(
    exc: BaseException,
    *,
    kind: Literal["server_request", "job", "cli", "other"] = "other",
    method: str | None = None,
    route: str | None = None,
    job_kind: str | None = None,
    command: str | None = None,
) -> CrashReport:
    """The scrubbed report of ``exc`` (pure apart from the clock and a random id)."""
    causes: list[str] = []
    seen = {id(exc)}
    cur = exc.__cause__ or exc.__context__
    while cur is not None and id(cur) not in seen and len(causes) < 10:
        seen.add(id(cur))
        causes.append(_type_name(cur))
        cur = cur.__cause__ or cur.__context__
    code = exc.code if isinstance(exc, OrangeError) else None
    return CrashReport(
        id=uuid.uuid4().hex[:12],
        created_at=datetime.now(UTC),
        orange_version=__version__,
        python_version=platform.python_version(),
        os=_safe(platform.system()) or "unknown",
        machine=_safe(platform.machine()) or "unknown",
        exception_type=_type_name(exc),
        error_code=_safe(code) if isinstance(code, str) else None,
        causes=causes,
        where=CrashLocation(
            kind=kind,
            method=_safe(method.upper() if method else None, 10),
            route=_safe(route),
            job_kind=_safe(job_kind, 40),
            command=_safe(command, 80),
        ),
        frames=_frames(exc.__traceback__),
    )


def crash_reports_dir(home: Path | None = None) -> Path:
    """``<ORANGE_HOME>/crash-reports`` (not created)."""
    return (home_paths(create=False).crash_reports) if home is None else home / "crash-reports"


def _files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.json") if p.is_file() and _ID_RE.match(p.stem.rsplit("-", 1)[-1]))


def write_crash_report(report: CrashReport, *, home: Path | None = None) -> Path | None:
    """Write ``report`` (0600) and keep the newest :data:`MAX_REPORTS`. Never raises."""
    try:
        folder = ensure_private_dir(crash_reports_dir(home))
        stamp = report.created_at.strftime("%Y%m%dT%H%M%S%fZ")
        path = folder / f"{stamp}-{report.id}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(report.model_dump_json(indent=2))
        for old in _files(folder)[:-MAX_REPORTS]:
            old.unlink(missing_ok=True)
        return path
    except Exception:  # never let crash reporting cause a second failure
        log.warning("could not write a crash report", exc_info=False)
        return None


def record_crash(
    exc: BaseException,
    *,
    enabled: bool,
    home: Path | None = None,
    kind: Literal["server_request", "job", "cli", "other"] = "other",
    method: str | None = None,
    route: str | None = None,
    job_kind: str | None = None,
    command: str | None = None,
) -> Path | None:
    """Build and write a report when ``enabled`` (the user's ``[telemetry] crash_reports``). Never raises."""
    if not enabled:
        return None
    try:
        report = build_crash_report(
            exc, kind=kind, method=method, route=route, job_kind=job_kind, command=command
        )
    except Exception:
        log.warning("could not build a crash report", exc_info=False)
        return None
    return write_crash_report(report, home=home)


def list_crash_reports(*, home: Path | None = None) -> list[CrashReport]:
    """Readable reports, newest first (unreadable files are skipped)."""
    out: list[CrashReport] = []
    for path in reversed(_files(crash_reports_dir(home))):
        try:
            out.append(CrashReport.model_validate(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def read_crash_report(report_id: str, *, home: Path | None = None) -> CrashReport:
    """One report by id; ids are validated (no path traversal). Raises :class:`CrashReportNotFound`."""
    if not _ID_RE.match(report_id or ""):
        raise CrashReportNotFound("no such crash report", details={"id": _safe(report_id, 40)})
    for path in _files(crash_reports_dir(home)):
        if path.stem.endswith(f"-{report_id}"):
            try:
                return CrashReport.model_validate(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                break
    raise CrashReportNotFound("no such crash report", details={"id": report_id})


def clear_crash_reports(*, home: Path | None = None) -> int:
    """Delete every report; returns how many were removed."""
    removed = 0
    for path in _files(crash_reports_dir(home)):
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed
