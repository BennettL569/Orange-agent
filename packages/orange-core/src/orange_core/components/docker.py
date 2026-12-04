"""Docker helpers of the image components (GROBID, TeX Live), on top of a :class:`CommandRunner`.

Orange only pulls an image when the user installs the component, and only runs the images it defines.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from orange_core.components.commands import CommandRunner

__all__ = ["OFF_VALUES", "DockerProbe", "ImageInfo", "docker_env", "find_docker", "image_info"]

_KEEP = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)


def docker_env() -> dict[str, str]:
    """Environment of ``docker`` commands: the variables the Docker CLI needs to find its daemon."""
    return {key: os.environ[key] for key in _KEEP if key in os.environ}


#: ``ORANGE_DOCKER`` / ``ORANGE_UV`` values that switch the tool off (the test suite sets ``off``).
OFF_VALUES = frozenset({"off", "0", "false", "none", "no"})


def find_docker(which: Callable[[str], str | None] = shutil.which) -> str | None:
    """The ``docker`` CLI: ``ORANGE_DOCKER`` (a path, or ``off``), ``PATH``, then the usual install
    places."""
    explicit = (os.environ.get("ORANGE_DOCKER") or "").strip()
    if explicit.lower() in OFF_VALUES:
        return None
    if explicit and os.path.isfile(explicit):
        return explicit
    found = which("docker")
    if found:
        return found
    for candidate in (
        "/usr/local/bin/docker",
        "/opt/homebrew/bin/docker",
        "/usr/bin/docker",
        "/Applications/Docker.app/Contents/Resources/bin/docker",
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


@dataclass(frozen=True)
class ImageInfo:
    id: str | None
    digests: tuple[str, ...]


def image_info(runner: CommandRunner, docker: str, reference: str) -> ImageInfo | None:
    """``docker image inspect`` of ``reference`` (``None``: not present)."""
    code, out, _err = runner.capture(
        [docker, "image", "inspect", "--format", "{{json .}}", reference], env=docker_env(), timeout=30
    )
    if code != 0:
        return None
    try:
        data = json.loads(out.strip().splitlines()[0]) if out.strip() else {}
    except (ValueError, IndexError):
        return ImageInfo(id=None, digests=())
    digests = tuple(str(d) for d in (data.get("RepoDigests") or []))
    return ImageInfo(id=data.get("Id"), digests=digests)


class DockerProbe:
    """Whether Docker answers, cached for ``ttl`` seconds (``docker version`` can take a while when the
    daemon is down)."""

    def __init__(
        self,
        runner: CommandRunner,
        which: Callable[[str], str | None] = shutil.which,
        ttl: float = 30.0,
        *,
        docker: str | None = None,
    ):
        self._runner = runner
        self._which = which
        self._ttl = ttl
        self._docker = docker
        """A fixed ``docker`` path (tests with a fake runner), else :func:`find_docker`."""
        self._lock = threading.Lock()
        self._cached: tuple[float, str | None, str | None] | None = None

    def check(self, *, fresh: bool = False) -> tuple[str | None, str | None]:
        """``(docker path, None)`` when the daemon answers, else ``(path or None, reason)`` with reason
        ``not_found`` or ``daemon``."""
        with self._lock:
            now = time.monotonic()
            if not fresh and self._cached is not None and now - self._cached[0] < self._ttl:
                return self._cached[1], self._cached[2]
            docker = self._docker or find_docker(self._which)
            if docker is None:
                result: tuple[str | None, str | None] = (None, "not_found")
            else:
                code, out, _err = self._runner.capture(
                    [docker, "version", "--format", "{{.Server.Version}}"], env=docker_env(), timeout=15
                )
                result = (docker, None) if code == 0 and out.strip() else (docker, "daemon")
            self._cached = (now, *result)
            return result
