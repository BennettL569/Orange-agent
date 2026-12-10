"""Installing, listing and removing optional components (plan §5.16; ``docs/dev/COMPONENTS.md``).

Layout: ``<ORANGE_HOME>/runtime/components/<id>/``

* ``env/`` — the component's own uv environment (uv components);
* ``models/<name>/`` (Qwen), ``home/`` ``hf/`` ``modelscope/`` (MinerU) — model files; kept when a
  re-installation finds them intact, so a failed or repeated install does not download them again;
* ``cache/`` — caches of the libraries at run time (nothing is written outside the folder);
* ``logs/install.log``, ``logs/worker.log``;
* ``install-state.json`` — while installing, and after a failed / cancelled / interrupted attempt;
* ``component.json`` — the :class:`~orange_core.components.model.InstallRecord`, written atomically
  and **last**: a component is installed exactly when it exists.

Steps (each an argv list in the install environment of :func:`orange_core.components.env.install_env`,
its output appended to ``logs/install.log``):

* uv: ``prepare`` → ``python`` (``uv venv --managed-python --python 3.12``) → ``packages`` (``uv pip sync
  --require-hashes <lock>``) → ``models`` (the runner's ``download`` mode per model, fetching only the
  pinned files; then Orange checks that the model folder holds exactly those files with their pinned
  sha256 — :meth:`ComponentManager._verify_model`; MinerU: ``mineru-kit models download --tier basic``)
  → ``verify`` (the runner's ``selftest``, offline and in the network sandbox) → ``done``;
* docker: ``prepare`` → ``pull`` → ``verify`` (``docker image inspect``) → ``done``.

Installs run in a background thread (one at a time); :meth:`ComponentManager.cancel` kills the running
step's process group. Nothing here runs unless the user asked for an installation.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shlex
import shutil
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from filelock import FileLock, Timeout

from orange_core import __version__ as core_version
from orange_core.clock import format_ts, utcnow
from orange_core.components.commands import CommandRunner, CommandTimeout, ProcessHandle, SubprocessRunner
from orange_core.components.definitions import current_platform, docker_reference, get_definitions
from orange_core.components.docker import OFF_VALUES, DockerProbe, docker_env, image_info
from orange_core.components.env import install_env, network_sandbox_prefix, runtime_env
from orange_core.components.errors import (
    ComponentError,
    DiskSpaceLow,
    DockerUnavailable,
    InstallCancelled,
    InstallFailed,
    InstallInterrupted,
    InstallRunning,
    LicenseNotAccepted,
    ModelHashMismatch,
    NotInstalled,
    UnknownComponent,
    UnsupportedPlatform,
    UvMissing,
)
from orange_core.components.locks import fingerprint, lock_path, lock_sha256, split_pin
from orange_core.components.model import (
    ComponentSpec,
    ComponentView,
    ErrorInfo,
    InstalledImage,
    InstalledModel,
    InstallProgress,
    InstallRecord,
    InstallState,
    LicenseAcceptance,
    ModelArtifact,
    ModelFile,
)
from orange_core.components.worker import WorkerPool, WorkerProcess, default_pool, runner_script
from orange_core.config import AppConfig, load_app_config
from orange_core.mirrors import EffectiveMirrors, effective_mirrors, read_install_record
from orange_core.paths import HomePaths, ensure_private_dir, orange_home
from orange_core.secrets import redact

__all__ = [
    "DEFAULT_HF_ENDPOINT",
    "DEFAULT_MODELSCOPE_ENDPOINT",
    "DEFAULT_PYPI_INDEX",
    "DEFAULT_PYTHON_DOWNLOADS",
    "DOCKER_HUB",
    "LOG_TAIL_LINES",
    "STEP_TIMEOUTS",
    "ComponentManager",
    "component_download_sources",
    "default_manager",
    "set_default_manager",
]

log = logging.getLogger(__name__)

#: Where an install downloads from when no mirror is set (``[mirrors]``, ``orange_core.mirrors``).
DEFAULT_PYPI_INDEX = "https://pypi.org/simple"
DEFAULT_PYTHON_DOWNLOADS = "https://github.com/astral-sh/python-build-standalone"
DEFAULT_HF_ENDPOINT = "https://huggingface.co"
DEFAULT_MODELSCOPE_ENDPOINT = "https://modelscope.cn"
#: Registry of an image reference without a registry host (``grobid/grobid:…`` → Docker Hub).
DOCKER_HUB = "docker.io"


def component_download_sources(spec: ComponentSpec, mirrors: EffectiveMirrors) -> dict[str, str]:
    """Where installing ``spec`` downloads from with these mirrors: ``image`` (a Docker component's
    full reference, registry included), else ``python`` / ``packages`` (uv's Python builds and package
    index) and ``models`` (Hugging Face and / or ModelScope, ``" | "``-separated when either may be
    used). Shown by ``GET /components/{id}`` and the data-flow report (plan §5.18)."""
    if spec.kind == "docker":
        assert spec.docker is not None
        image = docker_reference(spec.docker)
        first = image.split("/", 1)[0]
        has_registry = "/" in image and ("." in first or ":" in first or first == "localhost")
        return {"image": image if has_registry else f"{DOCKER_HUB}/{image}"}
    hf = mirrors.hf_endpoint or DEFAULT_HF_ENDPOINT
    ms = mirrors.modelscope_endpoint or DEFAULT_MODELSCOPE_ENDPOINT
    source = mirrors.model_source or "auto"
    out = {
        "python": mirrors.python_downloads or DEFAULT_PYTHON_DOWNLOADS,
        "packages": mirrors.pypi_index or DEFAULT_PYPI_INDEX,
    }
    if spec.model_download is not None:
        if source == "modelscope":
            out["models"] = ms
        elif source == "huggingface":
            out["models"] = hf
        else:
            out["models"] = f"{hf} | {ms}"
    return out


LOG_TAIL_LINES = 40
#: Seconds per install step (downloads of several GB over a slow line take hours).
STEP_TIMEOUTS: dict[str, float] = {
    "prepare": 120,
    "python": 1800,
    "packages": 4 * 3600,
    "models": 8 * 3600,
    "verify": 1800,
    "pull": 8 * 3600,
}
#: Files at least this big get their sha256 in the install record's model manifest.
_HASH_MIN_BYTES = 1024 * 1024
_MODEL_SOURCE_FILE = ".orange-model.json"


@dataclass
class _Active:
    id: str
    steps: list[str]
    started_at: str
    step: str = "prepare"
    index: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    handle: ProcessHandle | None = None
    thread: threading.Thread | None = None
    file_lock: FileLock | None = None


@dataclass
class _Ctx:
    spec: ComponentSpec
    cdir: Path
    log: Path
    env: dict[str, str]
    mirrors: EffectiveMirrors
    active: _Active
    accept_license: bool
    uv: str | None = None
    docker: str | None = None
    record: dict[str, Any] = field(default_factory=dict)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _tree_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return total


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _last_json_line(text: str) -> dict[str, Any] | None:
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    return None


class ComponentManager:
    """Optional components of one Orange home (module docstring).

    Args:
        home: Orange home (default: ``ORANGE_HOME`` / ``~/.orange`` at call time).
        runner: runs ``uv`` / ``docker`` / the component interpreter (tests pass a fake).
        definitions: component id → spec (default: the built-ins).
        app_config: returns the current app settings (default: read ``config.toml``).
        pool: worker pool (default: the process-wide one).
        which: ``shutil.which`` replacement (tests).
        uv, docker: fixed paths of the tools (tests with a fake runner, whose ``ORANGE_UV`` /
            ``ORANGE_DOCKER`` are ``off``); default: discovered (:meth:`find_uv`, ``find_docker``).
        disk_free: free bytes of the file system holding a path (tests).
        backend: ``real``, or ``fake`` (tests: the runner uses its dependency-free backends).
        sandbox: run workers and the self-test in the OS network sandbox when available.
        platform: ``<sys.platform>-<machine>`` override (tests).
    """

    def __init__(
        self,
        home: Path | None = None,
        *,
        runner: CommandRunner | None = None,
        definitions: Mapping[str, ComponentSpec] | None = None,
        app_config: Callable[[], AppConfig] | None = None,
        pool: WorkerPool | None = None,
        which: Callable[[str], str | None] = shutil.which,
        disk_free: Callable[[Path], int] | None = None,
        backend: Literal["real", "fake"] = "real",
        sandbox: bool = True,
        platform: str | None = None,
        uv: str | None = None,
        docker: str | None = None,
    ) -> None:
        self._home = home
        self.runner: CommandRunner = runner or SubprocessRunner()
        self._definitions = dict(definitions) if definitions is not None else get_definitions()
        self._app_config = app_config
        self.pool = pool or default_pool()
        self._which = which
        self._disk_free = disk_free
        self.backend = backend
        self.sandbox = sandbox
        self._platform = platform
        self._uv = uv
        self.docker_probe = DockerProbe(self.runner, which, docker=docker)
        self._lock = threading.RLock()
        self._active: _Active | None = None
        self._stop_hooks: dict[str, list[Callable[[], None]]] = {}

    # --- paths --------------------------------------------------------------------------------------
    @property
    def home(self) -> Path:
        return self._home if self._home is not None else orange_home(create=False)

    @property
    def root(self) -> Path:
        return HomePaths(self.home).components

    def component_dir(self, component_id: str) -> Path:
        return self.root / component_id

    def record_path(self, component_id: str) -> Path:
        return self.component_dir(component_id) / "component.json"

    def state_path(self, component_id: str) -> Path:
        return self.component_dir(component_id) / "install-state.json"

    def log_path(self, component_id: str) -> Path:
        return self.component_dir(component_id) / "logs" / "install.log"

    def worker_log_path(self, component_id: str) -> Path:
        return self.component_dir(component_id) / "logs" / "worker.log"

    def env_python(self, component_id: str) -> Path:
        return self.component_dir(component_id) / "env" / "bin" / "python"

    # --- definitions and settings -------------------------------------------------------------------
    @property
    def definitions(self) -> dict[str, ComponentSpec]:
        return dict(self._definitions)

    def spec(self, component_id: str) -> ComponentSpec:
        spec = self._definitions.get(component_id)
        if spec is None:
            raise UnknownComponent(
                f"unknown component {component_id!r}",
                details={"component": component_id, "known": ", ".join(self._definitions)},
            )
        return spec

    @property
    def platform(self) -> str:
        return self._platform or current_platform()

    def supported(self, spec: ComponentSpec) -> bool:
        return self.platform in spec.platforms

    def app_config(self) -> AppConfig:
        if self._app_config is not None:
            return self._app_config()
        try:
            return load_app_config(self.home / "config.toml")
        except Exception as exc:  # an unreadable config must not break component listing
            log.warning("cannot read the app settings for components: %s", exc)
            return AppConfig()

    def mirrors(self) -> EffectiveMirrors:
        return effective_mirrors(self.app_config(), read_install_record(self.home))

    def find_uv(self) -> str | None:
        """``ORANGE_UV`` (a path, or ``off``), ``uv`` on ``PATH``, or the uv ``packaging/install.sh``
        placed in ``<home>/runtime/bin``."""
        if self._uv:
            return self._uv
        explicit = (os.environ.get("ORANGE_UV") or "").strip()
        if explicit.lower() in OFF_VALUES:
            return None
        if explicit and Path(explicit).is_file():
            return explicit
        found = self._which("uv")
        if found:
            return found
        local = HomePaths(self.home).runtime / "bin" / "uv"
        return str(local) if local.is_file() else None

    def isolation(self) -> Literal["sandbox", "env_only"]:
        return "sandbox" if self.sandbox and network_sandbox_prefix() else "env_only"

    def add_stop_hook(self, component_id: str, hook: Callable[[], None]) -> None:
        """Run ``hook`` before ``component_id`` is removed or re-installed (GROBID stops its container)."""
        hooks = self._stop_hooks.setdefault(component_id, [])
        if hook not in hooks:
            hooks.append(hook)

    # --- records ------------------------------------------------------------------------------------
    def read_record(self, component_id: str) -> InstallRecord | None:
        path = self.record_path(component_id)
        try:
            return InstallRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("ignoring the unreadable install record %s: %s", path, exc)
            return None

    def read_state(self, component_id: str) -> InstallState | None:
        path = self.state_path(component_id)
        try:
            return InstallState.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("ignoring the unreadable install state %s: %s", path, exc)
            return None

    def is_installed(self, component_id: str) -> bool:
        """Installed (or outdated, which is still usable) and not being rebuilt right now."""
        with self._lock:
            if self._active is not None and self._active.id == component_id:
                return False
        return self.read_record(component_id) is not None

    def is_installing(self, component_id: str) -> bool:
        """Being installed right now, by this process or another Orange process on the same home."""
        with self._lock:
            if self._active is not None and self._active.id == component_id:
                return True
        return self._installing_elsewhere(component_id)

    def require_installed(self, component_id: str, *, model: str | None = None) -> InstallRecord:
        spec = self.spec(component_id)
        record = self.read_record(component_id) if self.is_installed(component_id) else None
        if record is None:
            details: dict[str, Any] = {"component": spec.id}
            if model:
                details["model"] = model
            raise NotInstalled(
                f"the optional component {spec.id} is not installed; install it with: "
                f"orange component install {spec.id}",
                details=details,
            )
        return record

    # --- views --------------------------------------------------------------------------------------
    def list(self) -> list[ComponentView]:
        return [self._view(spec, details=False) for spec in self._definitions.values()]

    def status(self, component_id: str, *, details: bool = True) -> ComponentView:
        return self._view(self.spec(component_id), details=details)

    def _view(self, spec: ComponentSpec, *, details: bool) -> ComponentView:
        cdir = self.component_dir(spec.id)
        with self._lock:
            active = self._active if self._active is not None and self._active.id == spec.id else None
        record = self.read_record(spec.id)
        state_file = self.read_state(spec.id)
        error: ErrorInfo | None = None
        progress: InstallProgress | None = None
        unavailable: str | None = None
        if active is not None:
            state = "installing"
            progress = InstallProgress(
                step=active.step, index=active.index, total=len(active.steps), started_at=active.started_at
            )
        elif record is not None:
            state = "installed" if record.fingerprint == fingerprint(spec) else "outdated"
        elif (
            state_file is not None
            and state_file.state == "installing"
            and self._installing_elsewhere(spec.id)
        ):
            state = "installing"  # another Orange process on this home (a second server) is installing it
            progress = InstallProgress(
                step=state_file.step or "prepare", index=0, total=0, started_at=state_file.started_at
            )
        elif state_file is not None:
            state = "failed"
            if state_file.state == "installing":
                exc = InstallInterrupted(
                    "the installation stopped before it finished",
                    details={"component": spec.id, "step": state_file.step or "prepare"},
                )
                error = ErrorInfo(**exc.to_dict())
            else:
                error = state_file.error
        elif not self.supported(spec):
            state, unavailable = "unavailable", "platform"
        elif spec.kind == "docker" and self.docker_probe.check()[1] is not None:
            state, unavailable = "unavailable", "docker"
        else:
            state = "not_installed"
        show_log = state in ("installing", "failed") or details
        log_file = self.log_path(spec.id)
        return ComponentView(
            id=spec.id,
            kind=spec.kind,
            provides=list(spec.provides),
            version=spec.version,
            state=state,  # type: ignore[arg-type]
            license=spec.license,
            license_url=spec.license_url,
            license_review=spec.license_review,
            homepage=spec.homepage,
            approx_download_mb=spec.approx_download_mb,
            model_ids=list(spec.model_ids),
            requirements=list(spec.requirements),
            image=docker_reference(spec.docker) if spec.docker else None,
            download_sources=self.download_sources(spec) if state != "installed" or details else {},
            path=str(cdir),
            installed_at=record.installed_at if record else None,
            installed_version=record.version if record else None,
            disk_bytes=_tree_bytes(cdir) if details and record is not None and cdir.is_dir() else None,
            isolation=self.isolation() if spec.kind == "uv" else None,
            unavailable_reason=unavailable,
            progress=progress,
            error=error,
            log_path=str(log_file) if log_file.is_file() else None,
            log_tail=self._log_tail(log_file) if show_log else [],
            record=record if details else None,
        )

    def _installing_elsewhere(self, component_id: str) -> bool:
        """Whether another process holds the install lock of ``component_id``."""
        path = self.root / f".{component_id}.lock"
        if not path.exists():
            return False
        probe = FileLock(str(path))
        try:
            probe.acquire(timeout=0)
        except Timeout:
            return True
        except OSError:
            return False
        probe.release()
        return False

    def download_sources(self, spec: ComponentSpec) -> dict[str, str]:
        """Where an installation of ``spec`` downloads from with the current mirror settings."""
        try:
            mirrors = self.mirrors()
        except Exception:  # pragma: no cover - defensive: the view must not fail
            mirrors = EffectiveMirrors()
        return component_download_sources(spec, mirrors)

    @staticmethod
    def _log_tail(path: Path, lines: int = LOG_TAIL_LINES) -> list[str]:
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 64 * 1024))
                data = fh.read()
        except OSError:
            return []
        text = data.decode("utf-8", errors="replace").replace("\r", "\n")
        tail = [line for line in text.splitlines() if line.strip()][-lines:]
        return [redact(line)[:500] for line in tail]

    # --- install ------------------------------------------------------------------------------------
    def steps(self, spec: ComponentSpec) -> list[str]:
        if spec.kind == "docker":
            return ["prepare", "pull", "verify", "done"]
        steps = ["prepare", "python", "packages"]
        if spec.model_download:
            steps.append("models")
        return [*steps, "verify", "done"]

    def install(
        self, component_id: str, *, accept_license: bool = False, background: bool = True
    ) -> ComponentView:
        """Start installing ``component_id`` (typed refusals: see the module's errors)."""
        spec = self.spec(component_id)
        if not self.supported(spec):
            raise UnsupportedPlatform(
                f"{spec.id} has no build for {self.platform}",
                details={"component": spec.id, "platform": self.platform},
            )
        if spec.license_review and not accept_license:
            raise LicenseNotAccepted(
                f"{spec.id} is distributed under {spec.license}; accept the licence to install it",
                details={"component": spec.id, "license": spec.license, "license_url": spec.license_url},
            )
        with self._lock:
            if self._active is not None:
                raise InstallRunning(
                    f"{self._active.id} is being installed; wait until it finishes",
                    details={"component": spec.id, "running": self._active.id},
                )
            uv = docker = None
            if spec.kind == "uv":
                uv = self.find_uv()
                if uv is None:
                    raise UvMissing("uv was not found", details={"component": spec.id})
            else:
                docker, reason = self.docker_probe.check(fresh=True)
                if reason is not None or docker is None:
                    raise DockerUnavailable(
                        "Docker is not available",
                        details={"component": spec.id, "reason": reason or "not_found"},
                    )
            self._check_disk(spec)
            active = _Active(id=spec.id, steps=self.steps(spec), started_at=format_ts(utcnow()))
            cdir = self.component_dir(spec.id)
            ensure_private_dir(self.root)
            # Another Orange process (a second server on the same home) installing the same component.
            file_lock = FileLock(str(self.root / f".{spec.id}.lock"))
            try:
                file_lock.acquire(timeout=0)
            except Timeout as exc:
                raise InstallRunning(
                    f"{spec.id} is being installed by another Orange process",
                    details={"component": spec.id, "running": spec.id},
                ) from exc
            active.file_lock = file_lock
            try:
                cdir.mkdir(parents=True, exist_ok=True)
                mirrors = self.mirrors()
                ctx = _Ctx(
                    spec=spec,
                    cdir=cdir,
                    log=self.log_path(spec.id),
                    env=install_env(spec, cdir, mirrors) if spec.kind == "uv" else docker_env(),
                    mirrors=mirrors,
                    active=active,
                    accept_license=accept_license,
                    uv=uv,
                    docker=docker,
                )
                self._write_state(spec.id, active, "installing")
                self._active = active
                if background:
                    active.thread = threading.Thread(
                        target=self._run_install, args=(ctx,), name=f"orange-install-{spec.id}", daemon=True
                    )
                    active.thread.start()
            except BaseException:
                self._active = None
                file_lock.release()
                raise
        if not background:
            self._run_install(ctx)
        return self.status(spec.id, details=False)

    def wait(self, timeout: float | None = None) -> None:
        """Wait for the running background installation (tests, shutdown)."""
        with self._lock:
            thread = self._active.thread if self._active is not None else None
        if thread is not None:
            thread.join(timeout)

    def cancel(self, component_id: str) -> ComponentView:
        """Cancel the running installation of ``component_id`` (no-op when none runs)."""
        spec = self.spec(component_id)
        with self._lock:
            active = self._active if self._active is not None and self._active.id == spec.id else None
            if active is not None:
                active.cancel.set()
                if active.handle is not None:
                    active.handle.kill()
        if active is not None and active.thread is not None:
            active.thread.join(30)
        return self.status(spec.id, details=False)

    def shutdown(self) -> None:
        """Cancel a running installation (server shutdown)."""
        with self._lock:
            running = self._active.id if self._active is not None else None
        if running is not None:
            self.cancel(running)

    def _check_disk(self, spec: ComponentSpec) -> None:
        needed = int(spec.approx_download_mb * 1.5)
        probe = self.root
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            free = self._disk_free(probe) if self._disk_free else shutil.disk_usage(probe).free
        except OSError:
            return
        free_mb = free // (1024 * 1024)
        if free_mb < needed:
            raise DiskSpaceLow(
                f"{spec.id} needs about {needed} MB of free space, {free_mb} MB are free",
                details={"component": spec.id, "needed_mb": needed, "free_mb": int(free_mb)},
            )

    def _write_state(
        self, component_id: str, active: _Active, state: str, error: ErrorInfo | None = None
    ) -> None:
        now = format_ts(utcnow())
        data = InstallState(
            state=state,  # type: ignore[arg-type]
            step=active.step,
            started_at=active.started_at,
            updated_at=now,
            pid=os.getpid(),
            error=error,
        )
        _atomic_write(self.state_path(component_id), data.model_dump_json(indent=2))

    def _log(self, ctx: _Ctx, text: str) -> None:
        ctx.log.parent.mkdir(parents=True, exist_ok=True)
        with open(ctx.log, "a", encoding="utf-8") as fh:
            fh.write(redact(text).rstrip("\n") + "\n")

    def _run_install(self, ctx: _Ctx) -> None:
        spec, active = ctx.spec, ctx.active
        self._log(ctx, f"=== {format_ts(utcnow())} install {spec.id} {spec.version} (Orange {core_version})")
        try:
            for index, step in enumerate(active.steps):
                if active.cancel.is_set():
                    raise InstallCancelled("cancelled", details={"component": spec.id, "step": step})
                active.step, active.index = step, index
                self._write_state(spec.id, active, "installing")
                self._log(ctx, f"--- step {index + 1}/{len(active.steps)}: {step}")
                getattr(self, f"_step_{step}")(ctx)
            self._log(ctx, f"=== {format_ts(utcnow())} {spec.id} installed")
        except ComponentError as exc:
            self._fail(ctx, exc)
        except Exception as exc:  # anything unexpected is a failed step, never a dead thread
            log.exception("installing %s failed", spec.id)
            self._fail(
                ctx,
                InstallFailed(
                    f"step {active.step} failed: {type(exc).__name__}: {exc}",
                    details={
                        "component": spec.id,
                        "step": active.step,
                        "exit_code": type(exc).__name__,
                        "log": str(ctx.log),
                    },
                ),
            )
        finally:
            with self._lock:
                if self._active is active:
                    self._active = None
            if active.file_lock is not None:
                active.file_lock.release()

    def _fail(self, ctx: _Ctx, exc: ComponentError) -> None:
        if ctx.active.cancel.is_set() and not isinstance(exc, InstallCancelled):
            exc = InstallCancelled("cancelled", details={"component": ctx.spec.id, "step": ctx.active.step})
        self._log(ctx, f"=== {format_ts(utcnow())} {exc.code}: {exc.message}")
        self._write_state(ctx.spec.id, ctx.active, "failed", ErrorInfo(**exc.to_dict()))

    # --- running programs ---------------------------------------------------------------------------
    def _run(
        self,
        ctx: _Ctx,
        argv: list[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> None:
        step = ctx.active.step
        self._log(ctx, "$ " + shlex.join(argv))

        def started(handle: ProcessHandle) -> None:
            ctx.active.handle = handle
            if ctx.active.cancel.is_set():
                handle.kill()

        try:
            code = self.runner.run(
                argv,
                env=env if env is not None else ctx.env,
                log_path=ctx.log,
                timeout=timeout or STEP_TIMEOUTS.get(step, 3600),
                cwd=ctx.cdir,
                on_start=started,
            )
        except CommandTimeout as exc:
            raise InstallFailed(
                f"step {step} timed out",
                details={"component": ctx.spec.id, "step": step, "exit_code": "timeout", "log": str(ctx.log)},
            ) from exc
        except OSError as exc:
            raise InstallFailed(
                f"step {step} could not start {argv[0]}: {exc}",
                details={"component": ctx.spec.id, "step": step, "exit_code": "start", "log": str(ctx.log)},
            ) from exc
        finally:
            ctx.active.handle = None
        if ctx.active.cancel.is_set():
            raise InstallCancelled("cancelled", details={"component": ctx.spec.id, "step": step})
        if code != 0:
            raise InstallFailed(
                f"step {step} failed with exit code {code}",
                details={"component": ctx.spec.id, "step": step, "exit_code": code, "log": str(ctx.log)},
            )

    def _capture(
        self, ctx: _Ctx, argv: list[str], *, env: Mapping[str, str] | None = None, timeout: float = 120
    ) -> tuple[int, str, str]:
        self._log(ctx, "$ " + shlex.join(argv))

        def started(handle: ProcessHandle) -> None:
            ctx.active.handle = handle  # cancel kills a self-test that is loading a model too
            if ctx.active.cancel.is_set():
                handle.kill()

        try:
            code, out, err = self.runner.capture(
                argv, env=env if env is not None else ctx.env, timeout=timeout, cwd=ctx.cdir, on_start=started
            )
        finally:
            ctx.active.handle = None
        for text in (out, err):
            if text.strip():
                self._log(ctx, text)
        if ctx.active.cancel.is_set():
            raise InstallCancelled("cancelled", details={"component": ctx.spec.id, "step": ctx.active.step})
        return code, out, err

    def runner_argv(self, spec: ComponentSpec, mode: str, *extra: str) -> list[str]:
        """``[sandbox] <env python> -I -X utf8 <runner> <mode> …`` for ``spec``."""
        device = self.app_config().components.device
        prefix = network_sandbox_prefix() if self.sandbox and mode != "download" else []
        argv = [
            *prefix,
            str(self.env_python(spec.id)),
            "-I",
            "-X",
            "utf8",
            str(runner_script()),
            mode,
            *spec.runner_args,
            "--component-dir",
            str(self.component_dir(spec.id)),
            "--device",
            device,
            *extra,
        ]
        if self.backend == "fake":
            argv += ["--backend", "fake"]
        return argv

    def runtime_env(self, spec: ComponentSpec) -> dict[str, str]:
        return runtime_env(self.component_dir(spec.id), device=self.app_config().components.device)

    # --- steps --------------------------------------------------------------------------------------
    def _step_prepare(self, ctx: _Ctx) -> None:
        for hook in self._stop_hooks.get(ctx.spec.id, []):
            hook()
        self.pool.stop(self._pool_key(ctx.spec.id))
        self.record_path(ctx.spec.id).unlink(missing_ok=True)
        if ctx.spec.kind == "uv":
            env_dir = ctx.cdir / "env"
            if env_dir.exists():
                self._log(ctx, f"removing the previous environment {env_dir}")
                shutil.rmtree(env_dir, ignore_errors=True)
        for name in ("logs", "cache"):
            (ctx.cdir / name).mkdir(parents=True, exist_ok=True)
        ctx.record["license_accepted"] = (
            LicenseAcceptance(license=ctx.spec.license, at=format_ts(utcnow()))
            if ctx.spec.license_review
            else None
        )

    def _step_python(self, ctx: _Ctx) -> None:
        assert ctx.uv is not None and ctx.spec.python is not None
        # a uv-managed interpreter (shared with Orange's own, from the python mirror): a system Python that a
        # package manager upgrades away would break the environment
        self._run(
            ctx, [ctx.uv, "venv", "--managed-python", "--python", ctx.spec.python, str(ctx.cdir / "env")]
        )
        python = self.env_python(ctx.spec.id)
        code, out, _err = self._capture(
            ctx, [str(python), "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))"]
        )
        ctx.record["python"] = out.strip() if code == 0 else None
        code, out, _err = self._capture(ctx, [ctx.uv, "--version"])
        ctx.record["uv_version"] = out.strip().split()[1] if code == 0 and len(out.split()) > 1 else None

    def _step_packages(self, ctx: _Ctx) -> None:
        assert ctx.uv is not None
        lock = lock_path(ctx.spec)
        if lock is None or not lock.is_file():
            raise InstallFailed(
                f"the lock file of {ctx.spec.id} is missing",
                details={
                    "component": ctx.spec.id,
                    "step": "packages",
                    "exit_code": "lock_missing",
                    "log": str(ctx.log),
                },
            )
        python = str(self.env_python(ctx.spec.id))
        self._run(ctx, [ctx.uv, "pip", "sync", "--python", python, "--require-hashes", str(lock)])
        ctx.record["lock_sha256"] = lock_sha256(ctx.spec)
        ctx.record["packages"] = dict(split_pin(r) for r in ctx.spec.requirements)
        mirrors = {k: v for k, v, _src in ctx.mirrors.items() if k in ("pypi_index", "python_downloads")}
        ctx.record.setdefault("mirrors", {}).update(mirrors)

    def _model_sources(self, ctx: _Ctx, artifact: ModelArtifact) -> list[str]:
        preferred = ctx.mirrors.model_source or "auto"
        order = ["modelscope"] if preferred == "modelscope" else ["huggingface"]
        if preferred == "auto":
            order.append("modelscope")
        return [s for s in order if getattr(artifact, s) is not None]

    @staticmethod
    def _model_files(mdir: Path) -> list[str]:
        """The files of a model folder the loaders could read: everything but hidden paths (``.cache/`` of
        huggingface_hub, ModelScope's ``.msc`` / ``.mdl`` / ``.mv`` / ``._____temp``, Orange's own
        marker), relative POSIX paths."""
        out: list[str] = []
        if not mdir.is_dir():
            return out
        for path in sorted(mdir.rglob("*")):
            rel = path.relative_to(mdir)
            if any(part.startswith(".") for part in rel.parts) or not (path.is_file() or path.is_symlink()):
                continue
            out.append(rel.as_posix())
        return out

    def _model_problem(self, mdir: Path, artifact: ModelArtifact) -> tuple[str, str, str] | None:
        """The first file that breaks the pins — ``(file, expected, got)`` with ``got`` ``"missing"`` or
        ``"unexpected"`` for a missing or an extra file — or ``None`` when the folder holds exactly the
        pinned files with their pinned sha256."""
        for rel, expected in artifact.verify_sha256.items():
            path = mdir / rel
            if path.is_symlink() or not path.is_file():
                return rel, expected, "missing"
            got = _sha256(path)
            if got != expected:
                return rel, expected, got
        for rel in self._model_files(mdir):
            if rel not in artifact.verify_sha256:
                return rel, "-", "unexpected"
        return None

    def _verify_model(self, mdir: Path, artifact: ModelArtifact) -> dict[str, str] | None:
        """sha256 of the pinned files when the folder holds exactly them, all matching; else ``None``."""
        if self._model_problem(mdir, artifact) is not None:
            return None
        return dict(artifact.verify_sha256)

    def _remove_unpinned(self, ctx: _Ctx, mdir: Path, artifact: ModelArtifact) -> None:
        """Delete files an earlier download left that are not pinned (before downloading again)."""
        for rel in self._model_files(mdir):
            if rel not in artifact.verify_sha256:
                self._log(ctx, f"{artifact.name}: removing the unpinned file {rel}")
                (mdir / rel).unlink(missing_ok=True)

    def _step_models(self, ctx: _Ctx) -> None:
        if ctx.spec.model_download == "mineru":
            self._mineru_models(ctx)
        else:
            ctx.record["models"] = [self._hub_model(ctx, a) for a in ctx.spec.models]
        keys = ("hf_endpoint", "modelscope_endpoint", "model_source")
        ctx.record.setdefault("mirrors", {}).update({k: v for k, v, _s in ctx.mirrors.items() if k in keys})

    def _hub_model(self, ctx: _Ctx, artifact: ModelArtifact) -> InstalledModel:
        mdir = ctx.cdir / "models" / artifact.name
        marker = mdir / _MODEL_SOURCE_FILE
        hashes = self._verify_model(mdir, artifact) if mdir.is_dir() else None
        if hashes is not None and marker.is_file():
            self._log(ctx, f"{artifact.name}: already downloaded and intact")
            try:
                previous = json.loads(marker.read_text(encoding="utf-8"))
                source, revision = previous["source"], previous["revision"]
            except (OSError, ValueError, KeyError):
                source, revision = (
                    "huggingface",
                    artifact.huggingface.revision if artifact.huggingface else None,
                )
            return self._installed_model(artifact, mdir, source, revision, hashes)
        last: ComponentError | None = None
        for source in self._model_sources(ctx, artifact):
            ref = getattr(artifact, source)
            self._remove_unpinned(ctx, mdir, artifact)
            spec_json = json.dumps(
                {
                    "name": artifact.name,
                    "source": source,
                    "repo": ref.repo,
                    "revision": ref.revision,
                    "files": sorted(artifact.verify_sha256),
                }
            )
            try:
                self._run(ctx, self.runner_argv(ctx.spec, "download", "--spec", spec_json))
            except InstallCancelled:
                raise
            except ComponentError as exc:
                self._log(ctx, f"{artifact.name}: download from {source} failed ({exc.message})")
                last = exc
                continue
            bad = self._model_problem(mdir, artifact)
            if bad is not None:
                what = "is not a pinned file" if bad[2] == "unexpected" else "does not match its pinned sha256"
                last = ModelHashMismatch(
                    f"{artifact.name}: {bad[0]} {what}",
                    details={"component": ctx.spec.id, "file": bad[0], "expected": bad[1], "got": bad[2]},
                )
                self._log(ctx, f"{artifact.name}: {last.message} (from {source})")
                continue
            hashes = dict(artifact.verify_sha256)
            marker.write_text(json.dumps({"source": source, "revision": ref.revision}), encoding="utf-8")
            return self._installed_model(artifact, mdir, source, ref.revision, hashes)
        assert last is not None
        raise last

    def _installed_model(
        self, artifact: ModelArtifact, mdir: Path, source: str, revision: str | None, hashes: dict[str, str]
    ) -> InstalledModel:
        files: dict[str, ModelFile] = {}
        for rel in self._model_files(mdir):
            files[rel] = ModelFile(size=(mdir / rel).stat().st_size, sha256=hashes.get(rel))
        return InstalledModel(name=artifact.name, source=source, revision=revision, files=files)  # type: ignore[arg-type]

    def _mineru_models(self, ctx: _Ctx) -> None:
        tool = ctx.cdir / "env" / "bin" / "mineru-kit"
        self._run(ctx, [str(tool), "models", "download", "--tier", "basic"])
        files: dict[str, ModelFile] = {}
        for folder in ("home", "hf", "modelscope"):
            base = ctx.cdir / folder
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                size = path.stat().st_size
                rel = path.relative_to(ctx.cdir).as_posix()
                files[rel] = ModelFile(size=size, sha256=_sha256(path) if size >= _HASH_MIN_BYTES else None)
        ctx.record["models"] = [InstalledModel(name="mineru-basic", source="mineru", files=files)]

    def _step_verify(self, ctx: _Ctx) -> None:
        if ctx.spec.kind == "docker":
            assert ctx.docker is not None and ctx.spec.docker is not None
            reference = docker_reference(ctx.spec.docker)
            info = image_info(self.runner, ctx.docker, reference)
            if info is None:
                raise InstallFailed(
                    f"{reference} is not present after the pull",
                    details={
                        "component": ctx.spec.id,
                        "step": "verify",
                        "exit_code": "missing_image",
                        "log": str(ctx.log),
                    },
                )
            ctx.record["docker"] = InstalledImage(
                image=reference,
                digest=info.digests[0].split("@", 1)[-1] if info.digests else None,
                id=info.id,
            )
            return
        result = self._selftest(
            ctx.spec, capture=lambda argv, env, timeout: self._capture(ctx, argv, env=env, timeout=timeout)
        )
        if not result.get("ok"):
            error = result.get("error") or {}
            raise InstallFailed(
                f"the self-test of {ctx.spec.id} failed: {error.get('type')}: {error.get('message')}",
                details={
                    "component": ctx.spec.id,
                    "step": "verify",
                    "exit_code": str(error.get("type") or "selftest"),
                    "log": str(ctx.log),
                },
            )
        if ctx.spec.dimensions is not None and result.get("dimensions") != ctx.spec.dimensions:
            raise InstallFailed(
                f"{ctx.spec.id} returned {result.get('dimensions')} dimensions, expected {ctx.spec.dimensions}",
                details={
                    "component": ctx.spec.id,
                    "step": "verify",
                    "exit_code": "dimensions",
                    "log": str(ctx.log),
                },
            )

    def _selftest(
        self,
        spec: ComponentSpec,
        *,
        capture: Callable[[list[str], Mapping[str, str], float], tuple[int, str, str]],
    ) -> dict[str, Any]:
        code, out, err = capture(
            self.runner_argv(spec, "selftest"), self.runtime_env(spec), STEP_TIMEOUTS["verify"]
        )
        result = _last_json_line(out)
        if result is None:
            tail = [line for line in err.strip().splitlines() if line.strip()][-1:] or [f"exit code {code}"]
            return {"ok": False, "error": {"type": "selftest", "message": redact(tail[0])[:500]}}
        if code != 0 and result.get("ok"):
            result = {"ok": False, "error": {"type": "selftest", "message": f"exit code {code}"}}
        return result

    def _step_pull(self, ctx: _Ctx) -> None:
        assert ctx.docker is not None and ctx.spec.docker is not None
        self._run(ctx, [ctx.docker, "pull", docker_reference(ctx.spec.docker)])

    def _step_done(self, ctx: _Ctx) -> None:
        spec = ctx.spec
        record = InstallRecord(
            id=spec.id,
            kind=spec.kind,
            version=spec.version,
            fingerprint=fingerprint(spec),
            installed_at=format_ts(utcnow()),
            orange_version=core_version,
            **ctx.record,
        )
        _atomic_write(self.record_path(spec.id), record.model_dump_json(indent=2))
        self.state_path(spec.id).unlink(missing_ok=True)

    # --- remove / check -----------------------------------------------------------------------------
    def remove(self, component_id: str) -> None:
        """Delete ``component_id`` (idempotent). Refused (:class:`InstallRunning`) while it is being installed
        — by this process or by another Orange process on the same home: the component's install lock is
        held for the whole removal, so no installation can start meanwhile either."""
        spec = self.spec(component_id)
        with self._lock:
            if self._active is not None and self._active.id == spec.id:
                raise InstallRunning(
                    f"{spec.id} is being installed", details={"component": spec.id, "running": spec.id}
                )
        ensure_private_dir(self.root)
        file_lock = FileLock(str(self.root / f".{spec.id}.lock"))
        try:
            file_lock.acquire(timeout=0)
        except Timeout as exc:
            raise InstallRunning(
                f"{spec.id} is being installed by another Orange process",
                details={"component": spec.id, "running": spec.id},
            ) from exc
        try:
            self._remove_locked(spec)
        finally:
            file_lock.release()

    def _remove_locked(self, spec: ComponentSpec) -> None:
        for hook in self._stop_hooks.get(spec.id, []):
            hook()
        self.pool.stop(self._pool_key(spec.id))
        record = self.read_record(spec.id)
        if spec.kind == "docker" and record is not None and spec.docker is not None:
            docker, reason = self.docker_probe.check(fresh=True)
            if docker is not None and reason is None:
                reference = record.docker.image if record.docker else docker_reference(spec.docker)
                code, _out, err = self.runner.capture(
                    [docker, "image", "rm", reference], env=docker_env(), timeout=300
                )
                if code != 0:
                    log.info("docker image rm %s: %s", reference, err.strip()[:300])
        cdir = self.component_dir(spec.id)
        if cdir.exists():
            shutil.rmtree(cdir, onerror=_force_remove)

    def check(self, component_id: str) -> dict[str, Any]:
        """Is the installed component usable? Runs the self-test (uv) or inspects the image (docker)."""
        spec = self.spec(component_id)
        record = self.require_installed(spec.id)
        if spec.kind == "uv":
            result = self._selftest(
                spec,
                capture=lambda argv, env, timeout: self.runner.capture(argv, env=env, timeout=timeout),
            )
            return {"ok": bool(result.get("ok")), "component": spec.id, "details": result}
        docker, reason = self.docker_probe.check(fresh=True)
        if docker is None or reason is not None:
            return {"ok": False, "component": spec.id, "details": {"reason": reason or "not_found"}}
        reference = record.docker.image if record.docker else docker_reference(spec.docker)  # type: ignore[arg-type]
        info = image_info(self.runner, docker, reference)
        if info is None:
            return {
                "ok": False,
                "component": spec.id,
                "details": {"reason": "missing_image", "image": reference},
            }
        details: dict[str, Any] = {"image": reference, "id": info.id}
        if spec.id == "grobid":
            from orange_core.components.grobid import service_for

            try:
                details["service"] = service_for(self).probe()
            except ComponentError as exc:
                return {"ok": False, "component": spec.id, "details": {**details, **exc.to_dict()}}
        return {"ok": True, "component": spec.id, "details": details}

    # --- workers ------------------------------------------------------------------------------------
    def _pool_key(self, component_id: str) -> str:
        return f"{self.home}::{component_id}"

    def worker(self, component_id: str, *, model: str | None = None) -> WorkerProcess:
        """The (shared, lazily started) worker of an installed uv component."""
        spec = self.spec(component_id)
        self.require_installed(spec.id, model=model)
        self.pool.idle_s = float(self.app_config().components.worker_idle_s)

        def factory() -> WorkerProcess:
            return WorkerProcess(
                spec.id,
                self.runner_argv(spec, "serve"),
                self.runtime_env(spec),
                self.worker_log_path(spec.id),
            )

        return self.pool.get(self._pool_key(spec.id), factory)


def _force_remove(func: Callable[..., Any], path: str, _exc: Any) -> None:
    try:
        os.chmod(path, 0o700)
        func(path)
    except OSError:
        pass


_DEFAULT: ComponentManager | None = None
_DEFAULT_LOCK = threading.Lock()


def default_manager() -> ComponentManager:
    """The process-wide manager of the current Orange home (the server installs its own with
    :func:`set_default_manager`)."""
    global _DEFAULT
    with _DEFAULT_LOCK:
        home = orange_home(create=False)
        if _DEFAULT is None or _DEFAULT.home != home:
            _DEFAULT = ComponentManager(home)
        return _DEFAULT


def set_default_manager(manager: ComponentManager | None) -> None:
    global _DEFAULT
    with _DEFAULT_LOCK:
        _DEFAULT = manager
