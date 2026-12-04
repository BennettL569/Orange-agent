"""Test helpers for optional components: a fake :class:`~orange_core.components.commands.CommandRunner`
and a :class:`~orange_core.components.ComponentManager` that never runs ``uv`` or ``docker`` and never
downloads anything.

:class:`FakeRunner` records every call and simulates the programs an installation runs:

* ``uv venv`` creates ``<env>/bin/python`` as a link to the test interpreter, ``uv pip sync`` and
  ``uv --version`` succeed;
* the component runner's ``download`` mode writes the files of :attr:`FakeRunner.model_files`;
  ``mineru-kit models download`` writes one small model file;
* the runner's ``selftest`` / ``serve`` modes really run ``orange_component_runner.py`` with the test
  interpreter and ``--backend fake`` (no third-party package, no model);
* ``docker version`` / ``pull`` / ``image inspect`` / ``image rm`` work on an in-memory image set.

:attr:`FakeRunner.exit_codes` makes a step fail (key: the call kind, e.g. ``"uv-sync"``), and
:attr:`FakeRunner.block` makes a ``run`` call of that kind wait until it is killed (cancel tests).
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orange_core.components.commands import ProcessHandle, SubprocessRunner
from orange_core.components.manager import ComponentManager
from orange_core.components.model import ComponentSpec, InstallRecord
from orange_core.config import AppConfig

__all__ = [
    "FAKE_DOCKER",
    "FAKE_UV",
    "Call",
    "FakeRunner",
    "fake_manager",
    "link_fake_env",
    "write_install_record",
]

FAKE_UV = "/fake/bin/uv"
FAKE_DOCKER = "/fake/bin/docker"


@dataclass
class Call:
    kind: str
    argv: list[str]
    env: dict[str, str]
    method: str


class _FakeHandle:
    def __init__(self) -> None:
        self.killed = threading.Event()

    def kill(self) -> None:
        self.killed.set()


@dataclass
class FakeRunner:
    """A :class:`~orange_core.components.commands.CommandRunner` that simulates installs (module
    docstring)."""

    model_files: dict[str, dict[str, bytes]] = field(default_factory=dict)
    """Model name → ``{relative path: bytes}`` the runner's ``download`` mode writes."""
    exit_codes: dict[str, int] = field(default_factory=dict)
    """Call kind → exit code (a failing step)."""
    block: str | None = None
    """A ``run`` call of this kind waits until it is killed (then returns ``-9``)."""
    images: set[str] = field(default_factory=set)
    digest: str = "sha256:" + "ab" * 32
    responses: dict[str, tuple[int, str, str]] = field(default_factory=dict)
    """Call kind → ``(exit code, stdout, stderr)`` of a ``capture`` (e.g. ``"docker-port"``)."""
    calls: list[Call] = field(default_factory=list)
    started: threading.Event = field(default_factory=threading.Event)
    """Set when the blocking call has started."""
    on_call: Callable[[Call], None] | None = None

    # --- classification -----------------------------------------------------------------------
    @staticmethod
    def classify(argv: list[str]) -> str:
        args = list(argv)
        if "-I" in args and any(a.endswith(".py") for a in args):
            mode = args[args.index("-I") + 4] if len(args) > args.index("-I") + 4 else "?"
            return f"runner-{mode}"
        name = Path(args[0]).name
        if name == "uv":
            if args[1:3] == ["pip", "sync"]:
                return "uv-sync"
            if args[1:2] == ["venv"]:
                return "uv-venv"
            if args[1:2] == ["--version"]:
                return "uv-version"
            return "uv"
        if name == "mineru-kit":
            return "mineru-models"
        if name.startswith("python") and "-c" in args:
            return "python-version"
        if name == "docker":
            sub = args[1:3]
            if sub == ["image", "inspect"]:
                return "docker-inspect"
            if sub == ["image", "rm"]:
                return "docker-image-rm"
            return f"docker-{args[1]}" if len(args) > 1 else "docker"
        return name

    def _record(self, kind: str, argv: list[str], env: Mapping[str, str], method: str) -> Call:
        call = Call(kind=kind, argv=list(argv), env=dict(env), method=method)
        self.calls.append(call)
        if self.on_call is not None:
            self.on_call(call)
        return call

    def kinds(self) -> list[str]:
        return [c.kind for c in self.calls]

    def find(self, kind: str) -> Call:
        for call in self.calls:
            if call.kind == kind:
                return call
        raise AssertionError(f"no {kind} call in {self.kinds()}")

    # --- CommandRunner ------------------------------------------------------------------------
    def run(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str],
        log_path: Path,
        timeout: float,
        cwd: Path | None = None,
        on_start: Callable[[ProcessHandle], None] | None = None,
    ) -> int:
        kind = self.classify(argv)
        self._record(kind, argv, env, "run")
        handle = _FakeHandle()
        if on_start is not None:
            on_start(handle)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as log:
            log.write(f"fake {kind}\n")
        if self.block == kind:
            self.started.set()
            handle.killed.wait(30)
            return -9
        if handle.killed.is_set():
            return -9
        if kind in self.exit_codes:
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"fake {kind} failed\n")
            return self.exit_codes[kind]
        if kind == "uv-venv":
            link_fake_env(Path(argv[-1]))
        elif kind == "runner-download":
            spec = json.loads(argv[argv.index("--spec") + 1])
            component_dir = Path(argv[argv.index("--component-dir") + 1])
            target = component_dir / "models" / spec["name"]
            for rel, data in self.model_files.get(spec["name"], {}).items():
                (target / rel).parent.mkdir(parents=True, exist_ok=True)
                (target / rel).write_bytes(data)
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(json.dumps({"ok": True, "source": spec["source"]}) + "\n")
        elif kind == "mineru-models":
            component_dir = Path(argv[0]).parent.parent.parent
            weights = component_dir / "home" / "models" / "layout.bin"
            weights.parent.mkdir(parents=True, exist_ok=True)
            weights.write_bytes(b"\0" * (1024 * 1024 + 7))
            (component_dir / "home" / "models" / "config.json").write_text("{}", encoding="utf-8")
        elif kind == "docker-pull":
            self.images.add(argv[-1])
        return 0

    def capture(
        self,
        argv: list[str],
        *,
        env: Mapping[str, str],
        timeout: float,
        cwd: Path | None = None,
        on_start: Callable[[ProcessHandle], None] | None = None,
    ) -> tuple[int, str, str]:
        kind = self.classify(argv)
        self._record(kind, argv, env, "capture")
        if kind in self.exit_codes:
            return self.exit_codes[kind], "", f"fake {kind} failed"
        if kind in self.responses:
            return self.responses[kind]
        if kind == "uv-version":
            return 0, "uv 0.9.9 (fake)\n", ""
        if kind == "python-version":
            return 0, "3.12.9\n", ""
        if kind.startswith("runner-"):
            real = list(argv)
            real[real.index("-I") - 1] = sys.executable  # the env's interpreter is the test interpreter
            return SubprocessRunner().capture(
                real, env=_runnable_env(env), timeout=timeout, cwd=cwd, on_start=on_start
            )
        if kind == "docker-version":
            return 0, "27.3.1\n", ""
        if kind == "docker-inspect":
            reference = argv[-1]
            if reference not in self.images:
                return 1, "", f"Error: No such image: {reference}"
            repo = reference.split("@", 1)[0].rsplit(":", 1)[0]
            data = {"Id": "sha256:" + "cd" * 32, "RepoDigests": [f"{repo}@{self.digest}"]}
            return 0, json.dumps(data) + "\n", ""
        if kind == "docker-image-rm":
            self.images.discard(argv[-1])
            return 0, "", ""
        return 0, "", ""


def _runnable_env(env: Mapping[str, str]) -> dict[str, str]:
    """The component environment plus what the test interpreter needs to start (``SYSTEMROOT``…)."""
    out = dict(env)
    for key in ("PATH", "SYSTEMROOT"):
        if key in os.environ and key not in out:
            out[key] = os.environ[key]
    return out


def link_fake_env(env_dir: Path) -> Path:
    """``<env_dir>/bin/python`` → the test interpreter (what ``uv venv`` would create)."""
    python = env_dir / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    if not python.exists():
        try:
            python.symlink_to(sys.executable)
        except OSError:  # pragma: no cover - file systems without symlinks
            python.write_text("#!/bin/sh\n", encoding="utf-8")
    return python


def fake_manager(
    home: Path,
    *,
    runner: FakeRunner | None = None,
    definitions: Mapping[str, ComponentSpec] | None = None,
    app_config: Callable[[], AppConfig] | None = None,
    platform: str = "linux-x86_64",
    disk_free: int = 10**12,
    **kwargs: Any,
) -> ComponentManager:
    """A manager on ``home`` that uses :class:`FakeRunner`, the runner's fake backends, no sandbox, a
    fixed platform and plenty of free disk (keyword arguments override)."""
    options: dict[str, Any] = {
        "runner": runner or FakeRunner(),
        "definitions": definitions,
        "app_config": app_config or AppConfig,
        "disk_free": lambda _path: disk_free,
        "backend": "fake",
        "sandbox": False,
        "platform": platform,
        "uv": FAKE_UV,
        "docker": FAKE_DOCKER,
    }
    options.update(kwargs)
    return ComponentManager(home, **options)


def write_install_record(manager: ComponentManager, component_id: str, **updates: Any) -> InstallRecord:
    """Mark ``component_id`` installed without running an installation (a matching fingerprint unless
    ``fingerprint`` is given); uv components get an ``env/bin/python`` linked to the test interpreter."""
    from orange_core.components.locks import fingerprint

    spec = manager.spec(component_id)
    data: dict[str, Any] = {
        "id": spec.id,
        "kind": spec.kind,
        "version": spec.version,
        "fingerprint": fingerprint(spec),
        "installed_at": "2026-12-01T10:00:00Z",
        "orange_version": "0.0.0-test",
    }
    data.update(updates)
    record = InstallRecord(**data)
    path = manager.record_path(component_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    if spec.kind == "uv":
        link_fake_env(manager.component_dir(component_id) / "env")
    return record
