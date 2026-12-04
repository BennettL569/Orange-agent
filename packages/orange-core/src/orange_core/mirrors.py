"""Download mirrors (plan §5.16 "国内网络"): presets, the installer's record, the env of optional components.

Where mirror settings live
--------------------------
* ``packaging/install.sh`` (``--mirror cn``, ``--pypi-mirror``, ``--python-mirror``, ``--uv-mirror``). After a
  successful installation it writes them to ``<ORANGE_HOME>/runtime/install.toml``
  (:class:`InstallRecord`) and uses them again on its next run; ``orange self update`` passes them to the
  release's installer it runs (:func:`installer_args`).
* ``[mirrors]`` in ``~/.orange/config.toml`` (:class:`orange_core.config.MirrorsSection`). It is meant for
  the optional components of §5.16 (local embedding models, MinerU, GROBID, TeX): each gets its own uv
  environment and downloads models from Hugging Face or ModelScope.
* :data:`PRESETS`: ``cn`` = mirrors that work from mainland China. Every URL was fetched on
  :data:`PRESETS_CHECKED`; ``packaging/install.sh`` repeats the PyPI and Python URLs (a test keeps the
  two in step).

:func:`effective_mirrors` merges the three: a ``[mirrors]`` key wins over the installer's record, which
wins over the preset (the config's ``preset`` if set, else the installer's). :func:`component_env` turns
the result into environment variables for an optional component's subprocess. The launcher of such a
subprocess adds them to the clean environment of §5.17 (item 8) and the privacy defaults
(``orange_server.settings.PRIVACY_ENV_DEFAULTS``: no Hugging Face telemetry).

Privacy: a mirror sees which public packages and models are downloaded, never personal data (no e-mail,
no key, nothing about the research). Mirror URLs with a user name or password are refused, because both
files above are plain text.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from orange_core.config import AppConfig, MirrorsSection, check_mirror_url

__all__ = [
    "PRESETS",
    "PRESETS_CHECKED",
    "EffectiveMirrors",
    "InstallRecord",
    "MirrorPreset",
    "component_env",
    "effective_mirrors",
    "install_record_path",
    "installer_args",
    "read_install_record",
]

log = logging.getLogger(__name__)

ModelSource = Literal["auto", "huggingface", "modelscope"]
Source = Literal["config", "installer", "preset"]


class MirrorPreset(BaseModel):
    """A named set of mirrors (``install.sh --mirror <name>``, ``[mirrors] preset``)."""

    model_config = ConfigDict(frozen=True)

    pypi_index: str
    """PyPI "simple" index."""
    python_downloads: str
    """python-build-standalone mirror (uv's ``UV_PYTHON_INSTALL_MIRROR``)."""
    uv_download: str
    """Where the installer gets uv: ``pypi`` (the uv wheel from :attr:`pypi_index`) or a release mirror."""
    hf_endpoint: str
    """Hugging Face Hub endpoint."""
    modelscope_endpoint: str
    """ModelScope endpoint."""
    model_source: ModelSource
    """Preferred model hub of optional components."""


#: Date on which every preset URL was fetched successfully (HTTP 200; the Python mirror listed the
#: 20261110 python-build-standalone builds that uv 0.13.9 installs).
PRESETS_CHECKED = "2026-11-28"

PRESETS: dict[str, MirrorPreset] = {
    "cn": MirrorPreset(
        # Tsinghua University TUNA; https://mirrors.aliyun.com/pypi/simple/ is a good alternative
        pypi_index="https://pypi.tuna.tsinghua.edu.cn/simple",
        # npmmirror (Alibaba) copy of github.com/astral-sh/python-build-standalone/releases/download
        python_downloads="https://registry.npmmirror.com/-/binary/python-build-standalone",
        # the uv wheel from the PyPI mirror (install.sh pins its sha256); no mainland mirror keeps the
        # pinned uv release on GitHub's layout (USTC's github-release mirror only has the latest one)
        uv_download="pypi",
        # community mirror of huggingface.co
        hf_endpoint="https://hf-mirror.com",
        # ModelScope's own default endpoint (Alibaba), for completeness
        modelscope_endpoint="https://modelscope.cn",
        model_source="modelscope",
    ),
}


class InstallRecord(BaseModel):
    """``<ORANGE_HOME>/runtime/install.toml``, written by ``packaging/install.sh`` after an installation.

    Empty strings mean "not set" (the shell script writes every key)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    schema_version: int = 1
    orange_version: str | None = None
    installed_at: str | None = None
    source_kind: str | None = None
    """``release`` (a URL folder), ``wheels`` (a local folder), ``checkout`` or ``git``."""
    source: str | None = None
    """The source as given (``--source``); not written when it is a URL with a user name or password."""
    layout: str | None = None
    """``env``: Orange's environment is ``runtime/env`` (installers before 2026-12 used ``uv tool``)."""
    env_dir: str | None = None
    """Orange's environment (``<ORANGE_HOME>/runtime/env``)."""
    bin_dir: str | None = None
    """Folder of the ``orange`` link (``ORANGE_BIN_DIR`` > ``XDG_BIN_HOME`` > ``~/.local/bin``)."""
    python: str | None = None
    uv_version: str | None = None
    uv_origin: str | None = None
    mirror: Literal["cn"] | None = None
    pypi_mirror: str | None = None
    python_mirror: str | None = None
    uv_mirror: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("pypi_mirror", "python_mirror")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return None if value is None else check_mirror_url(value)

    @field_validator("uv_mirror")
    @classmethod
    def _uv(cls, value: str | None) -> str | None:
        return value if value in (None, "pypi") else check_mirror_url(value)


def install_record_path(home: Path | None = None) -> Path:
    """``<ORANGE_HOME>/runtime/install.toml`` (``home`` defaults to the Orange home, not created)."""
    if home is None:
        from orange_core.paths import orange_home

        home = orange_home(create=False)
    return home / "runtime" / "install.toml"


def read_install_record(home: Path | None = None) -> InstallRecord | None:
    """The installer's record, or ``None`` when there is none (a checkout run with ``uv run``, another
    install method) or it cannot be read; an unreadable record is logged, never raised."""
    path = install_record_path(home)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        log.warning("cannot read the installer record %s: %s", path, exc)
        return None
    try:
        return InstallRecord.model_validate(data)
    except ValidationError as exc:
        log.warning("ignoring the installer record %s: %s", path, exc)
        return None


class EffectiveMirrors(BaseModel):
    """Merged mirror settings; ``sources`` says where each set value came from."""

    model_config = ConfigDict(frozen=True)

    preset: str | None = None
    pypi_index: str | None = None
    python_downloads: str | None = None
    hf_endpoint: str | None = None
    modelscope_endpoint: str | None = None
    model_source: ModelSource | None = None
    sources: dict[str, Source] = {}

    def items(self) -> list[tuple[str, str, Source]]:
        """``(key, value, source)`` for every value that is set, in a fixed order."""
        keys = ("pypi_index", "python_downloads", "hf_endpoint", "modelscope_endpoint", "model_source")
        return [(k, str(getattr(self, k)), self.sources[k]) for k in keys if getattr(self, k) is not None]


def effective_mirrors(
    config: MirrorsSection | AppConfig | None = None, record: InstallRecord | None = None
) -> EffectiveMirrors:
    """Merge ``[mirrors]``, the installer's record and the preset (see the module docstring)."""
    section = config.mirrors if isinstance(config, AppConfig) else config
    section = section or MirrorsSection()
    preset_name = section.preset if section.preset is not None else (record.mirror if record else None)
    preset = PRESETS.get(preset_name) if preset_name and preset_name != "none" else None
    from_record = {
        "pypi_index": record.pypi_mirror if record else None,
        "python_downloads": record.python_mirror if record else None,
    }
    values: dict[str, object] = {}
    sources: dict[str, Source] = {}
    for key in ("pypi_index", "python_downloads", "hf_endpoint", "modelscope_endpoint", "model_source"):
        configured = getattr(section, key)
        if configured is not None:
            values[key], sources[key] = configured, "config"
        elif from_record.get(key) is not None and section.preset != "none":
            values[key], sources[key] = from_record[key], "installer"
        elif preset is not None:
            values[key], sources[key] = getattr(preset, key), "preset"
    return EffectiveMirrors(
        preset=preset_name if preset is not None else None,
        sources=sources,
        **values,  # type: ignore[arg-type]
    )


def component_env(mirrors: EffectiveMirrors) -> dict[str, str]:
    """Environment variables that point an optional component's downloads at the mirrors.

    * uv (its environment and Python): ``UV_DEFAULT_INDEX``, ``UV_PYTHON_INSTALL_MIRROR``;
    * Hugging Face Hub: ``HF_ENDPOINT``;
    * ModelScope: ``MODELSCOPE_ENDPOINT`` (modelscope_hub), and ``MODELSCOPE_DOMAIN`` (the host name; older
      SDKs read only this one, newer ones prefer ``MODELSCOPE_ENDPOINT``);
    * MinerU's model hub choice: ``MINERU_MODEL_SOURCE``.
    Unset values add nothing, so the component's own defaults apply.
    """
    env: dict[str, str] = {}
    if mirrors.pypi_index:
        env["UV_DEFAULT_INDEX"] = mirrors.pypi_index
    if mirrors.python_downloads:
        env["UV_PYTHON_INSTALL_MIRROR"] = mirrors.python_downloads
    if mirrors.hf_endpoint:
        env["HF_ENDPOINT"] = mirrors.hf_endpoint.rstrip("/")
    if mirrors.modelscope_endpoint:
        env["MODELSCOPE_ENDPOINT"] = mirrors.modelscope_endpoint.rstrip("/")
        host = urlsplit(mirrors.modelscope_endpoint).hostname
        if host:
            env["MODELSCOPE_DOMAIN"] = host
    if mirrors.model_source:
        env["MINERU_MODEL_SOURCE"] = mirrors.model_source
    return env


def installer_args(record: InstallRecord | None) -> list[str]:
    """Installer options that repeat the recorded mirror settings (for ``orange self update``).

    A recorded preset becomes ``--mirror <name>``; a recorded value that differs from the preset (or every
    value, without a preset) becomes its own option. No record → no options (the installer then reuses
    nothing either)."""
    if record is None:
        return []
    args: list[str] = []
    preset = PRESETS.get(record.mirror) if record.mirror else None
    if record.mirror:
        args += ["--mirror", record.mirror]
    for option, value, default in (
        ("--pypi-mirror", record.pypi_mirror, preset.pypi_index if preset else None),
        ("--python-mirror", record.python_mirror, preset.python_downloads if preset else None),
        ("--uv-mirror", record.uv_mirror, preset.uv_download if preset else None),
    ):
        if value is not None and value != default:
            args += [option, value]
    return args
