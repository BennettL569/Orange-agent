"""Version history and rollback of the automatic snapshots (plan §8 Q17, §5.19).

Workspaces are managed with git automatically (:mod:`orange_core.snapshots`); the GUI hides git and shows
only "version history" and "rollback" (``[git] hide_in_gui``, default on). This module reads the history
(:func:`list_snapshots`) and rolls the workspace back to one of its versions (:func:`rollback`).

A rollback
----------
1. is refused while a job is active (``workspace.jobs_active``), for a read-only workspace, without a
   repository or git, for a commit that is not on the workspace's first-parent history, that holds no
   workspace (``snapshots.not_a_version``), whose ``orange.toml`` has another ``schema_version`` (rolling back
   across a migration, ``snapshots.schema_mismatch``) or another ``workspace_id``
   (``snapshots.other_workspace``), or whose event log is not a prefix of the current one
   (``snapshots.log_diverged``);
2. takes a snapshot of the current state first ("before rollback"), so every rollback can be undone by
   rolling back to that version;
3. restores every tracked file to the chosen version except the event log
   (``git restore --source=<commit> --staged --worktree -- . ':(exclude).orange/events'``; git-ignored files
   - the cache, PDFs, experiment code, run artifacts - are not touched);
4. appends ``workspace.rolled_back`` (the log stays append-only; the projection voids the later events,
   :mod:`orange_core.events.rollback`), re-reads ``orange.toml`` without a ``config.changed`` event, and marks
   every job that was active at that version ``failed`` with reason ``jobs.needs_restart``;
5. takes a snapshot of the result.

Steps 2-5 hold the snapshot lock (:func:`orange_core.snapshots.snapshot_lock`), so a snapshot queued before
the rollback (the server's background snapshots) waits until the rollback is complete and can never commit
the restored files together with the event log of before the rollback.

The caller must make sure no other object of this process has the workspace open (the server closes it
first: ``WorkspaceManager.maintenance``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ReadOnlyWorkspace, ValidationFailed
from orange_core.snapshots import AUTHOR_EMAIL, _env, snapshot, snapshot_lock

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.events import Actor
    from orange_core.workspace import Workspace

__all__ = [
    "RollbackFailed",
    "SnapshotEntry",
    "SnapshotLogDiverged",
    "SnapshotNotAVersion",
    "SnapshotNotFound",
    "SnapshotOtherWorkspace",
    "SnapshotSchemaMismatch",
    "SnapshotsGitUnavailable",
    "SnapshotsNoRepo",
    "git_status",
    "list_snapshots",
    "parse_reasons",
    "preview_rollback",
    "rollback",
]

log = logging.getLogger(__name__)

_GIT_TIMEOUT_S = 120
_EVENTS_DIR = ".orange/events"
_EXCLUDE_EVENTS = f":(exclude){_EVENTS_DIR}"
MAX_CHANGED_FILES = 500
_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


class SnapshotsNoRepo(ConflictError):
    """The workspace has no git repository of its own (``orange init --no-git``)."""

    code = "snapshots.no_repo"


class SnapshotsGitUnavailable(ConflictError):
    """git is not installed."""

    code = "snapshots.git_unavailable"


class SnapshotNotFound(NotFoundError):
    code = "snapshots.not_found"


class SnapshotNotAVersion(ValidationFailed):
    """The commit holds no Orange workspace (no ``orange.toml`` or no event log)."""

    code = "snapshots.not_a_version"


class SnapshotSchemaMismatch(ConflictError):
    code = "snapshots.schema_mismatch"


class SnapshotOtherWorkspace(ConflictError):
    code = "snapshots.other_workspace"


class SnapshotLogDiverged(ConflictError):
    code = "snapshots.log_diverged"


class RollbackFailed(OrangeError):
    code = "snapshots.failed"
    http_status = 500


@dataclass
class SnapshotEntry:
    commit: str
    short: str
    at: str
    subject: str
    author_name: str
    author_email: str
    by_orange: bool
    reasons: list[dict[str, str]] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "commit": self.commit,
            "short": self.short,
            "at": self.at,
            "subject": self.subject,
            "author_name": self.author_name,
            "by_orange": self.by_orange,
            "reasons": self.reasons,
        }


# --- git ------------------------------------------------------------------------------------------


def git_status(root: Path) -> str:
    """``ok`` | ``no_repo`` | ``unavailable``."""
    if not (Path(root) / ".git").exists():
        return "no_repo"
    if shutil.which("git") is None:
        return "unavailable"
    return "ok"


def _require_git(root: Path) -> None:
    status = git_status(root)
    if status == "no_repo":
        raise SnapshotsNoRepo(
            "this workspace has no version history (it was created without git)", details={"path": str(root)}
        )
    if status == "unavailable":
        raise SnapshotsGitUnavailable("git is not installed", details={})


def _git(root: Path, *args: str, check: bool = True, text: bool = True) -> subprocess.CompletedProcess[Any]:
    exe = shutil.which("git")
    if exe is None:
        raise SnapshotsGitUnavailable("git is not installed", details={})
    return subprocess.run(
        [
            exe,
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.quotepath=off",
            "-c",
            "core.fsmonitor=false",
            "--no-pager",
            *args,
        ],
        cwd=root,
        env={**_env(), "GIT_OPTIONAL_LOCKS": "0"},
        check=check,
        capture_output=True,
        text=text,
        timeout=_GIT_TIMEOUT_S,
    )


def _head(root: Path) -> str | None:
    proc = _git(root, "rev-parse", "--verify", "-q", "HEAD", check=False)
    return proc.stdout.strip() or None if proc.returncode == 0 else None


# --- reasons of Orange's own snapshot messages ------------------------------------------------------

_PREFIX = "Orange snapshot: "
_REASON_PATTERNS: list[tuple[re.Pattern[str], str, tuple[str, ...]]] = [
    (re.compile(r"^job (?P<subject>\S+) (?P<value>\S+)$"), "job", ("subject", "value")),
    (re.compile(r"^research direction set$"), "direction", ()),
    (re.compile(r"^run (?P<subject>\S+) imported$"), "run_imported", ("subject",)),
    (re.compile(r"^run (?P<subject>\S+) marked (?P<value>\S+)$"), "run_marked", ("subject", "value")),
    (re.compile(r"^paper (?P<subject>\S+) created$"), "paper_created", ("subject",)),
    (re.compile(r"^paper (?P<subject>\S+) built$"), "paper_built", ("subject",)),
    (re.compile(r"^paper (?P<subject>\S+) (?P<value>\S+)$"), "paper_status", ("subject", "value")),
    (re.compile(r"^(?P<value>\d+) references imported$"), "references_imported", ("value",)),
    (re.compile(r"^(?P<value>\d+) references verified$"), "references_verified", ("value",)),
    (re.compile(r"^reference (?P<subject>\S+) (?P<value>added|confirmed|removed)$"), "reference", ("subject", "value")),
    (re.compile(r"^reference retraction status changed$"), "reference_retractions", ()),
    (re.compile(r"^dataset (?P<subject>\S+) (?P<value>\S+)$"), "dataset", ("subject", "value")),
    (
        re.compile(r"^venue profile (?P<subject>\S+) (?P<value>created|updated|imported|deleted)$"),
        "venue_profile",
        ("subject", "value"),
    ),
    (re.compile(r"^venue targets changed$"), "venue_targets", ()),
    (re.compile(r"^plan (?P<subject>\S+) (?P<value>locked|answered)$"), "plan", ("subject", "value")),
    (re.compile(r"^(?P<subject>\S+) changed$"), "point", ("subject",)),
    (re.compile(r"^\(\+(?P<value>\d+) more\)$"), "more", ("value",)),
]


def parse_reasons(subject: str) -> list[dict[str, str]]:
    """Structured reasons of an Orange snapshot subject (formats of :func:`snapshots.snapshot_reason` and of
    this module), so clients can show them in the UI language. ``[]`` for other commits."""
    if not subject.startswith(_PREFIX):
        return []
    rest = subject[len(_PREFIX) :].strip()
    m = re.match(r"^imported from (?P<subject>.+)$", rest)
    if m:
        return [{"kind": "imported", "subject": m.group("subject")}]
    m = re.match(r"^before rollback to (?P<subject>\S+)$", rest)
    if m:
        return [{"kind": "before_rollback", "subject": m.group("subject")}]
    m = re.match(r"^rolled back to (?P<subject>\S+)(?: \((?P<value>[^)]*)\))?$", rest)
    if m:
        item = {"kind": "rolled_back", "subject": m.group("subject")}
        if m.group("value"):
            item["value"] = m.group("value")
        return [item]
    m = re.match(r"^(?P<value>\d+) changes$", rest)
    if m:
        return [{"kind": "changes", "value": m.group("value")}]
    more = None
    m = re.search(r" \(\+(?P<value>\d+) more\)$", rest)
    if m:
        more = m.group("value")
        rest = rest[: m.start()]
    out: list[dict[str, str]] = []
    for part in [p.strip() for p in rest.split(", ") if p.strip()]:
        for pattern, kind, groups in _REASON_PATTERNS:
            hit = pattern.match(part)
            if hit:
                out.append({"kind": kind, **{g: hit.group(g) for g in groups}})
                break
        else:
            out.append({"kind": "other", "value": part})
    if more:
        out.append({"kind": "more", "value": more})
    return out


# --- history ------------------------------------------------------------------------------------


def list_snapshots(root: Path, *, limit: int = 50, skip: int = 0) -> tuple[str, list[SnapshotEntry], bool]:
    """``(status, entries newest first, has_more)``; ``status`` is ``ok`` | ``no_repo`` | ``unavailable``."""
    root = Path(root)
    status = git_status(root)
    if status != "ok" or _head(root) is None:
        return status, [], False
    limit = max(1, min(int(limit), 500))
    fmt = "%H%x1f%h%x1f%aI%x1f%an%x1f%ae%x1f%s%x1e"
    proc = _git(
        root, "log", "--first-parent", f"--format={fmt}", f"--max-count={limit + 1}", f"--skip={max(0, skip)}"
    )
    entries: list[SnapshotEntry] = []
    for record in proc.stdout.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split("\x1f")
        if len(parts) != 6:
            continue
        sha, short, at, name, email, subject = parts
        entries.append(
            SnapshotEntry(
                commit=sha,
                short=short,
                at=at,
                subject=subject,
                author_name=name,
                author_email=email,
                by_orange=email == AUTHOR_EMAIL,
                reasons=parse_reasons(subject) if email == AUTHOR_EMAIL else [],
            )
        )
    has_more = len(entries) > limit
    return status, entries[:limit], has_more


def resolve_commit(root: Path, ref: str) -> str:
    """The full id of ``ref`` (a commit id or a unique prefix of one) if it is on the workspace's
    first-parent history; raises :class:`SnapshotNotFound` otherwise."""
    _require_git(root)
    text = str(ref).strip()
    if not _SHA_RE.match(text):
        raise SnapshotNotFound(f"no version {ref!r}", details={"version": str(ref)})
    proc = _git(root, "rev-parse", "--verify", "-q", f"{text}^{{commit}}", check=False)
    full = proc.stdout.strip() if proc.returncode == 0 else ""
    if not full:
        raise SnapshotNotFound(f"no version {ref!r}", details={"version": str(ref)})
    history = _git(root, "rev-list", "--first-parent", "HEAD", check=False).stdout.split()
    if full not in history:
        raise SnapshotNotFound(f"{ref!r} is not a version of this workspace", details={"version": str(ref)})
    return full


def _show(root: Path, commit: str, path: str) -> str | None:
    proc = _git(root, "show", f"{commit}:{path}", check=False)
    return proc.stdout if proc.returncode == 0 else None


def _target_seq(root: Path, commit: str) -> tuple[int, str] | None:
    """``(seq, event id)`` of the last complete event in the commit's event log."""
    proc = _git(root, "ls-tree", "--name-only", f"{commit}:{_EVENTS_DIR}", check=False)
    if proc.returncode != 0:
        return None
    names = sorted(n for n in proc.stdout.split() if re.match(r"^\d{4}-\d{2}\.jsonl$", n))
    for name in reversed(names):
        text = _show(root, commit, f"{_EVENTS_DIR}/{name}")
        if not text:
            continue
        lines = text.split("\n")
        complete = lines[:-1] if not text.endswith("\n") else lines  # a torn last line does not count
        for line in reversed(complete):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            seq = data.get("seq")
            bend = data.get("bend")
            if isinstance(bend, int) and isinstance(seq, int) and bend > seq:
                continue  # the rest of this batch is missing: not a complete batch
            if isinstance(seq, int) and isinstance(data.get("id"), str):
                return seq, data["id"]
    return None


def _target_toml(root: Path, commit: str) -> dict[str, Any] | None:
    import tomllib

    text = _show(root, commit, "orange.toml")
    if text is None:
        return None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None


def _active_jobs(ws: Workspace) -> list[str]:
    try:
        from orange_core.explore.jobs import ACTIVE_STATES, JobService
    except ModuleNotFoundError:  # pragma: no cover
        return []
    return sorted(j.id for j in JobService(ws).list() if j.state in ACTIVE_STATES)


def _changed_files(root: Path, commit: str) -> list[dict[str, str]]:
    """What a rollback to ``commit`` changes in the files: ``revert`` (modified since), ``restore``
    (deleted since), ``remove`` (added since, including files not yet in any snapshot)."""
    proc = _git(
        root,
        "diff",
        "--no-ext-diff",
        "--no-renames",
        "--name-status",
        commit,
        "--",
        ".",
        _EXCLUDE_EVENTS,
        check=False,
    )
    mapping = {"M": "revert", "D": "restore", "A": "remove", "T": "revert"}
    out: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        if "\t" not in line:
            continue
        status, path = line.split("\t", 1)
        out.append({"status": mapping.get(status[:1], "revert"), "path": path})
    untracked = _git(
        root, "ls-files", "--others", "--exclude-standard", "--", ".", _EXCLUDE_EVENTS, check=False
    )
    for path in untracked.stdout.splitlines():
        if path:
            out.append({"status": "remove", "path": path})
    out.sort(key=lambda item: item["path"])
    return out


def _check_target(ws: Workspace, commit: str) -> tuple[int, dict[str, Any]]:
    """Validate a rollback target; returns ``(seq at that version, its orange.toml)``."""
    toml = _target_toml(ws.root, commit)
    target = _target_seq(ws.root, commit)
    if toml is None or target is None:
        raise SnapshotNotAVersion(
            "this version holds no Orange workspace state", details={"version": commit[:12]}
        )
    version = toml.get("schema_version", 1)
    if version != ws.config.schema_version:
        raise SnapshotSchemaMismatch(
            "this version has another workspace format (it is from before a migration)",
            details={"version": commit[:12], "schema_version": version, "current": ws.config.schema_version},
        )
    project = toml.get("project") if isinstance(toml.get("project"), dict) else {}
    if project.get("workspace_id") != ws.id:
        raise SnapshotOtherWorkspace(
            "this version belongs to another workspace id (e.g. before an import gave this copy a new id)",
            details={"version": commit[:12]},
        )
    seq, event_id = target
    current = next(iter(ws.events.iter_events(seq - 1)), None)
    if current is None or current.seq != seq or current.id != event_id:
        raise SnapshotLogDiverged(
            "the event log of this version is not part of the current log", details={"version": commit[:12]}
        )
    return seq, toml


def preview_rollback(ws: Workspace, commit: str) -> dict[str, Any]:
    """What a rollback to ``commit`` would do (no changes are made)."""
    _require_git(ws.root)
    full = resolve_commit(ws.root, commit)
    head = _head(ws.root)
    blockers: list[str] = []
    to_seq: int | None = None
    try:
        to_seq, _toml = _check_target(ws, full)
    except OrangeError as exc:
        blockers.append(exc.code)
    jobs = _active_jobs(ws)
    if jobs:
        blockers.append("workspace.jobs_active")
    if ws.read_only:
        blockers.append("workspace.read_only")
    info = _git(ws.root, "log", "-1", "--format=%h%x1f%aI%x1f%s", full).stdout.strip().split("\x1f")
    short, at, subject = [*info, "", "", ""][:3]
    changed = _changed_files(ws.root, full)
    return {
        "commit": full,
        "short": short,
        "at": at,
        "subject": subject,
        "reasons": parse_reasons(subject),
        "current": full == head,
        "to_seq": to_seq,
        "schema_version": ws.config.schema_version,
        "changed_files": changed[:MAX_CHANGED_FILES],
        "changed_total": len(changed),
        "jobs_active": jobs,
        "blockers": blockers,
        "can_rollback": not blockers,
    }


def _restore(root: Path, commit: str) -> None:
    with snapshot_lock(root):
        _git(root, "restore", f"--source={commit}", "--staged", "--worktree", "--", ".", _EXCLUDE_EVENTS)


def rollback(ws: Workspace, commit: str, *, actor: Actor | None = None) -> dict[str, Any]:
    """Roll the workspace back to the version ``commit`` (see the module docstring)."""
    from orange_core.events import Actor, NewEvent
    from orange_core.events.rollback import ROLLED_BACK, effective_ranges_at
    from orange_core.workspace import WorkspaceJobsActive

    if ws.read_only:
        raise ReadOnlyWorkspace("this workspace is read-only", details={"path": str(ws.root)})
    _require_git(ws.root)
    full = resolve_commit(ws.root, commit)
    root = ws.root
    with ws.transaction():
        jobs = _active_jobs(ws)
        if jobs:
            raise WorkspaceJobsActive(
                f"stop or finish the active jobs before rolling back ({', '.join(jobs)})",
                details={"jobs": jobs, "ids": ", ".join(jobs)},
            )
        seq, _toml = _check_target(ws, full)
        info = _git(root, "log", "-1", "--format=%h%x1f%aI", full).stdout.strip().split("\x1f")
        short, at = [*info, "", ""][:2]
        changed = _changed_files(root, full)
        # held from the snapshot before to the one after (module docstring); inside the transaction
        # (event-log lock first, then the snapshot lock: snapshot() never takes the event-log lock)
        with snapshot_lock(root):
            saved = snapshot(root, f"Orange snapshot: before rollback to {short}")
            before = _head(root)
            if saved not in ("committed", "nothing") or before is None:
                raise RollbackFailed(
                    "the current state could not be saved first, so nothing was rolled back",
                    details={"version": short, "snapshot": saved},
                )
            try:
                _restore(root, full)
            except (OSError, subprocess.SubprocessError) as exc:
                detail = getattr(exc, "stderr", "") or ""
                log.warning(
                    "rollback of %s to %s failed: %s %s", root, short, type(exc).__name__, str(detail)[:300]
                )
                if before:
                    try:
                        _restore(root, before)
                    except (OSError, subprocess.SubprocessError):
                        log.exception("restoring %s after a failed rollback failed", root)
                raise RollbackFailed(
                    "the files could not be restored; nothing was changed", details={"version": short}
                ) from exc
            effective = effective_ranges_at(ws.events.rollbacks(), seq)
            ws.commit(
                NewEvent(
                    type=ROLLED_BACK,
                    idem=f"rollback:{before}:{full}:{ws.state.last_seq}",
                    actor=actor or Actor.user("cli"),
                    subject=ws.id,
                    data={"to_commit": full, "to_seq": seq, "before_commit": before, "effective": effective},
                )
            )
            marked = _mark_jobs(ws)
            date = at[:10] if at else ""
            snapshot(root, f"Orange snapshot: rolled back to {short}" + (f" ({date})" if date else ""))
            after = _head(root)
    return {
        "to_commit": full,
        "short": short,
        "at": at,
        "to_seq": seq,
        "before_commit": before,
        "before_short": before[:7] if before else None,
        "after_commit": after,
        "jobs_marked": marked,
        "changed_files": changed[:MAX_CHANGED_FILES],
        "changed_total": len(changed),
    }


def _mark_jobs(ws: Workspace) -> list[str]:
    """Jobs that are active in the rolled-back state → ``failed`` (``jobs.needs_restart``)."""
    from orange_core.events import Actor

    try:
        from orange_core.explore.jobs import ACTIVE_STATES, JobService
    except ModuleNotFoundError:  # pragma: no cover
        return []
    service = JobService(ws)
    marked = []
    for job in service.list():
        if job.state in ACTIVE_STATES:
            service.set_state(job.id, "failed", reason="jobs.needs_restart", actor=Actor.system("rollback"))
            marked.append(job.id)
    return sorted(marked)
