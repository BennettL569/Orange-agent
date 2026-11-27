"""DBOS configuration and lifecycle for the server process (plan D5, docs/dev/api-notes/dbos-durable.md).

Rules this module enforces (all verified in the API notes):

* **One process, one executor.** Only the local server launches DBOS, with the fixed executor id
  :data:`EXECUTOR_ID`; a second live process with the same executor id on the same SQLite file would
  "recover" (and re-run) the first one's workflows. The server's instance lock (``server.json``)
  guarantees there is one server per Orange home.
* **Pinned application version.** Recovery only picks up ``PENDING`` workflows whose
  ``application_version``, ``executor_id`` and app name all match. :data:`ORANGE_WF_VERSION` is a
  constant: bump it **only** for a deliberate breaking change of a workflow's step sequence (and
  then handle the older pending workflows, see :mod:`orange_server.jobs.runner`).
* **Launch inside the serving event loop.** :func:`launch` must be called from the event loop that
  serves the app (the FastAPI lifespan): DBOS then adopts that loop as its "main loop", so new *and*
  recovered async workflows all run on it.
* System database: ``<home>/durable.sqlite`` (0600), short notification polling interval (SQLite has
  no LISTEN/NOTIFY: ``recv`` latency is the polling interval), no Conductor, no OTLP.
* **DBOS Cloud environment ignored.** dbos reads ``DBOS__CLOUD`` once, at import time
  (``GlobalParams.dbos_cloud``); in "cloud mode" it ignores the pinned version / executor id, takes
  the database URL and app name from the environment, enables OTLP and connects to Conductor.
  :func:`launch` forces the flag off and drops the cloud variables (:data:`CLOUD_ENV_VARS`) first.
* ``DBOS(config)`` is a process-wide singleton that ignores a second config, so :func:`launch` /
  :func:`shutdown` own it; tests use :func:`fresh_dbos` (fresh SQLite file per test).
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from dbos import DBOS, DBOSConfig

__all__ = [
    "CLOUD_ENV_VARS",
    "DBOS_APP_NAME",
    "DB_FILENAME",
    "DEFAULT_POLLING_INTERVAL_S",
    "EXECUTOR_ID",
    "ORANGE_WF_VERSION",
    "dbos_config",
    "fresh_dbos",
    "is_launched",
    "launch",
    "launched_db_path",
    "shutdown",
    "system_db_path",
]

log = logging.getLogger(__name__)

#: Pinned DBOS ``application_version``. Bump ONLY on a breaking change of a workflow's step sequence.
ORANGE_WF_VERSION = "orange-wf-1"
#: DBOS application name (recovery also filters on it; never change it).
DBOS_APP_NAME = "orange"
#: The single executor that runs Orange workflows (the local server).
EXECUTOR_ID = "orange-local"
#: SQLite has no LISTEN/NOTIFY: ``recv`` / ``get_event`` poll at this interval.
DEFAULT_POLLING_INTERVAL_S = 0.2
DB_FILENAME = "durable.sqlite"
#: DBOS Cloud / Conductor environment variables that must never configure the local server.
CLOUD_ENV_VARS = (
    "DBOS__CLOUD",
    "DBOS__CONDUCTOR_KEY",
    "DBOS__CONDUCTOR_URL",
    "DBOS__CONDUCTOR_APP_NAME",
    "DBOS__VMID",
    "DBOS__APPVERSION",
    "DBOS__APPID",
    "DBOS__OTLP_TRACES_ENDPOINT",
    "DBOS__OTLP_LOGS_ENDPOINT",
    "DBOS_SYSTEM_DATABASE_URL",
    "DBOS_APP_NAME",
    "DBOS_DOMAIN",
)

_lock = threading.Lock()
_launched_db: Path | None = None


def system_db_path(home: Path) -> Path:
    """``<home>/durable.sqlite`` (ARCHITECTURE.md §3)."""
    return Path(home) / DB_FILENAME


def dbos_config(
    db_path: Path,
    *,
    polling_interval_s: float = DEFAULT_POLLING_INTERVAL_S,
    log_level: str = "WARNING",
) -> DBOSConfig:
    """The DBOS configuration Orange uses (no Conductor key, no OTLP settings: both stay off)."""
    return {
        "name": DBOS_APP_NAME,
        "system_database_url": f"sqlite:///{Path(db_path).absolute()}",
        "application_version": ORANGE_WF_VERSION,
        "executor_id": EXECUTOR_ID,
        "log_level": log_level,
        "notification_listener_polling_interval_sec": polling_interval_s,
    }


def _disable_cloud_mode() -> None:
    """Never run in DBOS Cloud mode (no Conductor, pinned version / executor id, our database)."""
    from dbos._utils import GlobalParams  # the flag is read at import time; reset it explicitly

    dropped = [name for name in CLOUD_ENV_VARS if os.environ.pop(name, None) is not None]
    if dropped:
        log.warning("ignoring DBOS Cloud environment variables: %s", ", ".join(dropped))
    GlobalParams.dbos_cloud = False
    GlobalParams.app_version = ORANGE_WF_VERSION
    GlobalParams.executor_id = EXECUTOR_ID


def _private(path: Path) -> None:
    """Best-effort 0600 on the system database (it stores job parameters and step results)."""
    for candidate in (path, path.with_name(path.name + "-journal"), path.with_name(path.name + "-wal")):
        try:
            if candidate.exists():
                os.chmod(candidate, 0o600)
        except OSError:  # pragma: no cover - exotic filesystems
            log.debug("could not chmod %s", candidate)


def launch(
    home: Path | None = None,
    *,
    db_path: Path | None = None,
    polling_interval_s: float = DEFAULT_POLLING_INTERVAL_S,
    log_level: str = "WARNING",
) -> Path:
    """Configure and launch DBOS once per process; returns the system database path.

    Call it from the event loop that should run the workflows (see the module docstring). The
    workflow functions are imported first so that DBOS can recover pending workflows at launch.
    Launching again with the same database is a no-op; with another database it raises.
    """
    import orange_server.jobs.workflows  # noqa: F401  (registers the @DBOS.workflow functions)

    if db_path is None:
        if home is None:
            from orange_core.paths import orange_home

            home = orange_home()
        db_path = system_db_path(home)
    db_path = Path(db_path).absolute()
    global _launched_db
    with _lock:
        if _launched_db is not None:
            if _launched_db == db_path:
                return db_path
            raise RuntimeError(f"DBOS is already launched with {_launched_db}")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _disable_cloud_mode()  # never connect to DBOS Conductor (plan §5.18)
        DBOS.destroy()  # drop a stale, never-launched instance (no-op when there is none)
        DBOS(config=dbos_config(db_path, polling_interval_s=polling_interval_s, log_level=log_level))
        try:
            DBOS.launch()
        except BaseException:
            DBOS.destroy()
            raise
        _launched_db = db_path
    _private(db_path)
    log.info("durable jobs: DBOS launched (version %s, executor %s)", ORANGE_WF_VERSION, EXECUTOR_ID)
    return db_path


def shutdown() -> None:
    """Stop DBOS (pending workflows stay ``PENDING`` and are recovered by the next launch).

    DBOS installs its own thread pool as the running loop's default executor and shuts that pool
    down in ``destroy()``; afterwards ``asyncio.to_thread`` on the loop would fail ("cannot schedule
    new futures after shutdown"), so a fresh default executor is installed."""
    global _launched_db
    with _lock:
        if _launched_db is None:
            return
        try:
            DBOS.destroy()
        finally:
            _launched_db = None
            _restore_default_executor()


def _restore_default_executor() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.set_default_executor(ThreadPoolExecutor(thread_name_prefix="asyncio"))


def is_launched() -> bool:
    return _launched_db is not None


def launched_db_path() -> Path | None:
    return _launched_db


@contextmanager
def fresh_dbos(db_path: Path, *, polling_interval_s: float = 0.02) -> Iterator[Path]:
    """Test helper: (re)launch DBOS on a fresh SQLite file and shut it down afterwards.

    Use it inside the test's running event loop (async test or fixture) so workflows run on it.
    """
    shutdown()
    launch(db_path=db_path, polling_interval_s=polling_interval_s)
    try:
        yield db_path
    finally:
        shutdown()
