"""``ssh`` — a server reached with the system ``ssh`` (connection check only in this release).

:meth:`SshBackend.check` runs::

    ssh -o BatchMode=yes -o ConnectTimeout=<n> [-p <port>] [-i <identity_file> -o IdentitiesOnly=yes]
        [-o ProxyCommand=<jump hops>] [-l <user>] -- <host> sh -s

as an ``argv`` list (never a shell string), with a clean environment (``SSH_AUTH_SOCK`` passes so
the user's agent works) and the fixed probe script :data:`~orange_core.compute.probe.PROBE_SCRIPT`
on stdin. It reports OS, architecture, ``python3`` version, CPU count, memory and NVIDIA GPUs.

Jump hosts: ``ssh -J`` would start the hop's ``ssh`` with only ``-F`` / ``-v`` / ``-W`` (checked with
OpenSSH 10.5), i.e. without ``BatchMode`` and ``ConnectTimeout``. Orange therefore builds the hops
itself as a ``ProxyCommand`` chain (:func:`proxy_command`): every hop gets ``BatchMode=yes`` and
``ConnectTimeout=<n>``. ProxyCommand runs through ``/bin/sh -c`` (``SHELL`` is set to ``/bin/sh``),
so every value in it is ``shlex``-quoted and ``%`` is escaped for each level of nesting; the values
were validated by :mod:`orange_core.hosts` before (no shell metacharacters).

Security rules:

* every user-supplied value was validated by :mod:`orange_core.hosts` (no leading ``-``, no
  whitespace, control characters or shell metacharacters) and ``--`` ends the options before the
  host;
* ``BatchMode=yes`` on the connection and on every jump hop, and (POSIX) the process runs in a new
  session without a controlling terminal: ssh cannot prompt, so a missing key fails instead of
  hanging;
* host keys are checked as the user configured them: Orange never passes
  ``StrictHostKeyChecking=no`` and never edits ``known_hosts``. An unknown host key is reported
  with the hint to connect once by hand (``ssh user@host``) and compare the fingerprint;
* no password and no private key is ever stored; ``identity_file`` is only a path (used for the
  server itself; jump hops use the agent / ``~/.ssh/config``, as with ``ssh -J``).

The whole check is bounded by :func:`check_time_limit` (``ConnectTimeout`` per connection plus
:data:`PROBE_GRACE_S`); at most :data:`MAX_CHECK_SECONDS`.

Failures map to distinct error codes (``compute.ssh_host_key_unknown``, ``…_host_key_changed``,
``…_auth_failed``, ``…_timeout``, ``…_dns_failed``, ``…_connection_refused``, ``…_unreachable``,
``…_identity_missing``, ``…_not_installed``, ``…_probe_failed``, ``…_failed``) reported in the
:class:`~orange_core.compute.backend.CheckReport`; :meth:`check` does not raise for them.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.compute._proc import ProcResult, run_argv
from orange_core.compute.backend import BackendCapabilities, BackendInfo, CheckReport, DescriptorBackend
from orange_core.compute.errors import (
    InvalidBackendConfig,
    SshAuthFailed,
    SshConnectionRefused,
    SshDnsFailed,
    SshError,
    SshFailed,
    SshHostKeyChanged,
    SshHostKeyUnknown,
    SshIdentityMissing,
    SshNotInstalled,
    SshProbeFailed,
    SshTimeout,
    SshUnreachable,
)
from orange_core.compute.probe import PROBE_SCRIPT, clean_text, parse_probe
from orange_core.hosts import (
    MAX_JUMPS,
    HostValueError,
    parse_jump_hosts,
    validate_identity_file,
    validate_jump_host,
    validate_ssh_host,
    validate_ssh_user,
)

if TYPE_CHECKING:
    from orange_core.config import ComputeBackendConfig

__all__ = [
    "MAX_CHECK_SECONDS",
    "MAX_CONNECT_TIMEOUT_S",
    "SshBackend",
    "build_ssh_argv",
    "check_time_limit",
    "classify_ssh_failure",
    "display_target",
    "manual_command",
    "proxy_command",
]

log = logging.getLogger(__name__)

Runner = Callable[[list[str], float, str], ProcResult]

#: Seconds the probe may take after the connection is up.
PROBE_GRACE_S = 20.0
#: Upper bound of ``connect_timeout_s`` (``[compute.backends.<id>]``).
MAX_CONNECT_TIMEOUT_S = 120
#: Longest a check can take: every connection (server + jump hops) at the largest timeout, plus
#: the probe. Clients waiting for ``POST /compute/backends/{id}/test`` wait at least this long.
MAX_CHECK_SECONDS = MAX_CONNECT_TIMEOUT_S * (1 + MAX_JUMPS) + PROBE_GRACE_S


def _hop_count(jump_host: str | None) -> int:
    if not jump_host:
        return 0
    try:
        return len(parse_jump_hosts(jump_host))
    except HostValueError:
        return 0


def check_time_limit(connect_timeout_s: int, jump_host: str | None = None) -> float:
    """Seconds :meth:`SshBackend.check` lets ``ssh`` run: one ``ConnectTimeout`` per connection
    (the server and each jump hop) plus :data:`PROBE_GRACE_S`."""
    timeout = max(1, min(int(connect_timeout_s), MAX_CONNECT_TIMEOUT_S))
    return float(timeout * (1 + _hop_count(jump_host))) + PROBE_GRACE_S

_PATTERNS: list[tuple[type[SshError], tuple[str, ...]]] = [
    (SshHostKeyChanged, ("remote host identification has changed", "host key for", "offending")),
    (
        SshHostKeyUnknown,
        (
            "host key verification failed",
            "no matching host key",
            "no ed25519 host key is known",
            "no ecdsa host key is known",
            "no rsa host key is known",
            "authenticity of host",
        ),
    ),
    (
        SshDnsFailed,
        (
            "could not resolve hostname",
            "name or service not known",
            "nodename nor servname",
            "temporary failure in name resolution",
            "no address associated with hostname",
        ),
    ),
    (SshConnectionRefused, ("connection refused",)),
    (SshUnreachable, ("no route to host", "network is unreachable", "host is down")),
    (
        SshTimeout,
        ("connection timed out", "operation timed out", "timed out during banner exchange", "timed out"),
    ),
    (
        SshAuthFailed,
        (
            "permission denied",
            "too many authentication failures",
            "no supported authentication methods",
            "authentication failed",
        ),
    ),
]


def _validated(value: str | None, check: Callable[[str], str], field: str) -> str | None:
    if value is None or value == "":
        return None
    try:
        return check(value)
    except HostValueError as exc:
        raise InvalidBackendConfig(str(exc), details={"field": field, "reason": exc.reason}) from None


def manual_command(
    host: str,
    user: str | None = None,
    port: int | None = None,
    identity_file: str | None = None,
    jump_host: str | None = None,
) -> str:
    """The ``ssh`` command a user types to connect by hand (shown in hints, e.g. to accept a host key)."""
    parts = ["ssh"]
    if port:
        parts += ["-p", str(port)]
    if identity_file:
        parts += ["-i", identity_file]
    if jump_host:
        parts += ["-J", jump_host]
    parts.append(f"{user}@{host}" if user else host)
    return shlex.join(parts)


def display_target(host: str, user: str | None, port: int | None) -> str:
    """``user@host:port`` for messages (IPv6 hosts in brackets when a port is shown)."""
    shown = f"[{host}]" if ":" in host and port else host
    target = f"{user}@{shown}" if user else shown
    return f"{target}:{port}" if port else target


def _pct(text: str) -> str:
    """Escape ``%`` for one round of ssh token expansion (``%h`` / ``%p`` stay tokens elsewhere)."""
    return text.replace("%", "%%")


def proxy_command(ssh: str, hops: list[tuple[str | None, str, int | None]], connect_timeout: int) -> str:
    """``ProxyCommand`` value that reaches the next host through ``hops`` (``ssh -J`` order: the
    first hop is connected to first). Each hop is ``ssh -o BatchMode=yes -o ConnectTimeout=<n>
    [-o ProxyCommand=<earlier hops>] [-p port] [-l user] -W [%h]:%p -- <hop>``.

    The string is run by ``/bin/sh -c`` and token-expanded by the ``ssh`` that uses it: values are
    ``shlex``-quoted, literal ``%`` is written ``%%``, and a nested command is escaped once more so
    its ``%h`` / ``%p`` survive until the ``ssh`` it belongs to expands them.
    """
    if not hops:
        raise ValueError("no jump hops")
    *before, (user, host, port) = hops
    argv = [_pct(ssh), "-o", "BatchMode=yes", "-o", f"ConnectTimeout={int(connect_timeout)}"]
    if before:
        argv += ["-o", "ProxyCommand=" + _pct(proxy_command(ssh, before, connect_timeout))]
    if port is not None:
        argv += ["-p", str(int(port))]
    if user:
        argv += ["-l", _pct(user)]
    argv += ["-W", "[%h]:%p", "--", _pct(host)]
    return shlex.join(argv)


def build_ssh_argv(
    ssh: str,
    *,
    host: str,
    user: str | None = None,
    port: int | None = None,
    identity_file: str | None = None,
    jump_host: str | None = None,
    connect_timeout: int = 10,
    remote_command: list[str] | None = None,
) -> list[str]:
    """The ``ssh`` argv for a connection check. Every value is validated again here."""
    host = _validated(host, validate_ssh_host, "host") or ""
    if not host:
        raise InvalidBackendConfig(
            "an ssh backend needs a host", details={"field": "host", "reason": "empty"}
        )
    user = _validated(user, validate_ssh_user, "user")
    jump_host = _validated(jump_host, validate_jump_host, "jump_host")
    identity_file = _validated(identity_file, validate_identity_file, "identity_file")
    if port is not None and not 1 <= int(port) <= 65535:
        raise InvalidBackendConfig(
            "the port must be 1-65535", details={"field": "port", "reason": "invalid_port"}
        )
    timeout = max(1, min(int(connect_timeout), MAX_CONNECT_TIMEOUT_S))
    argv = [ssh, "-o", "BatchMode=yes", "-o", f"ConnectTimeout={timeout}"]
    if port is not None:
        argv += ["-p", str(int(port))]
    if identity_file:
        argv += ["-i", str(Path(identity_file).expanduser()), "-o", "IdentitiesOnly=yes"]
    if jump_host:
        # not ``-J``: OpenSSH starts the hop without BatchMode / ConnectTimeout (module docstring)
        argv += ["-o", "ProxyCommand=" + proxy_command(ssh, parse_jump_hosts(jump_host), timeout)]
    if user:
        argv += ["-l", user]
    argv += ["--", host]
    argv += remote_command if remote_command is not None else ["sh", "-s"]
    return argv


def _tail(stderr: str, lines: int = 6) -> str:
    kept = [clean_text(line, 300) for line in stderr.splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


def classify_ssh_failure(stderr: str) -> type[SshError]:
    """The error class for ssh's stderr (first matching rule wins; unknown → :class:`SshFailed`)."""
    text = stderr.lower()
    for cls, needles in _PATTERNS:
        if any(n in text for n in needles):
            return cls
    return SshFailed


class SshBackend(DescriptorBackend):
    """A server reached over SSH (see the module docstring)."""

    kind = "ssh"

    def __init__(
        self,
        backend_id: str,
        config: ComputeBackendConfig,
        *,
        runner: Runner | None = None,
        ssh_executable: str | None = None,
    ) -> None:
        if not config.host:
            raise InvalidBackendConfig(
                "an ssh backend needs a host",
                details={"field": "host", "reason": "empty", "backend": backend_id},
            )
        self.id = backend_id
        self.config = config
        self._runner = runner
        self._ssh = ssh_executable

    # --- description ----------------------------------------------------------------------------
    @property
    def host(self) -> str:
        return self.config.host or ""

    def describe(self) -> BackendInfo:
        return BackendInfo(
            id=self.id,
            kind=self.kind,
            label=self.config.label,
            host=self.host,
            execution="planned",
            capabilities=BackendCapabilities(execute=False, remote=True),
        )

    # --- check ----------------------------------------------------------------------------------
    def _run(self, argv: list[str], timeout: float) -> ProcResult:
        if self._runner is not None:
            return self._runner(argv, timeout, PROBE_SCRIPT)
        # ProxyCommand (jump hops) runs through $SHELL -c: make it the POSIX shell the quoting is for
        extra = {"SHELL": "/bin/sh"} if os.name == "posix" else None
        return run_argv(argv, timeout=timeout, input_text=PROBE_SCRIPT, extra_env=extra)

    def _failure(self, error: SshError, started: float | None, **extra: Any) -> CheckReport:
        return CheckReport(
            backend_id=self.id,
            kind=self.kind,
            ok=False,
            reachable=False,
            latency_ms=None if started is None else round((time.perf_counter() - started) * 1000),
            code=error.code,
            message=error.message,
            details={**error.details, **extra},
        )

    def check(self) -> CheckReport:
        cfg = self.config
        base = {
            "backend": self.id,
            "host": self.host,
            "target": display_target(self.host, cfg.user, cfg.port),
            "ssh_command": manual_command(self.host, cfg.user, cfg.port, cfg.identity_file, cfg.jump_host),
        }
        ssh = self._ssh or shutil.which("ssh")
        if not ssh:
            return self._failure(SshNotInstalled("the ssh program was not found", details=base), None)
        if cfg.identity_file and not Path(cfg.identity_file).expanduser().is_file():
            return self._failure(
                SshIdentityMissing(
                    f"the key file {cfg.identity_file} does not exist",
                    details={**base, "identity_file": cfg.identity_file},
                ),
                None,
            )
        try:
            argv = build_ssh_argv(
                ssh,
                host=self.host,
                user=cfg.user,
                port=cfg.port,
                identity_file=cfg.identity_file,
                jump_host=cfg.jump_host,
                connect_timeout=cfg.connect_timeout_s,
            )
        except InvalidBackendConfig as exc:
            return CheckReport(
                backend_id=self.id,
                kind=self.kind,
                ok=False,
                reachable=False,
                code=exc.code,
                message=exc.message,
                details={**base, **exc.details},
            )
        started = time.perf_counter()
        timeout = check_time_limit(cfg.connect_timeout_s, cfg.jump_host)
        try:
            result = self._run(argv, timeout)
        except OSError as exc:
            log.info("compute %s: could not start ssh: %s", self.id, exc)
            return self._failure(SshNotInstalled(f"ssh could not be started: {exc}", details=base), None)
        if result.timed_out:
            return self._failure(SshTimeout("the server did not answer in time", details=base), started)
        latency = round((time.perf_counter() - started) * 1000)
        facts = parse_probe(result.stdout)
        if result.returncode == 255 or (facts is None and result.returncode != 0):
            cls = classify_ssh_failure(result.stderr)
            error = cls(f"ssh to {base['target']} failed", details={**base, "stderr": _tail(result.stderr)})
            log.info("compute %s: ssh check failed (%s)", self.id, error.code)
            return self._failure(error, started)
        if facts is None:
            error = SshProbeFailed(
                "connected, but the server's answer could not be read",
                details={**base, "stderr": _tail(result.stderr)},
            )
            report = self._failure(error, started)
            return report.model_copy(update={"reachable": True, "latency_ms": latency})
        warnings: list[str] = []
        if not facts.complete:
            warnings.append("probe_incomplete")
        if facts.python is None:
            warnings.append("python3_missing")
        if cfg.remote_workdir is None:
            warnings.append("no_remote_workdir")
        details: dict[str, Any] = dict(base)
        if facts.release:
            details["release"] = facts.release
        if facts.driver:
            details["driver"] = facts.driver
        stderr_tail = _tail(result.stderr, 3)
        if stderr_tail and re.search(r"warning", stderr_tail, re.IGNORECASE):
            details["stderr"] = stderr_tail
        return CheckReport(
            backend_id=self.id,
            kind=self.kind,
            ok=True,
            reachable=True,
            latency_ms=latency,
            os=facts.os,
            arch=facts.arch,
            python=facts.python,
            cpus=facts.cpus,
            memory_gb=facts.memory_gb,
            gpus=facts.gpus,
            details=details,
            warnings=warnings,
        )
