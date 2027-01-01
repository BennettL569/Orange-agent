"""Automatic git snapshots of a workspace (plan §5.19, ``[git] auto_commit``).

``orange init`` creates a git repository in the workspace. While a workspace is open in the server,
:func:`subscribe_snapshots` commits everything that is not git-ignored (``.orange-cache/``, PDFs,
experiment code … are, see ``workspace.GITIGNORE_LINES``) after the moments worth a restore point:

* a job ended (``job.state_changed`` to ``completed`` / ``failed`` / ``cancelled``);
* the research direction was set (``direction.set``);
* the user changed a research point (any ``point.*`` event with a user actor: ``point sync``,
  edits, selection, archiving …);
* an experiment plan was locked, or the user said what belongs to it (``plan.locked``, ``plan.matched``,
  ``plan.judged``: its ``contract.yaml`` is committed; a saved draft makes no version);
* a run was imported or marked (``run.imported``, ``run.marked``: the ledger and ``run.json``
  change with them);
* a paper was created, built successfully, or changed status (``paper.created``, ``paper.built``
  with ``ok``, ``paper.status_changed``: its sources and generated files are worth a restore point);
* the venue targets changed (``config.changed`` with ``venues.targets``: the CLI, the web and a
  hand edit of ``orange.toml``; also ``venue.targets_changed``), or a venue profile of the project
  itself was saved or deleted (``venue.profile_changed``);
* the reference library changed (``reference.added`` / ``confirmed`` / ``removed``, and a retraction
  re-check that changed a status: ``references/library.json`` is committed — fetched full texts in
  ``references/pdf`` / ``references/parsed`` are git-ignored);
* the dataset registry changed (any ``dataset.*`` event: ``data/MANIFEST.sha256`` and
  ``data/DATASHEET.md`` change with it; the data files themselves are git-ignored).

Snapshots never block or fail the operation that triggered them: they run on one background thread
per workspace (triggers that arrive while a snapshot runs are folded into the next one), and every
git problem is logged and swallowed. Snapshots of one workspace are serialised by a per-folder,
re-entrant lock (:func:`snapshot_lock`); a rollback (:mod:`orange_core.history`) holds it from its
"before" snapshot to its final one, so a snapshot that was already queued cannot commit restored files
together with the event log of before the rollback. Commits are authored by ``Orange <orange@localhost>`` with hooks
and signing disabled, so a user's git setup cannot make them hang. ``auto_commit = false`` (read at
each trigger) turns them off. A writer whose files follow its event (the venue-fit views after a
change of the targets) keeps the queued snapshot back with :func:`hold_snapshots`.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.events import Event
    from orange_core.workspace import Workspace

__all__ = [
    "SnapshotResult",
    "hold_snapshots",
    "snapshot",
    "snapshot_lock",
    "snapshot_reason",
    "subscribe_snapshots",
]

log = logging.getLogger(__name__)

SnapshotResult = Literal["committed", "nothing", "no_repo", "unavailable", "failed"]

AUTHOR_NAME = "Orange"
AUTHOR_EMAIL = "orange@localhost"
_TERMINAL_JOB_STATES = frozenset({"completed", "failed", "cancelled"})
_GIT_TIMEOUT_S = 120

_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_holds: dict[str, int] = {}
_holds_released = threading.Condition()


def _key(root: Path) -> str:
    try:
        return str(Path(root).resolve())
    except OSError:  # pragma: no cover - an unreadable path keeps its absolute spelling
        return str(Path(root).absolute())


def _lock_for(root: Path) -> threading.RLock:
    key = _key(root)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.RLock()
        return lock


@contextmanager
def snapshot_lock(root: Path | str) -> Iterator[None]:
    """Hold the snapshot lock of the workspace at ``root``: no snapshot of this process runs meanwhile
    (re-entrant, so :func:`snapshot` may be called inside).

    Lock order: a caller that also holds the event-log lock (``Workspace.transaction``) takes that one
    first. :func:`snapshot` only runs git and never takes the event-log lock, so there is no inversion -
    keep it that way."""
    with _lock_for(Path(root)):
        yield


@contextmanager
def hold_snapshots(root: Path | str) -> Iterator[None]:
    """Queued snapshots of the workspace at ``root`` are not taken before the block ends, so that the
    files written after an event are part of its version. Not a lock: only the snapshot thread waits for
    it, so it takes no part in the lock order of :func:`snapshot_lock`."""
    key = _key(Path(root))
    with _holds_released:
        _holds[key] = _holds.get(key, 0) + 1
    try:
        yield
    finally:
        with _holds_released:
            _holds[key] -= 1
            if not _holds[key]:
                del _holds[key]
                _holds_released.notify_all()


def _wait_released(root: Path) -> None:
    key = _key(root)
    with _holds_released:
        _holds_released.wait_for(lambda: key not in _holds, timeout=_GIT_TIMEOUT_S)


def _env() -> dict[str, str]:
    """Clean environment (no Orange secrets) with a fixed author / committer."""
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "TMPDIR", "SYSTEMROOT")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(
        {
            "GIT_AUTHOR_NAME": AUTHOR_NAME,
            "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
            "GIT_COMMITTER_NAME": AUTHOR_NAME,
            "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return env


def snapshot(root: Path | str, message: str) -> SnapshotResult:
    """Commit the current state of the workspace at ``root`` (``git add -A`` + ``git commit``).

    Returns ``committed``, ``nothing`` (no change since the last snapshot), ``no_repo`` (the
    workspace has no repository of its own, e.g. ``orange init --no-git``), ``unavailable`` (git is
    not installed) or ``failed`` (logged). Never raises."""
    root = Path(root)
    if not (root / ".git").exists():
        return "no_repo"
    exe = shutil.which("git")
    if exe is None:
        return "unavailable"
    env = _env()

    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [
                exe,
                "-c",
                f"core.hooksPath={os.devnull}",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.fsmonitor=false",  # also passed on to git processes git itself starts
                *args,
            ],
            cwd=root,
            env=env,
            check=check,
            capture_output=True,
            timeout=_GIT_TIMEOUT_S,
        )

    with _lock_for(root):
        try:
            git("add", "-A")
            staged = git("diff", "--cached", "--quiet", check=False)
            if staged.returncode == 0:
                return "nothing"
            git("commit", "-q", "--no-verify", "-m", message)
        except (OSError, subprocess.SubprocessError) as exc:
            detail = getattr(exc, "stderr", b"") or b""
            log.warning(
                "workspace snapshot in %s failed: %s %s",
                root,
                type(exc).__name__,
                detail.decode("utf-8", "replace").strip()[:300],
            )
            return "failed"
    return "committed"


#: ``reference.*`` events that change ``references/library.json`` (committed to git) → message verb.
_REFERENCE_SNAPSHOTS = {
    "reference.added": "added",
    "reference.confirmed": "confirmed",
    "reference.removed": "removed",
}


def snapshot_reason(events: Iterable[Event]) -> str | None:
    """Commit message for a batch of events, or ``None`` when nothing in it calls for a snapshot."""
    reasons = _reasons(events)
    return _message(reasons) if reasons else None


def _message(reasons: list[str]) -> str:
    unique = list(dict.fromkeys(reasons))
    shown = ", ".join(unique[:5]) + (f" (+{len(unique) - 5} more)" if len(unique) > 5 else "")
    return f"Orange snapshot: {shown}"


def _reasons(events: Iterable[Event]) -> list[str]:
    reasons: list[str] = []
    for event in events:
        data = event.data or {}
        if event.type == "job.state_changed" and str(data.get("to")) in _TERMINAL_JOB_STATES:
            reasons.append(f"job {event.subject} {data.get('to')}")
        elif event.type == "direction.set":
            reasons.append("research direction set")
        elif event.type.startswith("point.") and event.actor.kind == "user" and event.subject:
            reasons.append(f"{event.subject} changed")
        elif event.type == "plan.locked" and event.subject:
            reasons.append(f"plan {event.subject} locked")
        elif event.type in ("plan.matched", "plan.judged") and event.subject:
            # the first lock leaves earlier runs out of the plan in the same commit: that is no answer of its own
            if event.type == "plan.judged" or reasons[-1:] != [f"plan {event.subject} locked"]:
                reasons.append(f"plan {event.subject} answered")
        elif event.type == "run.imported" and event.subject:
            reasons.append(f"run {event.subject} imported")
        elif event.type == "run.marked" and event.subject:
            reasons.append(f"run {event.subject} marked {data.get('mark')}")
        elif event.type == "paper.created" and event.subject:
            reasons.append(f"paper {event.subject} created")
        elif event.type == "paper.built" and event.subject and data.get("ok") is True:
            reasons.append(f"paper {event.subject} built")
        elif event.type == "paper.status_changed" and event.subject:
            reasons.append(f"paper {event.subject} {data.get('to')}")
        elif event.type in _REFERENCE_SNAPSHOTS and event.subject:
            reasons.append(f"reference {event.subject} {_REFERENCE_SNAPSHOTS[event.type]}")
        elif event.type == "reference.retractions_checked" and (
            data.get("newly_retracted") or data.get("unretracted")
        ):
            reasons.append("reference retraction status changed")
        elif event.type == "reference.imported":
            citekeys = data.get("citekeys")
            if isinstance(citekeys, list) and citekeys:
                reasons.append(f"{len(citekeys)} references imported")
        elif event.type == "reference.verified":
            verified = data.get("verified")
            if isinstance(verified, list) and verified:
                reasons.append(f"{len(verified)} references verified")
        elif event.type.startswith("dataset.") and event.subject:
            reasons.append(f"dataset {event.subject} {event.type.removeprefix('dataset.')}")
        elif event.type == "venue.profile_changed" and event.subject and data.get("layer") != "user":
            action = str(data.get("action") or "updated")
            reasons.append(f"venue profile {event.subject} {action}")
        elif event.type == "venue.targets_changed":
            reasons.append("venue targets changed")
        elif event.type == "config.changed":
            changed = data.get("changed")
            if isinstance(changed, list) and "venues.targets" in changed:
                reasons.append("venue targets changed")
    return reasons


def _auto_commit(ws: Workspace) -> bool:
    try:
        return bool(ws.config.git.auto_commit)
    except Exception:  # pragma: no cover - an unreadable config keeps the default
        return True


def subscribe_snapshots(
    ws: Workspace, *, run: Callable[[Path, str], SnapshotResult] = snapshot
) -> Callable[[], None]:
    """Take a snapshot (on a background thread) after every batch of events that calls for one (see
    the module docstring). Returns the unsubscribe function."""
    pending: list[list[str]] = []
    guard = threading.Lock()
    worker: list[threading.Thread] = []
    root = Path(ws.root)

    def drain() -> None:
        while True:
            _wait_released(root)
            with guard:
                if not pending:
                    worker.clear()
                    return
                # batches folded into one snapshot keep their reasons, the earliest first
                message = _message([reason for batch in pending for reason in batch])
                pending.clear()
            _wait_released(root)  # a hold that began meanwhile covers what was just taken
            run(root, message)

    def on_events(events: Iterable[Event]) -> None:
        reasons = _reasons(events)
        if not reasons or not _auto_commit(ws):
            return
        with guard:
            pending.append(reasons)
            if worker:
                return
            thread = threading.Thread(target=drain, name=f"orange-snapshot-{ws.id}", daemon=True)
            worker.append(thread)
        thread.start()

    return ws.subscribe(on_events)
