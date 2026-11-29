"""``RunSpec`` — what one run of an experiment needs (plan D7, §5.10). Fixed in M1, before any executor.

A run spec is backend-neutral: the same spec runs on this computer, on an SSH server or on a future
plugin backend. Paths are relative, never absolute, never with ``..`` or ``~``, and belong to one of
two roots:

* ``cwd``, ``env_lock.path``, ``inputs`` and ``outputs``: the **experiment directory**
  (``experiments/E0012-<slug>/``: ``code/``, ``env/``, ``configs/``, ``runs/``);
* ``workspace_inputs``: the **workspace root**, for read-only data shared by experiments — plan
  §5.1 keeps ``data/`` (``raw/``, ``processed/``, ``MANIFEST.sha256``) there, not in the experiment.
  Orange's own folders (``.orange``, ``.orange-cache``, ``.git``) cannot be named.

Writable outputs exist only inside the experiment. An executor resolves every path against its root
again and refuses anything that leaves it (links included) before it runs.
``argv`` is a list (never a shell string); its first element is the program.

Example::

    RunSpec(
        argv=["uv", "run", "python", "train.py", "--config", "configs/base.yaml"],
        cwd="code",
        env_lock=EnvLock(path="env/uv.lock", sha256="…"),
        inputs=["configs/base.yaml"],
        workspace_inputs=["data/processed"],
        outputs=["runs/R0003"],
        network_allowlist=["huggingface.co"],
        resources=Resources(cpus=8, memory_gb=32, gpus=1, gpu_type="A100"),
        timeout_s=7200,
        budget=RunBudget(max_cost=20.0, currency="CNY", max_gpu_hours=2),
        labels={"seed": "1"},
    )

Hosts in ``network_allowlist`` are DNS names (optionally ``*.`` wildcards); a domain allowlist does
not prevent data exfiltration (plan D7), so projects with sensitive data use an empty list.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.compute.errors import InvalidRunSpec

__all__ = [
    "RUN_SPEC_VERSION",
    "EnvLock",
    "Resources",
    "RunBudget",
    "RunSpec",
    "check_relative_path",
    "check_workspace_path",
    "normalize_sha256",
    "parse_run_spec",
]

RUN_SPEC_VERSION = 1

_SHA256_RE = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_HOST_RE = re.compile(
    r"^(?:\*\.)?[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_LABEL_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def normalize_sha256(value: str) -> str:
    """``"sha256:<hex>"`` or ``"<hex>"`` → lower-case 64-character hex; raises ``ValueError``."""
    m = _SHA256_RE.match(value.strip()) if isinstance(value, str) else None
    if m is None:
        raise ValueError("expected a SHA-256 hex digest (64 hex characters, optionally 'sha256:')")
    return m.group(1).lower()


def check_relative_path(value: str, *, what: str = "path") -> str:
    """A path relative to the experiment directory that cannot leave it.

    Refused: empty, absolute (``/x``, ``C:\\x``, ``\\\\server``), ``~``, any ``..`` component,
    backslashes, control characters. Returns the normalised POSIX form (``a/./b`` → ``a/b``).
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"the {what} is empty")
    if _CONTROL_RE.search(value):
        raise ValueError(f"the {what} {value!r} contains a control character")
    if "\\" in value:
        raise ValueError(f"the {what} {value!r} must use '/' as separator")
    if value.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", value):
        raise ValueError(f"the {what} {value!r} must be relative to the experiment directory")
    parts = PurePosixPath(value).parts
    if any(part == ".." for part in parts):
        raise ValueError(f"the {what} {value!r} must not contain '..'")
    normalized = PurePosixPath(*[p for p in parts if p != "."]).as_posix() if parts else "."
    return normalized or "."


#: First path components a ``workspace_inputs`` entry may not have (Orange's state, caches, git).
_PRIVATE_TOP = frozenset({".orange", ".orange-cache", ".git"})


def check_workspace_path(value: str) -> str:
    """A read-only input relative to the workspace root (:func:`check_relative_path` rules), not
    inside Orange's own folders (``.orange``, ``.orange-cache``) or ``.git``."""
    normalized = check_relative_path(value, what="workspace input")
    if normalized == "." or normalized.split("/", 1)[0].lower() in _PRIVATE_TOP:
        raise ValueError(f"the workspace input {value!r} must name data inside the workspace, not {normalized!r}")
    return normalized


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)


class EnvLock(_Model):
    """The environment lock file a run uses (plan §5.10: ``env/uv.lock`` or ``pixi.lock``)."""

    path: str
    """Lock file, relative to the experiment directory (e.g. ``env/uv.lock``)."""
    sha256: str
    """SHA-256 of the lock file's bytes."""
    kind: Literal["uv", "pixi", "other"] | None = None
    """Lock format; derived from the file name when omitted."""

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return check_relative_path(v, what="environment lock path")

    @field_validator("sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        return normalize_sha256(v)

    def effective_kind(self) -> str:
        if self.kind:
            return self.kind
        name = PurePosixPath(self.path).name
        return "uv" if name == "uv.lock" else "pixi" if name == "pixi.lock" else "other"


class Resources(_Model):
    """What the run needs from the machine."""

    cpus: int | None = Field(None, ge=1, le=4096)
    memory_gb: float | None = Field(None, gt=0, le=65536)
    gpus: int = Field(0, ge=0, le=1024)
    gpu_type: str | None = Field(None, max_length=100)
    """Free text matched against the backend's GPU names, e.g. ``A100`` or ``Apple``."""


class RunBudget(_Model):
    """Spending limits of one run (enforced by the executor once it exists)."""

    max_cost: float | None = Field(None, ge=0)
    currency: Literal["CNY", "USD"] = "CNY"
    max_gpu_hours: float | None = Field(None, ge=0)


class RunSpec(_Model):
    """One run of an experiment, independent of where it runs (plan D7: fixed in M1)."""

    schema_version: int = Field(RUN_SPEC_VERSION, ge=1)
    argv: list[str] = Field(min_length=1, max_length=4096)
    """Program and arguments, e.g. ``["uv", "run", "python", "train.py"]``; never a shell string."""
    cwd: str = "."
    """Working directory, relative to the experiment directory."""
    env_lock: EnvLock | None = None
    """Environment lock (``uv.lock`` / ``pixi.lock``) with its hash."""
    inputs: list[str] = Field(default_factory=list, max_length=1024)
    """Read-only inputs (files or directories), relative to the experiment directory."""
    workspace_inputs: list[str] = Field(default_factory=list, max_length=1024)
    """Read-only inputs relative to the workspace root, e.g. ``data/processed`` (plan §5.1)."""
    outputs: list[str] = Field(default_factory=list, max_length=1024)
    """The only places the run may write, relative to the experiment directory."""
    network_allowlist: list[str] = Field(default_factory=list, max_length=256)
    """Host names the run may reach (empty = no network)."""
    resources: Resources = Field(default_factory=Resources)
    timeout_s: int | None = Field(None, ge=1, le=30 * 24 * 3600)
    """Wall-clock limit in seconds."""
    budget: RunBudget = Field(default_factory=RunBudget)
    labels: dict[str, str] = Field(default_factory=dict, max_length=64)
    """Free-form tags (``seed``, ``config``, ``point``), shown in run lists."""

    @field_validator("argv")
    @classmethod
    def _argv(cls, v: list[str]) -> list[str]:
        for i, arg in enumerate(v):
            if not isinstance(arg, str):
                raise ValueError(f"argv[{i}] must be a string")
            if "\x00" in arg:
                raise ValueError(f"argv[{i}] contains a NUL character")
            if len(arg) > 32_768:
                raise ValueError(f"argv[{i}] is too long")
        if not v[0].strip():
            raise ValueError("argv[0] (the program) must not be empty")
        return v

    @field_validator("cwd")
    @classmethod
    def _cwd(cls, v: str) -> str:
        return check_relative_path(v, what="working directory")

    @field_validator("inputs", "outputs")
    @classmethod
    def _paths(cls, v: list[str]) -> list[str]:
        return [check_relative_path(p) for p in v]

    @field_validator("workspace_inputs")
    @classmethod
    def _workspace_paths(cls, v: list[str]) -> list[str]:
        return [check_workspace_path(p) for p in v]

    @field_validator("network_allowlist")
    @classmethod
    def _hosts(cls, v: list[str]) -> list[str]:
        out = []
        for host in v:
            if not isinstance(host, str) or not _HOST_RE.match(host) or len(host) > 253:
                raise ValueError(
                    f"{host!r} is not a host name (use e.g. 'huggingface.co' or '*.example.org')"
                )
            out.append(host.lower())
        return out

    @field_validator("labels")
    @classmethod
    def _labels(cls, v: dict[str, str]) -> dict[str, str]:
        for key, value in v.items():
            if not _LABEL_KEY_RE.match(key):
                raise ValueError(f"label key {key!r}: use letters, digits, '_', '.', '-' (at most 64)")
            if len(value) > 500 or _CONTROL_RE.search(value):
                raise ValueError(f"label {key!r} is too long or contains a control character")
        return v


def parse_run_spec(data: Any) -> RunSpec:
    """Validate ``data`` as a :class:`RunSpec`; raises :class:`InvalidRunSpec` with readable errors."""
    try:
        return RunSpec.model_validate(data)
    except ValidationError as exc:
        errors = [
            {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
            for err in exc.errors(include_url=False)
        ]
        summary = "; ".join(f"{e['loc']}: {e['msg']}" for e in errors)
        raise InvalidRunSpec(f"invalid run spec: {summary}", details={"errors": errors}) from None
